"""Daily snapshots: the first run of a day copies the database with VACUUM
INTO, and snapshots older than KEEP days go. No cron, no git."""

from __future__ import annotations

import datetime
import re
from pathlib import Path

from . import paths
from .store import Store

KEEP = 14
NAME = re.compile(r"inbox-(\d{4}-\d{2}-\d{2})\.sqlite")


def daily(
    store: Store, folder: Path | None = None, today: datetime.date | None = None
) -> Path | None:
    """Takes today's snapshot unless there is one; returns it when taken."""
    folder = folder or paths.backups()
    today = today or datetime.date.today()
    target = folder / f"inbox-{today.isoformat()}.sqlite"
    taken = None
    if not target.exists():
        folder.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(".partial")
        partial.unlink(missing_ok=True)
        store.db.execute("VACUUM INTO ?", (str(partial),))
        partial.replace(target)
        taken = target
    prune(folder, today)
    return taken


def prune(folder: Path, today: datetime.date) -> list[Path]:
    oldest = today - datetime.timedelta(days=KEEP - 1)
    gone = []
    for path in folder.glob("inbox-*.sqlite"):
        match = NAME.fullmatch(path.name)
        if match and datetime.date.fromisoformat(match.group(1)) < oldest:
            path.unlink()
            gone.append(path)
    return gone
