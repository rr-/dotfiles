"""Any depth (5.4): parent_of's five rules, placing by hand, burying."""

from __future__ import annotations

import dataclasses

from test_remote import CFG, GITLAB, LINEAR, mr, ticket

from support import StoreCase, seed
from track import changes, tree
from track import remote as rem
from track.model import TrackError

PLAN = """\
| id | parent | item | size | status |
|----|--------|------|------|--------|
| g | | Group | S | todo |
| a | g | A | S | done |
| b | | B | S | agent |
"""


class DepthCase(StoreCase):
    def put(self, found) -> int:  # type: ignore[no-untyped-def]
        connector = LINEAR if found.kind == "ticket" else GITLAB
        return rem.write(self.store, CFG, connector, found)[0]

    def chain(self) -> dict[str, int]:
        """ENT-1 in project P, QA-2 under it, QA-3 under QA-2."""
        return {
            "ENT-1": self.put(ticket("ENT-1", project="P", status="Done")),
            "QA-2": self.put(ticket("QA-2", parent="ENT-1", status="Done")),
            "QA-3": self.put(ticket("QA-3", parent="QA-2")),
        }

    def parents(self) -> tree.Parents:
        return tree.Parents(self.store, CFG)


class ParentTests(DepthCase):
    def test_a_remote_chain_nests_to_its_project_heading(self) -> None:
        ids = self.chain()
        found = self.parents()
        self.assertEqual(found.ancestors(ids["QA-3"]), [ids["QA-2"], ids["ENT-1"], "P"])
        self.assertEqual(found.depth(ids["QA-3"]), 2)

    def test_a_missing_parent_falls_back_to_the_team_heading(self) -> None:
        item = self.put(ticket("QA-9", parent="QA-404"))
        self.assertEqual(self.parents().of(item), "QA · no project")

    def test_a_change_request_goes_under_the_deeper_ticket(self) -> None:
        ids = self.chain()
        other = self.put(ticket("ENT-7"))
        both = self.put(
            dataclasses.replace(mr(1, source_branch="x"), links=("ENT-1", "QA-3"))
        )
        apart = self.put(
            dataclasses.replace(mr(2, source_branch="x"), links=("ENT-7", "ENT-1"))
        )
        loose = self.put(mr(3, source_branch="x"))
        found = self.parents()
        self.assertEqual(found.of(both), ids["QA-3"])
        self.assertEqual(found.of(apart), min(ids["ENT-1"], other))
        self.assertEqual(found.of(loose), tree.NO_TICKET)
        rem.link(self.store, "group/repo!2", "ENT-7")
        self.assertEqual(self.parents().of(apart), other)

    def test_a_linked_local_ticket_wins_over_remote_ones(self) -> None:
        seed(self.store, "demo", PLAN)
        self.chain()
        item = self.put(dataclasses.replace(mr(1, source_branch="x"), links=("ENT-1",)))
        rem.link(self.store, "group/repo!1", "demo/a")
        rem.link(self.store, "group/repo!1", "ENT-1")
        self.assertEqual(self.parents().of(item), self.store.item_id("demo", "a"))

    def test_local_tickets_follow_their_plan_and_skip_deleted_parents(self) -> None:
        seed(self.store, "demo", PLAN)
        a, g = self.store.item_id("demo", "a"), self.store.item_id("demo", "g")
        project = self.store.item_id("demo", "")
        found = self.parents()
        self.assertEqual(found.ancestors(a), [g, project])
        self.store.db.execute("UPDATE items SET deleted = 'x' WHERE id = ?", (g,))
        self.assertEqual(self.parents().of(a), project)


class PlaceTests(DepthCase):
    def test_placing_a_remote_item_holds_until_cleared(self) -> None:
        ids = self.chain()
        other = self.put(ticket("ENT-7"))
        with self.store.atomic():
            said = changes.move_under(self.store, "ENT-7", "QA-3")
        self.assertIn("placed under QA-3", said)
        self.assertEqual(self.parents().of(other), ids["QA-3"])
        self.assertEqual(self.parents().depth(other), 3)
        with self.store.atomic():
            changes.move_under(self.store, "ENT-7", "-")
        self.assertEqual(self.parents().of(other), "ENT · no project")

    def test_placing_under_a_descendant_is_refused(self) -> None:
        self.chain()
        with self.assertRaisesRegex(TrackError, "cycle"):
            changes.move_under(self.store, "ENT-1", "QA-3")

    def test_a_local_ticket_moves_under_any_ticket_of_its_plan(self) -> None:
        seed(self.store, "demo", PLAN)
        with self.store.atomic():
            changes.move_under(self.store, "b", "a", "demo", "top")
        plan = self.store.load("demo")
        self.assertEqual(plan.row("b")["parent"], "a")
        self.assertEqual([r["id"] for r, _ in plan.tree()], ["g", "a", "b"])
        with self.store.atomic():
            changes.move_under(self.store, "demo/b", "-")
        self.assertEqual(self.store.load("demo").row("b")["parent"], "")
        self.chain()
        with self.assertRaisesRegex(TrackError, "under a local ticket or a project"):
            changes.move_under(self.store, "b", "ENT-1", "demo")


