from __future__ import annotations

import dataclasses
import io
import tomllib
import unittest

from rich.console import Console

from support import ROOT, StoreCase, seed
from track import changes, config, tree
from track import state as states
from track.decisions import Decision, Message
from track.live import now_lines
from track.tabs import Tab
from track.tui.app import App, Tabs
from track.tui.model import NowLine, Snapshot, Ticket
from track.tui.render import PLAIN

PLAN = """# demo

| id | parent | item | size | status | attention |
|----|--------|------|------|--------|-----------|
| a  |        | A    | M    | review |           |
| b  |        | B    | M    | wip    |           |
| c  |        | C    | M    | wip    | pick one  |
| d  |        | D    | M    | done   |           |
| e  |        | E    | M    | todo   |           |
| f  |        | F    | M    | landing |          |
"""


class ResolveTests(unittest.TestCase):
    def test_claims_and_glyphs(self) -> None:
        cases = {
            ("done", ""): ("done", "🟢"),
            ("user", "review"): ("user", "👁"),
            ("agent", "work"): ("agent", "🔵"),
            ("agent", "land"): ("agent", "🔵"),
            ("todo", ""): ("todo", "⚪"),
            ("hold", ""): ("hold", "⏸"),
            ("user", "task"): ("user", "🔴!"),
            ("none", "scope"): ("none", "➖"),
        }
        for (claim, reason), want in cases.items():
            got = states.resolve(claim, reason)
            self.assertEqual((got.word, got.glyph()), want, claim)
        # Retired words still read, as their new word.
        self.assertEqual(states.resolve("wip").word, "agent")

    def test_a_question_waiting_on_the_user_comes_first(self) -> None:
        asked = Decision("q2", "Keep it?", created="2026-12-01T10:00:00")
        got = states.resolve("user", "review", decisions=(asked,))
        self.assertEqual((got.word, got.reason, got.glyph()), ("user", "ask", "🔴❓"))
        replied = Decision(
            "q2", "Keep it?", thread=(Message("user", "why?", "2026-12-01T11:00"),)
        )
        got = states.resolve("agent", "work", decisions=(replied,))
        self.assertEqual((got.word, got.reason), ("agent", "reply"))

    def test_linked_prs_merged_or_merging(self) -> None:
        merged = ({"state": "merged"},)
        # A merge alone is not done: remote.landed stores it once all is in.
        self.assertEqual(states.resolve("agent", "land", mrs=merged).word, "agent")
        self.assertEqual(states.resolve("todo", mrs=merged).word, "todo")
        queued = ({"state": "open", "merge_queued": True},)
        got = states.resolve("agent", "land", mrs=queued)
        self.assertEqual((got.word, got.glyph(), got.merging), ("agent", "🔀", True))

    def test_a_handoff_for_review_outranks_a_queued_merge(self) -> None:
        # th09/ex-attack: rewritten after its approval and handed back for
        # review while #647 sat on auto-merge; the board said MERGE.
        queued = ({"state": "open", "merge_queued": True},)
        got = states.resolve("user", "review", mrs=queued)
        self.assertEqual((got.word, got.reason), ("user", "review"))

    def test_auto_merge_on_red_checks_or_a_conflict_is_not_merging(self) -> None:
        for stuck in ({"pipeline": "failed"}, {"conflicts": True}):
            queued = ({"state": "open", "merge_queued": True, **stuck},)
            got = states.resolve("agent", "land", mrs=queued)
            self.assertEqual((got.word, got.reason), ("agent", "land"))

    def test_glyphs_follow_the_identity(self) -> None:
        cfg = config.parse(tomllib.loads((ROOT / "config.example.toml").read_text()))
        review = states.resolve("user", "review")
        self.assertEqual(review.glyph(cfg.identity("private")), "💋")
        self.assertEqual(review.glyph(cfg.identity("nordhealth")), "👁")

    def test_rollup_and_the_count(self) -> None:
        red = states.State("user", "ci", since="2026-12-02")
        eye = states.State("user", "review")
        blue = states.State("agent", "work", since="2026-12-01")
        merging = states.State("agent", "merging")
        up = states.rollup([blue, red])
        self.assertEqual((up.glyph(), up.counted), ("⭕", False))
        self.assertEqual(states.rollup([blue, states.State("todo")]).glyph(), "🔵")
        self.assertEqual(states.tally([red, eye, blue, merging, up]), "🔴1 👁1 🔀1")
        self.assertEqual(states.tally([blue]), "")


