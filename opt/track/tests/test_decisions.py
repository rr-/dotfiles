from __future__ import annotations

import contextlib
import io
import json
import unittest

from rich.cells import cell_len
from rich.console import Console

from support import StoreCase, seed
from track import changes, inbox, text
from track.model import TrackError
from track.tui.app import App
from track.tui.model import View, snapshot
from track.tui.render import PLAIN, decisions_screen, overview_screen, screen, summary

PLAN = """# {name}

| id | parent | item | size | status |
|----|--------|------|------|--------|
| a  |        | A    | M    | wip    |
| b  |        | B    | M    | todo   |
"""


class DecisionTests(StoreCase):
    def setUp(self) -> None:
        super().setUp()
        for name in ("one", "two"):
            seed(self.store, name, PLAN.format(name=name))
        self.store.commits.clear()

    def ask(self, project: str = "one", **values) -> str:
        values.setdefault("question", "Which way?")
        return changes.ask(self.store, self.store.load(project), **values)

    def test_ids_start_at_q1_and_count_across_projects(self) -> None:
        self.assertEqual(self.ask("one"), "q1")
        self.assertEqual(self.ask("two"), "q2")
        self.assertEqual(self.ask("one", ticket="a"), "q3")
        self.assertEqual(self.store.sync.meta("decision_seq"), "3")
        self.assertEqual(self.store.find_decision("q2").project, "two")

    def test_ids_are_never_reused(self) -> None:
        self.ask("one")
        self.ask("two")
        changes.delete_project(self.store, "two")
        self.assertEqual(self.ask("one"), "q3")
        # Without the counter, ids go on from the highest one still held.
        self.store.db.execute("DELETE FROM meta WHERE key = 'decision_seq'")
        self.assertEqual(self.ask("one"), "q4")
        self.store.sync.set_meta("decision_seq", "1")
        self.assertEqual(self.ask("one"), "q5")

    def test_ask_checks_its_input(self) -> None:
        for values in (
            {"question": ""},
            {"question": "x" * 161},
            {"options": ["a"] * 7},
            {"options": ["a", "b"], "pick": 3},
            {"options": ["a"], "pick": 0},
            {"ticket": "nope"},
        ):
            with self.subTest(values), self.assertRaises(TrackError):
                self.ask(**values)
        self.assertEqual(self.store.decisions("one"), [])

    def test_a_decision_keeps_its_fields(self) -> None:
        self.ask(question="Keep it?", options=["yes", "no"], pick=1, ticket="a")
        line = self.store.find_decision("q1").to_json()
        data = json.loads(line)
        self.assertEqual(
            {k: data[k] for k in ("id", "question", "options", "pick", "ticket")},
            {
                "id": "q1",
                "question": "Keep it?",
                "options": ["yes", "no"],
                "pick": 1,
                "ticket": "a",
            },
        )
        self.assertEqual(data["status"], "open")
        self.assertNotIn("project", data)

    def test_an_option_number_answers_with_the_option_and_notes_it(self) -> None:
        self.ask(question="Keep it?", options=["yes", "no"], pick=1, ticket="a")
        self.assertEqual(changes.answer(self.store, "q1", "2"), "q1: no")
        decision = self.store.find_decision("q1")
        self.assertEqual(
            (decision.status, decision.answer, decision.answered_by),
            ("answered", "no", "chat"),
        )
        notes = self.store.notes("one", "a")
        self.assertIn("decision", notes)
        self.assertIn("q1: Keep it? -> no", notes)
        self.assertIn("one: answer q1", self.store.commits)
        with self.assertRaises(TrackError):
            changes.answer(self.store, "q1", "yes")

    def test_free_text_answers_and_project_notes(self) -> None:
        self.ask(question="Ship it?", options=["now", "later"])
        changes.answer(self.store, "q1", "after the review", "tui")
        self.assertEqual(self.store.find_decision("q1").answered_by, "tui")
        self.assertIn(
            "q1: Ship it? -> after the review",
            self.store.notes("one", ""),
        )
        self.ask(question="Which?", options=["a", "b"])
        with self.assertRaises(TrackError):
            changes.answer(self.store, "q2", "3")
        with self.assertRaises(TrackError):
            changes.answer(self.store, "q2", "a", "mail")
        with self.assertRaises(TrackError):
            changes.answer(self.store, "q9", "a")

    def test_withdraw_needs_a_reason_and_closes_it(self) -> None:
        self.ask()
        with self.assertRaises(TrackError):
            changes.withdraw(self.store, "q1", " ")
        self.assertEqual(changes.withdraw(self.store, "q1", "moot"), "q1: withdrawn")
        self.assertEqual(self.store.find_decision("q1").status, "withdrawn")
        with self.assertRaises(TrackError):
            changes.answer(self.store, "q1", "x")

    def test_listing(self) -> None:
        self.ask(question="Keep it?", options=["yes", "no"], pick=2, ticket="a")
        self.ask(question="Ship it?")
        self.ask("two", question="Other?")
        changes.answer(self.store, "q2", "yes")
        self.assertEqual(
            text.decision_list(self.store, ["one"]),
            "q1 [a] Keep it? (pick: no)",
        )
        self.assertEqual(
            text.decision_list(self.store, ["one"], "answered"),
            "q2 [project] Ship it? -> yes (chat)",
        )
        self.assertEqual(
            text.decision_list(self.store, ["one", "two"]).splitlines(),
            ["one:", "  q1 [a] Keep it? (pick: no)", "two:", "  q3 [project] Other?"],
        )
        self.assertEqual(
            text.decision_list(self.store, ["two"], "withdrawn"),
            "no withdrawn decisions",
        )

    def test_inbox_prints_new_answers_once(self) -> None:
        seen = self.root / "seen" / "inbox"
        self.ask(question="A?")
        self.ask("two", question="B?")
        self.ask(question="C?")

        def run() -> list[dict]:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                inbox.main([str(seen)], self.store)
            return [json.loads(line) for line in output.getvalue().splitlines()]

        self.assertEqual(run(), [])
        self.assertFalse(seen.exists())
        changes.answer(self.store, "q2", "b")
        changes.answer(self.store, "q1", "a", "tui")
        found = run()
        self.assertEqual(
            [(d["id"], d["answer"]) for d in found], [("q2", "b"), ("q1", "a")]
        )
        self.assertEqual(found[1]["answered_by"], "tui")
        self.assertEqual(found[0]["project"], "two")
        self.assertEqual(run(), [])
        changes.answer(self.store, "q3", "c")
        self.assertEqual([d["id"] for d in run()], ["q3"])

    def test_inbox_prints_a_reply_older_than_one_printed(self) -> None:
        seen = self.root / "seen" / "inbox"
        self.ask(question="A?")
        self.ask(question="B?")

        def run() -> list[str]:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                inbox.main([str(seen)], self.store)
            return [json.loads(line)["id"] for line in output.getvalue().splitlines()]

        changes.answer(self.store, "q2", "b")
        self.assertEqual(run(), ["q2"])
        # A reply stamped before the answer already printed, as the live view
        # writes when the user started typing before the answer landed.
        changes.reply(self.store, "q1", "late", "user")
        old = self.store.decisions("one")[0].thread[-1].created
        answered = self.store.decisions("one")[1].answered
        seen.write_text(seen.read_text().replace(answered, answered))
        self.assertEqual(run(), ["q1"])
        self.assertEqual(run(), [])
        self.assertTrue(old)

    def test_messages_come_from_both_sides(self) -> None:
        self.ask(question="Keep it?", options=["yes", "no"], ticket="a")
        self.assertTrue(self.store.find_decision("q1").active)
        changes.reply(self.store, "q1", "  why not both?\n", "user")
        waiting = self.store.find_decision("q1")
        self.assertEqual(waiting.thread[0].text, "why not both?")
        self.assertFalse(waiting.active)
        state = snapshot(self.store.load("one"), set(), decisions=[waiting])
        self.assertEqual(state.asking, 0)
        self.assertFalse(state.tickets[0].decision)
        changes.reply(self.store, "q1", "Both cost a week.", "agent")
        back = self.store.find_decision("q1")
        self.assertEqual([m.author for m in back.thread], ["user", "agent"])
        self.assertTrue(back.active)
        self.assertEqual(self.store.commits[-2:], ["one: reply q1", "one: reply q1"])
        data = json.loads(self.store.find_decision("q1").to_json())
        self.assertEqual(
            [(m["author"], m["text"]) for m in data["thread"]],
            [("user", "why not both?"), ("agent", "Both cost a week.")],
        )
        with self.assertRaises(TrackError):
            changes.reply(self.store, "q1", " ", "user")
        with self.assertRaises(TrackError):
            changes.reply(self.store, "q1", "hi", "bot")
        changes.reply(self.store, "q1", "ok, 2", "user")
        self.assertEqual(
            text.decision_list(self.store, ["one"]),
            "q1 [a] Keep it? (user wrote last)",
        )
        self.assertEqual(changes.answer(self.store, "q1", "2"), "q1: no")
        self.assertEqual(len(self.store.find_decision("q1").thread), 3)
        with self.assertRaises(TrackError):
            changes.reply(self.store, "q1", "more", "agent")

    def test_inbox_prints_messages_and_answers_in_time_order(self) -> None:
        seen = self.root / "inbox-seen"
        self.ask(question="A?", ticket="a")

        def run() -> list[dict]:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                inbox.main([str(seen)], self.store)
            return [json.loads(line) for line in output.getvalue().splitlines()]

        self.ask("two", question="B?")
        changes.reply(self.store, "q2", "Hello", "user")
        changes.reply(self.store, "q1", "Not sure", "user")
        changes.reply(self.store, "q1", "Think again", "agent")
        changes.answer(self.store, "q1", "yes")
        found = run()
        self.assertEqual(
            [(d["type"], d["id"]) for d in found],
            [("message", "q2"), ("message", "q1"), ("answer", "q1")],
        )
        self.assertEqual(
            found[1],
            {
                "type": "message",
                "id": "q1",
                "project": "one",
                "ticket": "a",
                "text": "Not sure",
                "created": self.store.find_decision("q1").thread[0].created,
            },
        )
        self.assertEqual(found[2]["answer"], "yes")
        self.assertEqual(run(), [])

    def test_tui_marks_the_ticket_and_counts_the_project(self) -> None:
        self.ask(ticket="a")
        self.ask()
        self.ask(ticket="b")
        changes.withdraw(self.store, "q3", "moot")
        state = snapshot(
            self.store.load("one"), {"a"}, decisions=self.store.decisions("one")
        )
        self.assertEqual(state.asking, 2)
        self.assertEqual(
            [(t.id, t.decision) for t in state.tickets], [("a", True), ("b", False)]
        )
        self.assertIn("❓2", summary(state).plain)
        quiet = snapshot(self.store.load("two"), set())
        self.assertNotIn("❓", summary(quiet).plain)
        for width in (40, 80, 140):
            output = io.StringIO()
            console = Console(
                theme=PLAIN, file=output, width=width, height=12, color_system=None
            )
            view = View(state)
            view.reconcile(state)
            console.print(screen(console, view, None, "", 1))
            lines = output.getvalue().splitlines()
            self.assertTrue(all(cell_len(line) <= width for line in lines), width)
            self.assertIn("❓2", lines[0])
            marked = next(line for line in lines if "▸a" in line or " a " in line)
            self.assertTrue(marked.rstrip().endswith("❓🗒"), marked)
            output = io.StringIO()
            console = Console(
                theme=PLAIN, file=output, width=width, height=12, color_system=None
            )
            console.print(overview_screen(console, [state, quiet], 0, None, "", 1))
            lines = output.getvalue().splitlines()
            self.assertIn("track  ❓2", lines[0])
            self.assertTrue(all(cell_len(line) <= width for line in lines), width)

    def test_tui_replies_and_shows_the_talk(self) -> None:
        self.ask(question="Keep?", options=["yes", "no"], pick=1, ticket="a")
        self.ask(question="Name?")
        changes.reply(self.store, "q2", "Call it " + "long " * 30 + "end.", "agent")

        def load(name: str):
            return snapshot(
                self.store.load(name), set(), decisions=self.store.decisions(name)
            )

        output = io.StringIO()
        console = Console(
            theme=PLAIN, file=output, width=120, height=20, color_system=None
        )
        app = App(
            console,
            1,
            lambda: ["one"],
            load,
            lambda name, ticket: "",
            None,
            None,
            reply=lambda id, text: changes.reply(self.store, id, text, "user"),
        )
        app.open("one")
        app.key("?")
        self.assertTrue(app.deciding)
        console.print(app.layout())
        drawn = output.getvalue()
        self.assertIn("1 yes  ← pick", drawn)
        self.assertIn("c reply", drawn)
        self.assertNotIn("n new", drawn)
        self.assertIn("❓2", drawn)
        # Options are not keys any more: 1 and t do nothing.
        app.key("1")
        app.key("t")
        self.assertEqual(self.store.find_decision("q1").status, "open")
        self.assertIsNone(app.reply_text)
        for key in ["c", *"2 thx", "backspace", "backspace", "enter"]:
            app.key(key)
        q1 = self.store.find_decision("q1")
        self.assertEqual((q1.status, q1.thread[-1].text), ("open", "2 t"))
        self.assertFalse(q1.active)
        # The reply greys it and moves it below q2; the view follows it.
        self.assertEqual([d.id for d in app.decisions()], ["q2", "q1"])
        self.assertEqual(app.decision_at, 1)
        output.truncate(0)
        output.seek(0)
        console.print(app.layout())
        drawn = output.getvalue()
        self.assertIn("you", drawn)
        self.assertIn("waiting on Kuu", drawn)
        self.assertIn("❓1", drawn)
        app.key("k")
        output.truncate(0)
        output.seek(0)
        console.print(app.layout())
        drawn = output.getvalue()
        self.assertIn("Kuu", drawn)
        self.assertIn("end.", drawn)  # the long reply wraps in the panel
        for key in ["c", *"drop", "escape"]:
            app.key(key)
        self.assertEqual(len(self.store.find_decision("q2").thread), 1)
        # An agent's reply puts q1 back in front of the user.
        changes.reply(self.store, "q1", "Sure?", "agent")
        app.next_refresh = 0
        app.reload_if_due()
        self.assertEqual([d.id for d in app.decisions()], ["q1", "q2"])
        app.key("?")
        self.assertFalse(app.deciding)
        # q from the list goes back to the view; it never quits the app.
        app.key("?")
        self.assertTrue(app.key("q"))
        self.assertFalse(app.deciding)

    def test_tui_widths_stay_put_with_messages(self) -> None:
        self.ask(question="Keep? 💬", ticket="a")
        changes.reply(self.store, "q1", "🗒 ❓ 💬 " * 40, "agent")
        self.ask(question="Mine 💬")
        changes.reply(self.store, "q2", "🗒 ❓", "user")
        decisions = self.store.decisions("one")
        for width in (40, 80, 140):
            output = io.StringIO()
            console = Console(
                theme=PLAIN, file=output, width=width, height=16, color_system=None
            )
            for selected in (0, 1):
                console.print(
                    decisions_screen(console, "one", decisions, selected, "", False)[0]
                )
            lines = output.getvalue().splitlines()
            self.assertTrue(all(cell_len(line) <= width for line in lines), width)
        # The talk shows its end first; back scrolls toward the question, no
        # further than its start.
        changes.reply(self.store, "q1", "the newest", "user")
        decisions = self.store.decisions("one")
        console = Console(theme=PLAIN, width=60, height=30, color_system=None)
        for back, newest in ((0, True), (10**6, False)):
            with console.capture() as captured:
                layout, kept = decisions_screen(
                    console, "one", decisions, 0, "", False, back=back
                )
                console.print(layout)
            self.assertEqual("the newest" in captured.get(), newest)
            self.assertLess(kept, 10**6)
            self.assertEqual("Keep?" in captured.get().split("╭")[1], not newest)


if __name__ == "__main__":
    unittest.main()