class TabTreeTests(DepthCase):
    def test_the_catch_all_nests_tickets_and_their_change_requests(self) -> None:
        from track import tabs

        self.chain()
        self.put(dataclasses.replace(mr(1, source_branch="x"), links=("QA-3",)))
        (group,) = tabs.catch_groups(self.store, CFG, "nordhealth")
        self.assertEqual(group.name, "P")
        self.assertEqual(
            [(n.label, n.depth, n.up) for n in group.nodes],
            [
                ("ENT-1", 0, ""),
                ("QA-2", 1, "ENT-1"),
                ("QA-3", 2, "QA-2"),
                ("repo!1", 3, "QA-3"),
            ],
        )

    def test_a_change_request_sits_under_its_local_ticket_in_the_tab(self) -> None:
        from track import live, tabs

        seed(self.store, "demo", PLAN)
        self.put(mr(1, source_branch="x"))
        rem.link(self.store, "group/repo!1", "demo/a")
        (tab,) = [t for t in tabs.tabs(self.store, CFG) if t.name == "demo"]
        found = live.tab_snapshot(self.store, CFG, tab)
        self.assertEqual(
            [(t.id, t.parent, t.depth) for t in found.tickets],
            [("g", "", 0), ("a", "g", 1), ("@group/repo!1", "a", 2), ("b", "", 0)],
        )


BURY_PLAN = """\
| id | parent | item | size | status |
|----|--------|------|------|--------|
| old | | Old work | S | done |
| x | old | X | S | done |
| y | old | Y | S | done |
| mixed | | Mixed | S | todo |
| m1 | mixed | M1 | S | done |
| m2 | mixed | M2 | S | agent |
| live | | Live | S | agent |
"""


class BuryTests(DepthCase):
    def ids(self, buried: bool = False) -> list[str]:
        from track import live

        found = live.project_snapshot(self.store, CFG, "demo", buried)
        return [t.id for t in found.tickets]

    def test_burying_a_finished_ticket_hides_it_and_its_finished_children(
        self,
    ) -> None:
        seed(self.store, "demo", BURY_PLAN)
        self.assertIn("buried demo/old", rem.bury(self.store, "demo/old"))
        rem.bury(self.store, "demo/m1")
        self.assertEqual(self.ids(), ["mixed", "m2", "live"])
        self.assertEqual(len(self.ids(buried=True)), 7)
        with self.assertRaisesRegex(TrackError, "not finished"):
            rem.bury(self.store, "demo/live")
        rem.unbury(self.store, "demo/old")
        self.assertEqual(self.ids()[:3], ["old", "x", "y"])

    def test_a_buried_remote_parent_takes_its_finished_children(self) -> None:
        from track import tabs

        self.chain()
        rem.bury(self.store, "ENT-1")
        (group,) = tabs.catch_groups(self.store, CFG, "nordhealth")
        # QA-2 is done and goes with it; QA-3 is live, so QA-2 stays, dim.
        self.assertEqual([n.label for n in group.nodes], ["QA-2", "QA-3"])


class FoldTests(StoreCase):
    def test_finished_children_all_show_and_the_folds_are_kept(self) -> None:
        # The user buries finished rows by hand, so none fold into … N done.
        from test_tui import ticket as row

        from track.tui.model import Folds, Snapshot, View

        found = Snapshot(
            "demo",
            [
                row("g", leaf=False),
                row("a", "g", 1, state="done"),
                row("b", "g", 1),
                row("c", "g", 1, state="done"),
            ],
            0,
            0,
        )
        view = View(found)
        self.assertEqual([t.id for t in view.visible()], ["g", "a", "b", "c"])
        view.collapsed.add("g")
        folds = Folds(self.root / "tui.json")
        folds.keep("demo", view)
        again = View(found)
        Folds(self.root / "tui.json").restore("demo", again)
        self.assertEqual(again.collapsed, {"g"})


DEEP_PLAN = """\
| id | parent | item | size | status |
|----|--------|------|------|--------|
| g | | Group | S | todo |
| a | g | Alpha item | S | agent |
| a-very-long-ticket-identifier | a | Deep | S | todo |
| old | | Old work | S | done |
| old-2 | | Older work | S | done |
| b | | Bravo item with a title long enough to crowd the row | S | agent |
"""


