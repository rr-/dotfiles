from __future__ import annotations

import json
import unittest

from support import StoreCase
from track.files import PlansRepo
from track.importer import import_plans

PLAN = """# demo

Why we do it.

| id | parent | item | size | status | decomp |
|----|--------|------|------|--------|--------|
| g  |        | G    | M    | wip    |        |
| b  | g      | B    | S    | todo   | x      |
| a  | g      | A    | M    | wip    | 40%    |

## Now

More prose.
"""


class ImporterTests(StoreCase):
    def setUp(self) -> None:
        super().setUp()
        plans = self.root / "plans"
        (plans / "demo" / "notes").mkdir(parents=True)
        (plans / "empty" / "notes").mkdir(parents=True)
        (plans / ".decision-seq").write_text("7\n")
        demo = plans / "demo"
        (demo / "plan.md").write_text(PLAN)
        (demo / "repos").write_text("~/work/priv/demo\n# a comment\n")
        (demo / "notes.md").write_text("# demo\n\n## 2026-11-01 09:00 decision\n- p\n")
        (demo / "notes" / "a.md").write_text(
            "# demo/a\n\n**Status:** 4/9 pass\n\nkept text\n\n"
            "## 2026-11-02 10:00 handoff\n- newer\n\n"
            "## 2026-11-01 10:00 note\n- older\n"
        )
        (demo / "notes" / "gone.md").write_text(
            "# demo/gone\n\n## 2026-11-01 08:00 note\n- x\n"
        )
        (demo / "review.md").write_text("2026-11-03 10:00 replanned\n")
        decisions = [
            {"id": "q3", "question": "Old?", "status": "open"},
            {
                "id": "q5",
                "question": "Keep it?",
                "options": ["yes", "no"],
                "pick": 1,
                "ticket": "a",
                "status": "answered",
                "answer": "no",
                "answered_by": "chat",
                "created": "2026-11-02T10:00:00",
                "answered": "2026-11-02T11:00:00",
                "thread": [
                    {"author": "user", "text": "why?", "created": "2026-11-02T10:30:00"}
                ],
            },
        ]
        (demo / "decisions.jsonl").write_text(
            "".join(json.dumps(d) + "\n" for d in decisions)
        )
        self.repo = PlansRepo(plans)

    def test_everything_comes_over(self) -> None:
        report = import_plans(self.store, self.repo)
        self.assertEqual(report.projects, ["demo"])
        self.assertEqual(report.skipped, ["empty"])
        self.assertEqual(report.mismatches, [])
        self.assertEqual(report.orphans, ["demo/gone"])
        plan = self.store.load("demo")
        self.assertEqual([r["id"] for r in plan.rows], ["g", "b", "a"])
        self.assertEqual(plan.row("a")["decomp"], "40%")  # type: ignore[typeddict-item]
        self.assertIn("More prose.", self.store.plan_text("demo"))
        self.assertEqual(self.store.repos("demo"), ["~/work/priv/demo"])
        notes = self.store.notes("demo", "a") or ""
        self.assertIn("**Status:** 4/9 pass", notes)
        self.assertIn("kept text", notes)
        self.assertLess(notes.index("newer"), notes.index("older"))
        self.assertIn("p", self.store.notes("demo", "") or "")
        decision = self.store.find_decision("q5")
        self.assertEqual((decision.ticket, decision.answer), ("a", "no"))
        self.assertEqual(decision.thread[0].text, "why?")
        self.assertEqual(self.store.find_decision("q3").thread, ())
        self.assertEqual(self.store.next_decision_id(), "q8")

    def test_a_rerun_adds_nothing(self) -> None:
        first = import_plans(self.store, self.repo)
        again = import_plans(self.store, self.repo)
        self.assertGreater(first.events, 0)
        self.assertEqual(again.events, 0)
        self.assertEqual(again.mismatches, [])
        self.assertEqual(len(self.store.load("demo").rows), 3)

    def test_a_rerun_takes_the_files_latest_state(self) -> None:
        import_plans(self.store, self.repo)
        path = self.repo.home / "demo" / "plan.md"
        path.write_text(path.read_text().replace("| todo   | x ", "| wip    | x "))
        again = import_plans(self.store, self.repo)
        self.assertEqual(self.store.load("demo").row("b")["status"], "agent")
        self.assertEqual(again.mismatches, [])

    def test_notes_born_in_the_db_are_no_mismatch(self) -> None:
        import_plans(self.store, self.repo)
        item = self.store.item_id("demo", "a")
        with self.store.atomic():
            self.store.event(item, "handoff", {"heading": "handoff", "text": "- n"})
            self.store.append_note("demo", "a", "later", "- written over MCP")
        again = import_plans(self.store, self.repo)
        self.assertEqual(again.mismatches, [])
        self.assertIn("written over MCP", self.store.notes("demo", "a") or "")


if __name__ == "__main__":
    unittest.main()
