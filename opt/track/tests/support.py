"""Shared test helpers: a throwaway home, a store that keeps change messages."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from track import store as track_store  # noqa: E402
from track.markdown import Notes, parse_plan  # noqa: E402
from track.store import SqliteStore  # noqa: E402

# Nothing a test runs may reach the real ~/.config/track.
os.environ["TRACK_HOME"] = tempfile.mkdtemp(prefix="track-test-home-")
# A follow that fails raises in tests: a derive bug fails the suite
# instead of degrading to a log line as it does in use.
track_store.STRICT = True
for name in (
    "TRACK_DB",
    "TRACK_CONFIG",
    "TRACK_BACKUPS",
    "TRACK_AGENT",
    "TRACK_DERIVE_LOG",
):
    os.environ.pop(name, None)


class Store(SqliteStore):
    """Keeps change messages, as the old track's tests kept commit messages."""

    def __init__(self, path: Path, actor: str = "user") -> None:
        super().__init__(path, actor=actor)
        self.commits: list[str] = []

    def commit(self, message: str) -> None:
        self.commits.append(message)
        super().commit(message)


def seed(
    store: SqliteStore, name: str, text: str, repos: list[str] | None = None
) -> None:
    """Puts plan.md text in the store, as a hand edit of the plan would."""
    plan, prose = parse_plan(text, name)
    with store.atomic():
        if name not in store.projects():
            store.create(name, repos or [])
        store.set_prose(name, prose)
        store.save(plan)


class NoteFile:
    """A ticket's notes behind the file methods the old track's tests used."""

    class Parent:
        def mkdir(self, *args: object, **kwargs: object) -> None:
            pass

    parent = Parent()

    def __init__(self, store: SqliteStore, name: str, ticket: str) -> None:
        self.store, self.name, self.ticket = store, name, ticket

    def exists(self) -> bool:
        if not self.ticket:
            return self.store.notes(self.name, "") is not None
        return self.ticket in self.store.noted(self.name)

    def read_text(self) -> str:
        text = self.store.notes(self.name, self.ticket)
        if text is None or not self.exists():
            raise FileNotFoundError(self.ticket)
        return text

    def write_text(self, text: str) -> None:
        self.store.write_notes(self.name, self.ticket, Notes.parse(text))


class StoreCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root / "inbox.sqlite")
        self.addCleanup(self.store.close)


def remote_now(store, cfg, identity=None) -> dict:
    """NOW's remote items by how a line names them (ENT-4 repo!12): those
    shown with a live state and not buried."""
    from track import remote as rem
    from track import state

    return {
        where: found
        for row, found, shown, where in state.remote_states(store, cfg, identity)
        if shown and found.live and rem.burial(store, row["id"]) is None
    }