class BoardTests(StoreCase):
    def setUp(self) -> None:
        super().setUp()
        seed(self.store, "demo", PLAN)
        with self.store.atomic():
            changes.ask(self.store, self.store.load("demo"), "Which?", ticket="b")

    def test_imported_words_map_to_claims(self) -> None:
        rows = {r["slug"]: r for r in self.store.ticket_rows("demo")}
        got = {s: (r["state"], r["reason"], r["why"]) for s, r in rows.items()}
        self.assertEqual(got["a"], ("user", "review", ""))
        self.assertEqual(got["b"], ("agent", "work", ""))
        self.assertEqual(got["c"], ("user", "task", "pick one"))
        self.assertEqual(got["f"], ("agent", "land", ""))

    def test_now_bands_reviews_then_reds_by_mark(self) -> None:
        groups = tree.groups(self.store, config.DEFAULT)
        self.assertEqual(groups[0].name, tree.REVIEW_BAND)
        got = [
            (n.ticket, n.state.word, n.state.reason) for g in groups for n in g.nodes
        ]
        self.assertEqual(
            got,
            [
                ("a", "user", "review"),
                ("b", "user", "ask"),
                ("c", "user", "task"),
                ("f", "agent", "land"),
            ],
        )
        lines = now_lines(self.store, config.DEFAULT, None)
        self.assertEqual([ln.glyph for ln in lines], ["💋", "🔴❓", "🔴!", "🔵"])
        self.assertEqual(sum(ln.counted for ln in lines), 3)
        self.assertTrue(lines[1].text.startswith("q1: Which?"))
        self.assertEqual(now_lines(self.store, config.DEFAULT, "nordhealth"), [])

    def test_the_project_view_draws_the_same_dots(self) -> None:
        _, tickets = states.project_states(self.store, "demo")
        got = {
            t.slug: t.state.glyph(config.DEFAULT.identity("private")) for t in tickets
        }
        lines = {
            ln.ticket: ln.glyph for ln in now_lines(self.store, config.DEFAULT, None)
        }
        for slug, glyph in lines.items():
            self.assertEqual(got[slug], glyph, slug)


def app_with() -> App:
    console = Console(theme=PLAIN, file=io.StringIO(), width=120, height=30)
    snapshots = {
        "mine": Snapshot(
            "mine",
            [Ticket("a", "", 0, "user", "review it", "", True, False, 0, 1)],
            0,
            1,
            identity="private",
        ),
    }
    lines = [
        NowLine("💋", "priv", "mine", "a", "review it", "3h", True),
        NowLine("👁", "nh", "@nh", "ENT-1", "look", "1d", True, where="ENT-1"),
    ]
    listed = [
        Tab("NOW", "now", count=2),
        Tab("mine", "project", "private", "kuu", ("mine",), 1),
        Tab("misc", "catch", "private"),
        Tab("nordhealth", "catch", "nordhealth", count=1),
    ]
    handed: list[tuple[str, str]] = []

    def owner(name: str, agent: str) -> str:
        handed.append((name, agent))
        return f"{name}: owner kuu → {agent}"

    app = App(
        console,
        1,
        lambda: list(snapshots),
        snapshots.__getitem__,
        lambda project, ticket: f"notes of {project}/{ticket}",
        None,
        None,
        now=lambda identity: list(lines),
        tabs=Tabs(
            lambda: list(listed),
            lambda tab: (
                [ln for ln in lines if ln.who == "nh"]
                if tab.name == "nordhealth"
                else []
            ),
            lambda tab: snapshots[tab.name],
            lambda project, ticket: "nordhealth" if project == "@nh" else project,
            owner,
        ),
    )
    app.handed = handed  # type: ignore[attr-defined]
    app.reload_if_due()
    return app


