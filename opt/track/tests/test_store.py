from __future__ import annotations

import json
import unittest

from support import StoreCase, seed
from track import changes
from track.model import TrackError

PLAN = """# demo

Why we do it.

| id | parent | item | size | status | decomp |
|----|--------|------|------|--------|--------|
| g  |        | G    | M    | todo   |        |
| a  | g      | A    | M    | wip    | 40%    |
| b  | g      | B    | S    | todo   |        |
"""


class StoreTests(StoreCase):
    def setUp(self) -> None:
        super().setUp()
        seed(self.store, "demo", PLAN, repos=[str(self.root / "repo")])

    def kinds(self, ticket: str) -> list[str]:
        item = self.store.item_id("demo", ticket)
        return [e["kind"] for e in self.store.events.of(item)]

    def test_wal_mode(self) -> None:
        mode = self.store.db.execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(mode, "wal")

    def test_extra_columns_and_order_survive(self) -> None:
        plan = self.store.load("demo")
        self.assertEqual(plan.header[-1], "decomp")
        self.assertEqual(plan.row("a")["decomp"], "40%")  # type: ignore[typeddict-item]
        self.assertEqual([r["id"] for r in plan.rows], ["g", "a", "b"])
        self.assertIn("| decomp |", self.store.plan_document("demo"))
        self.assertIn("Why we do it.", self.store.plan_text("demo"))

    def test_every_change_is_an_event_not_a_commit(self) -> None:
        plan = self.store.load("demo")
        changes.set_status(self.store, plan, "a", "done")
        self.assertEqual(self.kinds("a")[-1], "status")
        payload = json.loads(
            self.store.events.of(self.store.item_id("demo", "a"))[-1]["payload"]
        )
        self.assertEqual(
            payload,
            {"from": "agent", "to": "done", "from_reason": "work", "to_reason": ""},
        )
        self.assertEqual(
            self.store.log("demo", 1)[0].split(maxsplit=3)[-1], "demo: a agent→done"
        )

    def test_atomic_rolls_back_everything_inside(self) -> None:
        with self.assertRaises(TrackError), self.store.atomic():
            changes.note(self.store, self.store.load("demo"), "a", "kept?", "note")
            raise TrackError("boom")
        self.assertIsNone(self.store.notes("demo", "a"))

    def test_deleted_tickets_keep_their_events(self) -> None:
        plan = self.store.load("demo")
        changes.note(self.store, plan, "b", "evidence", "note")
        changes.delete(self.store, self.store.load("demo"), ["b"])
        self.assertNotIn("b", [r["id"] for r in self.store.load("demo").rows])
        self.assertIn("evidence", self.store.notes("demo", "b") or "")

    def test_hand_edited_notes_rewrite_and_later_notes_go_on(self) -> None:
        plan = self.store.load("demo")
        changes.note(self.store, plan, "a", "first", "note")
        changes.apply_edit(
            self.store,
            "demo",
            "a",
            "# demo/a\n\nfree text\n\n## 2026-01-01 10:00 note\n- fixed\n",
        )
        changes.note(self.store, plan, "a", "later", "handoff")
        notes = self.store.notes("demo", "a") or ""
        self.assertIn("free text", notes)
        self.assertNotIn("first", notes)
        self.assertLess(notes.index("later"), notes.index("fixed"))

    def test_hand_edited_plan_keeps_prose_and_changes_rows(self) -> None:
        text = self.store.plan_document("demo").replace("| B ", "| Bee ")
        changes.apply_edit(self.store, "demo", None, text + "\nMore prose.\n")
        self.assertEqual(self.store.load("demo").row("b")["item"], "Bee")
        self.assertIn("More prose.", self.store.plan_text("demo"))

    def test_project_here_picks_the_deepest_repo(self) -> None:
        (self.root / "repo" / "sub").mkdir(parents=True)
        self.store.create("inner", [str(self.root / "repo" / "sub")])
        self.assertEqual(self.store.project_here(str(self.root / "repo")), "demo")
        self.assertEqual(
            self.store.project_here(str(self.root / "repo" / "sub")), "inner"
        )
        self.assertIsNone(self.store.project_here(str(self.root)))


if __name__ == "__main__":
    unittest.main()


