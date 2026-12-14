from __future__ import annotations

import json
import unittest

import pytest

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
        event = self.store.events.of(self.store.item_id("demo", ticket))[-1]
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


def demo(store):
    from support import seed

    seed(store, "demo", PLAN)
    return store.load("demo")


def merged_and_done(store) -> None:
    """Ticket a, done, with its pull request merged."""
    from test_remote import CFG, mr

    from track import remote as rem

    rem.write(store, CFG, CFG.connectors["nh-gitlab"], mr(476, state="merged"))
    rem.link(store, "demo/a", "group/repo!476")
    changes.set_status(store, store.load("demo"), "a", "done")


def test_review_on_the_mainline_is_refused(store) -> None:
    # A handoff named branch main: linked as the ticket's branch, it
    # never landed, and the review it opened could not close.
    plan = demo(store)
    for name in ("main", "origin/main", "master"):
        with pytest.raises(TrackError, match="mainline"):
            changes.handoff(store, plan, "a", "did it", "review", branch=name)
    assert store.load("demo").row("a")["status"] == "agent"
    assert store.db.execute("SELECT count(*) FROM links").fetchone()[0] == 0


def test_a_handoff_keeps_a_merged_ticket_done(store) -> None:
    # artifacts-closed-prs: done by its merged PR, then a review handoff
    # pulled it back to user·review, red for good.
    demo(store)
    merged_and_done(store)
    said = changes.handoff(
        store, store.load("demo"), "a", "done, verified", "review", range="a..b"
    )
    assert "stays done" in said
    assert store.load("demo").row("a")["status"] == "done"
    assert "done, verified" in (store.notes("demo", "a") or "")
    with pytest.raises(TrackError, match="reopen"):
        changes.handoff(store, store.load("demo"), "a", "q", "ask", question="why?")


def test_a_done_ticket_without_a_merge_still_reopens(store) -> None:
    plan = demo(store)
    changes.set_status(store, plan, "b", "done")
    changes.handoff(store, store.load("demo"), "b", "more", "review", range="a..b")
    assert store.load("demo").row("b")["status"] == "user"