class TabTests(unittest.TestCase):
    def render(self, app: App) -> str:
        app.console.file = io.StringIO()
        app.console.print(app.layout())
        return app.console.file.getvalue()  # type: ignore[attr-defined]

    def test_tab_and_gt_switch_tabs(self) -> None:
        app = app_with()
        screen = self.render(app)
        self.assertIn("NOW 🔴2 │ mine kuu 🔴1 │ misc │ nordhealth 🔴1", screen)
        self.assertNotIn("BOARD", screen)
        self.assertEqual(len(app.now_lines), 2)
        app.key("tab")
        self.assertEqual((app.project, app.view is not None), ("mine", True))
        self.assertIn("mine [", self.render(app))
        for key in "4gt":  # a bare digit is a count; {N}gt picks a tab
            app.key(key)
        app.reload_if_due()
        self.assertIsNone(app.view)
        self.assertEqual([ln.ticket for ln in app.now_lines], ["ENT-1"])
        for key in "gT":
            app.key(key)
        app.reload_if_due()
        self.assertEqual(app.now_lines, [])
        for key in "1gt":
            app.key(key)
        app.reload_if_due()
        self.assertEqual(len(app.now_lines), 2)

    def test_enter_on_now_jumps_to_the_items_tab(self) -> None:
        app = app_with()
        self.assertEqual(app.current(), ("mine", "a"))
        self.assertIn("notes of mine/a", self.render(app))
        app.key("enter")
        self.assertEqual(
            (app.tab_at, app.project, app.current()), (1, "mine", ("mine", "a"))
        )
        app.key("escape")
        self.assertEqual((app.tab_at, app.view), (0, None))
        app.reload_if_due()
        app.key("j")
        app.key("enter")
        self.assertEqual(app.tab_at, 3)
        app.reload_if_due()
        self.assertEqual(app.current(), ("@nh", "ENT-1"))

    def test_w_hands_a_project_tab_to_another_agent(self) -> None:
        app = app_with()
        app.key("W")
        self.assertIn("project tab", app.message)
        app.key("tab")
        for key in ("W", "k", "o", "k", "o", "enter"):
            app.key(key)
        self.assertEqual(app.handed, [("mine", "koko")])  # type: ignore[attr-defined]
        self.assertEqual(app.message, "mine: owner kuu → koko")


if __name__ == "__main__":
    unittest.main()


class BellTests(unittest.TestCase):
    def test_a_new_review_rings_once(self) -> None:
        app = app_with()
        out = io.StringIO()
        app.console.file = out
        line = NowLine("👁", "priv", "mine", "z", "new", "1m", True, review=True)
        app.ring([])  # the first look rings nothing
        app.ring([line])
        app.ring([line])
        self.assertEqual(out.getvalue().count("\a"), 1)
        app.bell = False
        app.ring([dataclasses.replace(line, ticket="y")])
        self.assertEqual(out.getvalue().count("\a"), 1)


def test_a_count_moves_rather_than_switching_tabs() -> None:
    # Digits picked tabs, which broke 5j.
    app = app_with()
    assert (app.tab_at, app.chosen) == (0, 0)
    for key in "2j":
        app.key(key)
    assert (app.tab_at, app.chosen) == (0, 1)


def test_bracket_r_on_now_skips_to_the_next_review() -> None:
    app = app_with()
    app.all_now = app.now_lines = [
        NowLine("🔴", "p", "p", "x", "red", "1h", True),
        NowLine("👁", "p", "p", "y", "look", "1h", True, review=True),
        NowLine("🔴↩", "p", "p", "z", "read", "1h", True, replied=True),
        NowLine("👁", "p", "p", "w", "look", "1h", True, review=True),
    ]
    app.now = lambda _: app.now_lines
    steps = (("]r", 1), ("]r", 2), ("]r", 3), ("]r", 1), ("[r", 3), ("[r", 2))
    for keys, chosen in steps:
        for key in keys:
            app.key(key)
        assert app.chosen == chosen, keys