class TabViewTests(DepthCase):
    """The live view's project tab, rendered to a fixed-width console."""

    def app(self, width: int = 100):  # type: ignore[no-untyped-def]
        import io

        from rich.console import Console
        from test_tui import PLAIN

        from track import live, tabs
        from track.tui.app import App, Tabs

        store, cfg = self.store, CFG
        console = Console(
            theme=PLAIN, file=io.StringIO(), width=width, height=40, color_system=None
        )
        app = App(
            console,
            1,
            store.projects,
            lambda name: live.project_snapshot(store, cfg, name),
            lambda name, ticket: "",
            None,
            None,
            now=lambda identity: live.now_lines(store, cfg, identity),
            tabs=Tabs(
                lambda: tabs.tabs(store, cfg),
                lambda tab: live.lines_of(
                    cfg, tabs.catch_groups(store, cfg, tab.identity)
                ),
                lambda tab: live.tab_snapshot(store, cfg, tab),
                lambda name, ticket: live.tab_of(store, cfg, name, ticket),
            ),
            bury=lambda name, ticket, down: live.bury_row(store, name, ticket, down),
        )
        app.show_tab(0)
        return app

    def text(self, app) -> str:  # type: ignore[no-untyped-def]
        import io

        app.console.file = io.StringIO()
        app.console.print(app.layout())
        return app.console.file.getvalue()

    def open_tab(self, app, name: str) -> None:  # type: ignore[no-untyped-def]
        app.show_tab([t.name for t in app.tab_list].index(name))

    def slug_linked(self) -> None:
        """demo/a with a pull request linked by its slug, as sync links it."""
        seed(self.store, "demo", DEEP_PLAN)
        item = self.put(mr(1, source_branch="x"))
        self.store.links.add(item, "local:demo/a", "slug")

    def test_a_slug_linked_pull_request_nests_under_its_ticket(self) -> None:
        self.slug_linked()
        app = self.app()
        self.open_tab(app, "demo")
        lines = self.text(app).splitlines()
        at = next(i for i, ln in enumerate(lines) if "Alpha item" in ln)
        below = next(i for i, ln in enumerate(lines) if "⑂ repo!1" in ln)
        self.assertGreater(below, at)
        self.assertGreater(lines[below].index("⑂ repo!1"), lines[at].index("▾a") + 1)
        self.assertNotIn("No ticket", "\n".join(lines))
        self.assertFalse(any(ln.strip() in ("—", "@") for ln in lines))

    def test_jumping_from_now_draws_the_tab_as_opening_it_does(self) -> None:
        from track.tui.model import NowLine

        self.slug_linked()
        item = self.put(mr(2, source_branch="y", state="merged"))
        self.store.links.add(item, "local:demo/old", "slug")
        opened = self.app()
        self.open_tab(opened, "demo")
        assert opened.view is not None
        self.assertNotIn("⑂ repo!2", self.text(opened))  # under folded old
        # Opening it by hand: old's fold.
        opened.view.selected = "old"
        opened.key("l")
        opened.view.selected = "@group/repo!2"
        jumped = self.app()
        jumped.jump(NowLine("🟢", "nh", "@nh-gitlab", "group/repo!2", "", ""))
        assert jumped.view is not None
        self.assertEqual(jumped.view.selected, "@group/repo!2")
        self.assertIn("group/repo!2", self.text(jumped))
        self.assertEqual(self.text(jumped), self.text(opened))

    def test_columns_hold_still_while_rows_fold(self) -> None:
        seed(self.store, "demo", DEEP_PLAN)
        app = self.app(width=56)
        self.open_tab(app, "demo")
        assert app.view is not None

        def column() -> int:
            (found,) = [ln for ln in self.text(app).splitlines() if "Bravo" in ln]
            return found.index("Bravo")

        folded = column()
        self.assertIn("g", app.view.collapsed)  # nothing live under it
        app.view.selected = "g"
        app.key("zR")
        self.assertIn("a-very-long", self.text(app))
        self.assertEqual(column(), folded)

    def test_b_on_a_done_local_ticket_hides_it(self) -> None:
        seed(self.store, "demo", BURY_PLAN)
        app = self.app()
        self.open_tab(app, "demo")
        assert app.view is not None
        app.view.selected = "old"
        app.key("b")
        self.assertIn("buried demo/old", app.message)
        app.view.reconcile(app.load_view())
        self.assertNotIn("Old work", self.text(app))
        self.assertNotIn("old", [t.id for t in app.view.snapshot.tickets])


