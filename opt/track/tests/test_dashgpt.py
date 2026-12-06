"""dashgpt's ledger imported once, its states carried over."""

from __future__ import annotations

import json
import sqlite3

from test_remote import CFG

from support import StoreCase, remote_now
from track import dashgpt
from track import remote as rem

MR_EXTRA = {
    "web_url": "https://gitlab.com/g/provetcloud/-/merge_requests/19842",
    "title": "feat: SQP",
    "mr_state": "opened",
    "pipeline_status": "success",
    "approvals_left": 1,
    "approvals_required": 1,
    "reviewer_usernames": ["jussi.tikkanen"],
    "ticket_ref": "ENT-4088",
    "observer_username": "laura.kurczewska",
    "updated_at": "2026-11-17T10:00:00Z",
}


def dashgpt_db(path) -> None:
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE tracked_items (key TEXT PRIMARY KEY, data TEXT)")
    db.execute("CREATE TABLE actions (id TEXT PRIMARY KEY, data TEXT)")
    db.execute(
        "CREATE TABLE history_items (id TEXT PRIMARY KEY, key TEXT, kind TEXT,"
        " created_at TEXT, payload TEXT)"
    )
    db.execute(
        "CREATE TABLE reviewer_buddy (source_url TEXT PRIMARY KEY, username TEXT)"
    )
    items = {
        "mr:33352656:19842": {"kind": "mr", "done": False, "extra": MR_EXTRA},
        "ENT-4088": {
            "kind": "ticket",
            "done": False,
            "extra": {
                "status_name": "In Review",
                "status_type": "started",
                "title": "SQP",
            },
        },
        "QA-1": {"kind": "ticket", "done": True, "extra": {"title": "old"}},
    }
    for key, data in items.items():
        db.execute(
            "INSERT INTO tracked_items VALUES (?, ?)",
            (
                key,
                json.dumps(
                    {"key": key, "last_seen": "2026-11-17T10:00:00+00:00", **data}
                ),
            ),
        )
    history = [
        ("h1", "mr:33352656:19842", "nudged", {"waiting_for": "jussi.tikkanen"}),
        ("h2", "ENT-4088", "note", {"text": "asked in Slack", "author": "agent"}),
        ("h3", "ENT-9", "task_flagged", {"task_id": "t1", "summary": "check"}),
    ]
    for i, (id, key, kind, payload) in enumerate(history):
        db.execute(
            "INSERT INTO history_items VALUES (?, ?, ?, ?, ?)",
            (id, key, kind, f"2026-11-1{i + 1}T10:00:00+00:00", json.dumps(payload)),
        )
    actions = {
        "nudge-1": {
            "kind": "send_slack_nudge",
            "status": "done",
            "detail": {"keys": ["mr:33352656:19842"]},
        },
        "merge-1": {
            "kind": "merge_mr",
            "status": "proposed",
            "detail": {"keys": ["ENT-4088"], "summary": "merge it"},
        },
    }
    for id, data in actions.items():
        db.execute("INSERT INTO actions VALUES (?, ?)", (id, json.dumps(data)))
    db.execute(
        "INSERT INTO reviewer_buddy VALUES ('https://slack/p1', 'heikki.peltola')"
    )
    db.commit()
    db.close()


class ImportTests(StoreCase):
    def test_import_once_with_states(self) -> None:
        path = self.root / "dashgpt.sqlite3"
        dashgpt_db(path)
        counts = dashgpt.run(self.store, CFG, path)
        self.assertEqual(counts["items imported"], 4)  # three tracked, ENT-9 named
        self.assertEqual(counts["events imported"], 3)
        self.assertEqual(counts["actions imported"], 2)
        self.assertEqual(counts["reviewer_buddy rows"], 1)
        again = dashgpt.run(self.store, CFG, path)
        self.assertEqual(again["events already there"], 3)
        self.assertNotIn("items imported", again)

        mr = rem.need(self.store, "mr:33352656:19842")
        self.assertEqual(
            (mr["ext_key"], mr["source"]), ("g/provetcloud!19842", "nh-gitlab")
        )
        self.assertEqual(rem.need(self.store, "provetcloud!19842")["id"], mr["id"])
        entries = remote_now(self.store, CFG)
        nudged = entries["ENT-4088 provetcloud!19842"]
        self.assertEqual(nudged.why, "waiting on @jussi.tikkanen, nudged")
        self.assertNotIn("ENT-9", entries)  # grey until a sync fills it in
        notes = self.store.note_entries(rem.need(self.store, "ENT-4088")["id"])
        self.assertIn("asked in Slack", notes[0])
        tasks = rem.open_tasks(
            rem.history(self.store)[rem.need(self.store, "ENT-4088")["id"]]
        )
        self.assertEqual(list(tasks), ["merge-1"])
        self.assertEqual(
            self.store.db.execute("SELECT username FROM reviewer_buddy").fetchone()[0],
            "heikki.peltola",
        )
        # dashgpt's database was only read.
        source = sqlite3.connect(path)
        self.assertEqual(
            source.execute("SELECT COUNT(*) FROM history_items").fetchone()[0], 3
        )