class MigrateTests(unittest.TestCase):
    def test_claims_move_to_the_seven_words_once(self) -> None:
        import sqlite3
        import tempfile
        from pathlib import Path

        from track.store import SCHEMA, SCHEMA_VERSION, SqliteStore

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "inbox.sqlite"
            db = sqlite3.connect(path)
            db.executescript(SCHEMA)
            db.execute(
                "INSERT INTO items (kind, project, slug, header, created, updated)"
                " VALUES ('project', 'p', 'p', '[\"id\", \"status\", \"attention\"]',"
                " 'x', 'x')"
            )
            rows = [
                ("a", "wip", ""),
                ("b", "review", "check it"),
                ("c", "landing", ""),
                ("d", "proposed", ""),
                ("e", "todo", "pick one"),
                ("f", "done", "stale flag"),
            ]
            for slug, state, attention in rows:
                db.execute(
                    "INSERT INTO items (kind, project, slug, parent, state, attention,"
                    " created, updated) VALUES ('ticket', 'p', ?, 1, ?, ?, 'x', 'x')",
                    (slug, state, attention),
                )
            # A remote item keeps the forge's word.
            db.execute(
                "INSERT INTO items (kind, source, project, slug, state, created,"
                " updated) VALUES ('mr', 'gl', '@gl', 'r!1', 'open', 'x', 'x')"
            )
            db.execute("PRAGMA user_version=3")
            db.commit()
            db.close()
            for _ in range(2):  # a second open finds it done
                store = SqliteStore(path)
                got = {
                    r["slug"]: (r["state"], r["reason"], r["why"], r["attention"])
                    for r in store.db.execute("SELECT * FROM items WHERE id > 1")
                }
                version = store.db.execute("PRAGMA user_version").fetchone()[0]
                header = store.project_row("p")["header"]
                store.close()
                self.assertEqual(version, SCHEMA_VERSION)
                self.assertEqual(
                    got,
                    {
                        "a": ("agent", "work", "", ""),
                        "b": ("user", "review", "", ""),
                        "c": ("agent", "land", "", ""),
                        "d": ("todo", "", "", ""),
                        "e": ("user", "task", "pick one", ""),
                        "f": ("done", "", "", ""),
                        "r!1": ("open", "", "", ""),
                    },
                )
                self.assertEqual(json.loads(header), ["id", "status"])


class OwnerTests(unittest.TestCase):
    def test_version_7_adds_owners_once(self) -> None:
        import sqlite3
        import tempfile
        from pathlib import Path

        from track.store import SqliteStore

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "inbox.sqlite"
            SqliteStore(path).close()
            db = sqlite3.connect(path)
            db.execute("ALTER TABLE items DROP COLUMN owner")
            for name in ("oth-refactors", "th04", "tr05", "misc"):
                db.execute(
                    "INSERT INTO items (kind, project, slug, created, updated)"
                    " VALUES ('project', ?, ?, 'x', 'x')",
                    (name, name),
                )
            db.execute("PRAGMA user_version=6")
            db.commit()
            db.close()
            for _ in range(2):  # the column exists the second time
                store = SqliteStore(path)
                got = dict(store.db.execute("SELECT slug, owner FROM items"))
                store.close()
                self.assertEqual(
                    got,
                    {"oth-refactors": "kuu", "th04": "koko", "tr05": "kuu", "misc": ""},
                )
            # A hand-over survives a reopen: the seed only fills empty owners.
            store = SqliteStore(path)
            store.set_owner("tr05", "koko")
            store.db.execute("PRAGMA user_version=6")
            store.close()
            store = SqliteStore(path)
            self.assertEqual(store.owner("tr05"), "koko")
            store.close()


class NestingTests(StoreCase):
    def test_a_nested_project_takes_its_parents_identity_and_owner(self) -> None:
        self.store.create("trx", [], "private", owner="kuu")
        self.store.create("tr06", [], under="trx")
        self.store.create("tr07", [], under="trx", owner="koko")
        self.assertEqual(self.store.project_parent("tr06"), "trx")
        self.assertIsNone(self.store.project_parent("trx"))
        self.assertEqual(self.store.owner("tr06"), "kuu")
        self.assertEqual(self.store.owner("tr07"), "koko")
        self.assertEqual(self.store.under("trx"), ["tr06", "tr07"])

    def test_handing_over_moves_everything_under_it(self) -> None:
        self.store.create("trx", [], owner="kuu")
        self.store.create("tr06", [], under="trx")
        self.store.create("deep", [], under="tr06")
        self.assertEqual(self.store.set_owner("trx", "koko"), "kuu")
        owners = {n: self.store.owner(n) for n in ("trx", "tr06", "deep")}
        self.assertEqual(owners, {"trx": "koko", "tr06": "koko", "deep": "koko"})
        item = self.store.project_row("trx")["id"]
        event = self.store.events.of(item, ("owner",))[-1]
        payload = json.loads(event["payload"])
        self.assertEqual(
            payload, {"from": "kuu", "to": "koko", "under": ["tr06", "deep"]}
        )

    def test_the_tools_hand_over_tabs_only(self) -> None:
        said = changes.new_project(self.store, "trx", [], owner="kuu")
        self.assertIn("a tab, owner kuu", said)
        said = changes.new_project(self.store, "tr06", [], under="trx")
        self.assertIn("under trx, owner kuu", said)
        with self.assertRaisesRegex(TrackError, "hand over trx instead"):
            changes.set_owner(self.store, "tr06", "koko")
        said = changes.set_owner(self.store, "trx", "Koko")
        self.assertIn("trx, tr06: owner kuu → koko", said)
        self.assertIn("already", changes.set_owner(self.store, "trx", "koko"))
        changes.set_owner(self.store, "trx", "user")
        self.assertEqual(self.store.owner("tr06"), "")