class FocusTests(DepthCase):
    def app(self, focus: str | None):  # type: ignore[no-untyped-def]
        import io

        from rich.console import Console
        from test_tui import PLAIN

        from track import live, tabs
        from track.tui.app import App, Tabs

        store, cfg = self.store, CFG
        console = Console(
            theme=PLAIN, file=io.StringIO(), width=100, height=30, color_system=None
        )
        app = App(
            console,
            1,
            store.projects,
            lambda name: live.project_snapshot(store, cfg, name),
            lambda name, ticket: "",
            None,
            None,
            now=lambda identity: live.focused_lines(
                store, cfg, live.now_lines(store, cfg, identity), focus
            ),
            tabs=Tabs(
                lambda: live.focused_tabs(tabs.tabs(store, cfg), focus),
                lambda tab: [],
                lambda tab: live.tab_snapshot(store, cfg, tab),
                lambda name, ticket: live.tab_of(store, cfg, name, ticket),
            ),
        )
        if focus:
            app.focus(focus)
        else:
            app.show_tab(0)
        return app

    def text(self, app) -> str:  # type: ignore[no-untyped-def]
        import io

        app.next_refresh = 0
        app.reload_if_due()
        app.console.file = io.StringIO()
        app.console.print(app.layout())
        return app.console.file.getvalue()

    def seed_two(self) -> None:
        for name, item in (("demo", "Demo task"), ("other", "Other task")):
            seed(
                self.store,
                name,
                "| id | parent | item | size | status |\n|----|----|----|----|----|\n"
                f"| t | | {item} | S | todo |\n",
            )
            with self.store.atomic():
                changes.set_status(
                    self.store, self.store.load(name), "t", "user", "task"
                )
        self.put(ticket("ENT-1", project="P"))

    def test_track_project_shows_one_tab_and_only_its_items(self) -> None:
        self.seed_two()
        everything = self.app(None)
        self.assertEqual([t.name for t in everything.tab_list][:1], ["NOW"])
        self.assertGreater(len(everything.tab_list), 2)
        whole = self.text(everything)
        self.assertIn("Other task", whole)
        focused = self.app("demo")
        self.assertEqual([t.name for t in focused.tab_list], ["NOW", "demo"])
        self.assertEqual(focused.tab_list[0].count, 1)
        self.assertEqual(focused.project, "demo")
        focused.show_tab(0)
        text = self.text(focused)
        first = text.splitlines()[0]
        self.assertIn("demo", first)
        self.assertNotIn("other", first)
        self.assertNotIn("nordhealth", first)
        self.assertIn("Demo task", text)
        self.assertNotIn("Other task", text)
        self.assertNotIn("The thing", text)  # ENT-1's title


def _two_projects(store):  # type: ignore[no-untyped-def]
    head = "| id | parent | item | size | status |\n|---|---|---|---|---|\n"
    seed(
        store,
        "oth",
        f"# oth\n\n{head}| t | | T | M | hold |\n| c | t | C | S | todo |\n",
    )
    seed(store, "misc", f"# misc\n\n{head}| old | | Old | S | done |\n")
    store.db.execute("UPDATE items SET identity = 'nordhealth'")


def test_a_ticket_moves_to_another_project_with_all_it_carries(store) -> None:
    # Kuu could not move oth-refactors/llvm-ternary to misc and had to copy
    # it by hand, leaving the old one behind.
    _two_projects(store)
    store.append_note("oth", "t", "note", "why it is parked")
    rem.write(store, CFG, GITLAB, mr(12))
    rem.link(store, "group/repo!12", "oth/t")
    said = changes.move_under(store, "t", "misc", "oth")
    assert said == "t: moved from oth to misc with 1 under it"
    assert [r["slug"] for r in store.ticket_rows("oth")] == []
    plan = store.load("misc")
    assert [r["id"] for r in plan.rows] == ["old", "t", "c"]
    assert plan.row("c")["parent"] == "t"
    assert "why it is parked" in (store.notes("misc", "t") or "")
    moved = store.item_id("misc", "t")
    mr_id = rem.find(store, "group/repo!12")["id"]
    assert rem.graph(store).of(mr_id) == {moved}


def test_moving_under_another_projects_ticket_and_a_taken_id(store) -> None:
    _two_projects(store)
    changes.move_under(store, "c", "misc/old", "oth")
    assert store.load("misc").row("c")["parent"] == "old"
    seed_head = "| id | parent | item | size | status |\n|---|---|---|---|---|\n"
    seed(store, "third", f"# third\n\n{seed_head}| t | | Other T | S | todo |\n")
    try:
        changes.move_under(store, "t", "third", "oth")
    except TrackError as error:
        assert "third has t already" in str(error)
    else:
        raise AssertionError("moved onto a taken id")
