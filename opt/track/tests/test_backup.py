from __future__ import annotations

import datetime
import sqlite3
import unittest

from support import StoreCase, seed
from track import backup

PLAN = "# demo\n\n| id | item | size | status |\n|-|-|-|-|\n| a | A | M | wip |\n"


class BackupTests(StoreCase):
    def test_one_snapshot_a_day_and_fourteen_kept(self) -> None:
        seed(self.store, "demo", PLAN)
        folder = self.root / "backups"
        day = datetime.date(2026, 12, 5)
        for old in range(1, 20):
            date = day - datetime.timedelta(days=old)
            (folder / f"inbox-{date.isoformat()}.sqlite").parent.mkdir(exist_ok=True)
            (folder / f"inbox-{date.isoformat()}.sqlite").write_text("")
        (folder / "notes.txt").write_text("not a snapshot")
        taken = backup.daily(self.store, folder, day)
        self.assertIsNotNone(taken)
        self.assertIsNone(backup.daily(self.store, folder, day))
        names = sorted(p.name for p in folder.glob("inbox-*.sqlite"))
        self.assertEqual(len(names), backup.KEEP)
        self.assertEqual(names[-1], "inbox-2026-12-05.sqlite")
        self.assertTrue((folder / "notes.txt").exists())
        copy = sqlite3.connect(folder / "inbox-2026-12-05.sqlite")
        count = copy.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        self.assertEqual(count, 2)  # the project and its ticket
        copy.close()


if __name__ == "__main__":
    unittest.main()
