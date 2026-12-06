from __future__ import annotations

import json
import unittest

from support import StoreCase, seed
from track import changes
from track.model import TrackError

PLAN = """# demo

| id | parent | item | size | status |
|----|--------|------|------|--------|
| a  |        | A    | M    | wip    |
| b  |        | B    | M    | todo   |
| g  |        | G    | M    | todo   |
| g1 | g      | G1   | M    | todo   |
"""


class HandoffTests(StoreCase):
    def setUp(self) -> None:
        super().setUp()
        seed(self.store, "demo", PLAN)

    def handoff(self, ticket: str = "a", **values: object) -> str:
        values.setdefault("text", "did it\nnext: the tests")
        return changes.handoff(self.store, self.store.load("demo"), ticket, **values)  # type: ignore[arg-type]

    def last(self, ticket: str = "a") -> tuple[str, dict]:
        event = self.store.events(self.store.item_id("demo", ticket))[-1]
        return event["kind"], json.loads(event["payload"])

    def test_review_needs_where_and_sets_review(self) -> None:
        with self.assertRaisesRegex(TrackError, "range or branch"):
            self.handoff(next="review")
        said = self.handoff(next="review", range="abc..def", branch="pr/a")
        self.assertEqual(
            said, "a: handed off, next review (a: agent·work → user·review)"
        )
        self.assertEqual(self.store.load("demo").row("a")["status"], "user")
        kind, payload = self.last()
        self.assertEqual(kind, "handoff")
        self.assertEqual((payload["next"], payload["range"]), ("review", "abc..def"))
        self.assertIn(
            "handoff\n- did it\n- next: the tests", self.store.notes("demo", "a") or ""
        )
        links = self.store.db.execute("SELECT other, via FROM links").fetchall()
        self.assertEqual([tuple(r) for r in links], [("pr/a", "branch")])

    def test_blocked_holds_with_the_reason(self) -> None:
        with self.assertRaisesRegex(TrackError, "reason"):
            self.handoff(next="blocked")
        self.handoff(next="blocked", reason="waiting on upstream")
        self.assertEqual(self.store.load("demo").row("a")["status"], "hold")
        self.assertIn("waiting on upstream", self.store.notes("demo", "a") or "")

    def test_ask_opens_a_decision_on_the_ticket(self) -> None:
        with self.assertRaisesRegex(TrackError, "question"):
            self.handoff(next="ask")
        said = self.handoff(next="ask", question="Keep the pause child?")
        self.assertIn("asked q1", said)
        decision = self.store.find_decision("q1")
        self.assertEqual((decision.ticket, decision.status), ("a", "open"))
        self.assertEqual(self.store.load("demo").row("a")["status"], "agent")

    def test_continue_starts_work_in_any_order(self) -> None:
        self.handoff(next="continue")
        self.assertEqual(self.last()[0], "handoff")
        self.handoff("b", next="continue")
        self.assertEqual(self.store.load("demo").row("b")["status"], "agent")

    def test_groups_and_unknown_next_are_refused(self) -> None:
        with self.assertRaises(TrackError):
            self.handoff("g", next="continue")
        with self.assertRaises(TrackError):
            self.handoff(next="later")
        with self.assertRaises(TrackError):
            self.handoff(next="continue", text=" ")


if __name__ == "__main__":
    unittest.main()
