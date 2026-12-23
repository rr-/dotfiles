"""Where plans live: one sqlite file, every change an event.

Items are projects, groups and leaves (and later remote tickets and MRs).
Events are append-only: status changes, notes, handoffs, decisions and
their talk, and one "change" event per tool call saying what it did, in
place of the commit the plans repository took. A ticket's notes are its
note and handoff events, newest first; a hand edit of the notes appends a
rewrite event that later notes go on from.

The methods mirror the old track's FileStore, so its rules (changes.py) run
unchanged on top. The connection runs in WAL mode; writes go in short
transactions, and atomic() groups several into one.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import sqlite3
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from . import paths
from .decisions import Decision, Message
from .decisions import number as decision_number
from .markdown import (
    TABLE,
    Notes,
    bullets,
    entry,
    render_plan,
    strip_table,
)
from .model import Plan, Row, TrackError, Word

# Tests set this: a follow that fails raises instead of being logged.
STRICT = False
# meta: the newest event when the stored columns were last brought up to
# date. A newer one means a writer did not follow (old code still running
# during an upgrade); "" that a follow failed. Either way readers work
# everything out until a follow refreshes it all.
DERIVED_UPTO = "derived_upto"
# meta: when and why the last follow failed; "" once one succeeds.
DERIVE_ERROR = "derive_error"

SCHEMA_VERSION = 14
DEFAULT_HEADER = ["id", "parent", "item", "size", "status"]
# Row columns the items table holds itself; any other goes to extra.
COLUMN_FIELDS = {
    "item": "title",
    "size": "size",
    "status": "state",
    "origin": "origin",
    "reason": "reason",
    "why": "why",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS items (
    id          INTEGER PRIMARY KEY,
    identity    TEXT NOT NULL DEFAULT 'private',
    kind        TEXT NOT NULL,              -- project | ticket | mr
    source      TEXT NOT NULL DEFAULT 'local',
    ext_key     TEXT,
    project     TEXT NOT NULL,              -- the project's name; its own for a project
    slug        TEXT NOT NULL,
    parent      INTEGER REFERENCES items(id),
    title       TEXT NOT NULL DEFAULT '',
    state       TEXT NOT NULL DEFAULT 'todo',
    size        TEXT NOT NULL DEFAULT '',
    pos         INTEGER NOT NULL DEFAULT 0,
    origin      TEXT NOT NULL DEFAULT '',
    attention   TEXT NOT NULL DEFAULT '',
    extra       TEXT NOT NULL DEFAULT '{}',  -- other plan columns, by name
    status_line TEXT NOT NULL DEFAULT '',
    body        TEXT NOT NULL DEFAULT '',    -- a project's plan prose
    notes_extra TEXT NOT NULL DEFAULT '',    -- free text above the dated notes
    header      TEXT NOT NULL DEFAULT '[]',  -- a project's column order
    repos       TEXT NOT NULL DEFAULT '[]',
    review      TEXT NOT NULL DEFAULT '',    -- unused: the retired unattended flag
    remote      TEXT,
    synced_at   TEXT,
    created     TEXT NOT NULL,
    updated     TEXT NOT NULL,
    deleted     TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS items_live
    ON items(project, kind, slug) WHERE deleted IS NULL;
CREATE INDEX IF NOT EXISTS items_parent ON items(parent);
CREATE TABLE IF NOT EXISTS links (
    item    INTEGER NOT NULL REFERENCES items(id),
    other   TEXT NOT NULL,                   -- an item id, a branch or a URL
    via     TEXT NOT NULL,                   -- key | branch | slug | remote | manual | unlinked | url
    created TEXT NOT NULL,
    PRIMARY KEY (item, other, via)
);
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY,
    item    INTEGER REFERENCES items(id),
    kind    TEXT NOT NULL,
    at      TEXT NOT NULL,
    actor   TEXT NOT NULL,
    session TEXT,
    payload TEXT NOT NULL DEFAULT '{}',
    key     TEXT UNIQUE                      -- set by imports, so a rerun adds nothing
);
CREATE INDEX IF NOT EXISTS events_item ON events(item, id);
CREATE TABLE IF NOT EXISTS threads (
    id          INTEGER PRIMARY KEY,
    num         INTEGER NOT NULL UNIQUE,     -- q12
    item        INTEGER NOT NULL REFERENCES items(id),
    anchor      TEXT NOT NULL DEFAULT '{}',
    question    TEXT NOT NULL,
    options     TEXT NOT NULL DEFAULT '[]',
    pick        INTEGER,
    context     TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'open',
    answer      TEXT NOT NULL DEFAULT '',
    answered_by TEXT NOT NULL DEFAULT '',
    created     TEXT NOT NULL,
    answered    TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS messages (
    id     INTEGER PRIMARY KEY,
    thread INTEGER NOT NULL REFERENCES threads(id),
    author TEXT NOT NULL,
    text   TEXT NOT NULL,
    at     TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS messages_once ON messages(thread, author, at);
CREATE TABLE IF NOT EXISTS sync_state (
    connector  TEXT PRIMARY KEY,
    cursor     TEXT,
    last_ok    TEXT,
    last_error TEXT
);
"""


# Version 2: threads also hold git review's code threads (kind "code"), so
# a thread may have no q-number and no item; messages keep the record id.
THREAD_COLUMNS = (
    "id, num, item, anchor, question, options, pick, context, status, answer,"
    " answered_by, created, answered"
)
MIGRATE_2 = (
    """CREATE TABLE threads_v2 (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL DEFAULT 'decision',  -- decision | code
    num         INTEGER UNIQUE,              -- q12; code threads have none
    item        INTEGER REFERENCES items(id),  -- none: a code thread no item claims
    repo        TEXT,                        -- code: the repository it is about
    ref         TEXT,                        -- code: git review's record id
    record      TEXT,                        -- code: the root record, merged
    anchor      TEXT NOT NULL DEFAULT '{}',
    question    TEXT NOT NULL,
    options     TEXT NOT NULL DEFAULT '[]',
    pick        INTEGER,
    context     TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'open',
    answer      TEXT NOT NULL DEFAULT '',
    answered_by TEXT NOT NULL DEFAULT '',
    created     TEXT NOT NULL,
    answered    TEXT NOT NULL DEFAULT ''
)""",
    f"INSERT INTO threads_v2 ({THREAD_COLUMNS}) SELECT {THREAD_COLUMNS} FROM threads",
    "DROP TABLE threads",
    "ALTER TABLE threads_v2 RENAME TO threads",
    "CREATE UNIQUE INDEX threads_ref ON threads(repo, ref) WHERE ref IS NOT NULL",
    "CREATE INDEX threads_item ON threads(item)",
    "ALTER TABLE messages ADD COLUMN ref TEXT",
    "ALTER TABLE messages ADD COLUMN record TEXT",
    "DROP INDEX messages_once",
    "CREATE UNIQUE INDEX messages_once ON messages(thread, author, at)"
    " WHERE ref IS NULL",
    "CREATE UNIQUE INDEX messages_ref ON messages(thread, ref) WHERE ref IS NOT NULL",
)
# Version 3: remote items (tickets and change requests a connector syncs)
# are found by their key, and links by what they point at.
MIGRATE_3 = (
    "CREATE INDEX IF NOT EXISTS items_ext ON items(source, ext_key)",
    "CREATE INDEX IF NOT EXISTS links_other ON links(other)",
)
# Version 5: a local ticket's claim is one of seven words with a reason and
# a line for people; the retired words map onto them, and a ticket flagged
# for the user's attention becomes the user's task. Remote items keep the
# forge's state. The attention column stays, emptied, unread.
LOCAL = "source = 'local' AND kind = 'ticket'"
MIGRATE_5 = (
    f"UPDATE items SET state = 'user', reason = 'task', why = attention"
    f" WHERE {LOCAL} AND attention != '' AND state NOT IN ('done', 'none', 'review')",
    f"UPDATE items SET state = 'agent', reason = 'work' WHERE {LOCAL} AND state = 'wip'",
    f"UPDATE items SET state = 'user', reason = 'review'"
    f" WHERE {LOCAL} AND state = 'review'",
    f"UPDATE items SET state = 'agent', reason = 'land'"
    f" WHERE {LOCAL} AND state = 'landing'",
    f"UPDATE items SET state = 'todo' WHERE {LOCAL} AND state = 'proposed'",
    "UPDATE items SET attention = '' WHERE attention != ''",
)
# Version 6: the agents' sessions, so news reaches each one in its scope
# (sessions.py). Self-contained: it only adds a table.
MIGRATE_SESSIONS = (
    """CREATE TABLE IF NOT EXISTS sessions (
    id          TEXT PRIMARY KEY,           -- Claude session id, Codex thread UUID
    harness     TEXT NOT NULL,              -- claude | codex
    agent       TEXT NOT NULL,              -- kuu | koko
    codex_home  TEXT NOT NULL DEFAULT '',   -- for codex queue
    thread      TEXT NOT NULL DEFAULT '',   -- Codex thread UUID, '' when unknown
    transcript  TEXT NOT NULL DEFAULT '',   -- its transcript (Codex: the rollout)
    pid         INTEGER,
    cwd         TEXT,
    branch      TEXT,
    item        INTEGER REFERENCES items(id),  -- the branch's item, or NULL
    pane        TEXT NOT NULL DEFAULT '',   -- $TMUX_PANE; display and jump only
    status      TEXT NOT NULL,              -- working | idle | ended
    doing       TEXT NOT NULL DEFAULT '',   -- last prompt or tool, one line
    started     TEXT NOT NULL,
    last_active TEXT NOT NULL,              -- last prompt or tool call
    last_event  INTEGER NOT NULL DEFAULT 0  -- newest event id it has looked at
)""",
)
# Version 10: which session works on a ticket (sessions.py). The latest
# session to act on a ticket through track holds it; the other sessions of
# the same agent stop hearing its news while the holder is alive.
MIGRATE_CLAIMS = (
    """CREATE TABLE IF NOT EXISTS claims (
    project     TEXT NOT NULL,
    slug        TEXT NOT NULL,
    session     TEXT NOT NULL REFERENCES sessions(id),
    at          TEXT NOT NULL,
    PRIMARY KEY (project, slug)
)""",
)
# Version 7: a project's owner, the agent that rows it ('' for the user).
# Children inherit it: the column on a project row holds the owner in
# force, and a nested project takes its parent's when created. The plans
# that existed before it get theirs once.
FIRST_OWNERS = {"oth-refactors": "kuu", "th04": "koko", "tr05": "kuu"}
# Version 8 was never used here. Version 9: a link may be a URL attached
# by hand (via 'url'), with a title to show it by (links.py).


def now() -> str:
    return datetime.datetime.now().isoformat(timespec="microseconds")


def stamp(at: str) -> str:
    """An event time as a note heading shows it: YYYY-MM-DD HH:MM."""
    return at[:16].replace("T", " ")


# What derive.py stores on each item: its state (st_*; st_word NULL until
# worked out); where it sits (up_item or up_heading, its tab, the project a
# remote item routes into, whether it is linked to the item it sits under,
# and the ids of the items linked to it, as JSON; tab NULL until worked
# out); and whether a bury hides it.
STATE_COLUMNS = (
    "st_word",
    "st_reason",
    "st_why",
    "st_since",
    "st_own",
    "st_shown",
    "st_where",
)
PLACE_COLUMNS = ("up_item", "up_heading", "tab", "routed", "up_linked", "linked")
DERIVED_COLUMNS = (
    ("st_word", "TEXT"),
    ("st_reason", "TEXT"),
    ("st_why", "TEXT"),
    ("st_since", "TEXT"),
    ("st_own", "INTEGER"),
    ("st_shown", "INTEGER"),
    ("st_where", "TEXT"),
    ("up_item", "INTEGER"),
    ("up_heading", "TEXT"),
    ("tab", "TEXT"),
    ("routed", "TEXT"),
    ("up_linked", "INTEGER"),
    ("linked", "TEXT"),
    ("buried", "INTEGER"),
)
# The ref a synced item's URL gives a link (remote.refs, clean_url).
URL = "json_extract(remote, '$.url')"
URL_REF = (
    f"rtrim(CASE WHEN instr({URL}, '#') > 0"
    f" THEN substr({URL}, 1, instr({URL}, '#') - 1) ELSE {URL} END, '/')"
)
REMOTE_PARENT = "json_extract(remote, '$.parent')"
PLACED_UNDER = "json_extract(payload, '$.under')"
# Version 12: what a write's follow (derive.py) looks up instead of
# reading every row: the items a link's ref names, the items under one as
# stored, a synced ticket's parent key, and what was placed under an item.
MIGRATE_DERIVE = (
    "CREATE INDEX IF NOT EXISTS items_key ON items(ext_key)",
    f"CREATE INDEX IF NOT EXISTS items_url ON items({URL_REF})"
    " WHERE kind IN ('ticket', 'mr') AND source != 'local'",
    f"CREATE INDEX IF NOT EXISTS items_remote_parent ON items(source, {REMOTE_PARENT})"
    " WHERE kind = 'ticket' AND source != 'local'",
    "CREATE INDEX IF NOT EXISTS items_up ON items(up_item)",
    f"CREATE INDEX IF NOT EXISTS events_under ON events({PLACED_UNDER})"
    " WHERE kind = 'place'",
)
CLOSES = "json_extract(payload, '$.opened')"
# Version 13: the close of a review_opened, which open_reviews asks of
# every review ever opened; without it each one reads every event.
MIGRATE_CLOSES = (
    f"CREATE INDEX IF NOT EXISTS events_closes ON events({CLOSES})"
    " WHERE kind = 'review_closed'",
)
# Version 14: the remote items a purge deleted for good (remote.purge),
# each with what it looked like when buried, so that a sync seeing it
# unchanged does not bring it back; one that has changed comes back new.
MIGRATE_FORGOTTEN = (
    """CREATE TABLE IF NOT EXISTS forgotten (
    source      TEXT NOT NULL,
    ext_key     TEXT NOT NULL,
    fingerprint TEXT NOT NULL,              -- JSON, as its bury recorded it
    at          TEXT NOT NULL,
    PRIMARY KEY (source, ext_key)
)""",
)
# A remote payload as a look shows it: only what its rows draw.
SHOWN_REMOTE = ("ref", "url", "project", "target", "pipeline", "approvals")

# What a write touched, for the derived state to follow before its commit
# (section 2 of DESIGN.md). TEMP: each connection records its own writes.
# Every table a state is worked out from; sessions and claims are not.
WATCH = """
CREATE TEMP TABLE IF NOT EXISTS deriving (flag INTEGER);
CREATE TEMP TABLE IF NOT EXISTS touched (
    item    INTEGER,
    project TEXT,
    ref     TEXT,             -- what a link names
    -- item (its row), row (a column a place follows from), child (it was
    -- a changed row's parent), project (a project's name, nesting or
    -- retiring), link, thread, or an event's kind
    kind    TEXT
);
CREATE TEMP TRIGGER IF NOT EXISTS touch_item_add AFTER INSERT ON main.items
BEGIN
    INSERT INTO touched VALUES (NEW.id, NEW.project, NULL, 'item');
    INSERT INTO touched VALUES (NEW.id, NULL, NULL, 'row');
    INSERT INTO touched SELECT NULL, NULL, NULL, 'project' WHERE NEW.kind = 'project';
END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_item_change AFTER UPDATE ON main.items
WHEN NOT EXISTS (SELECT 1 FROM temp.deriving)
BEGIN
    INSERT INTO touched VALUES (NEW.id, NEW.project, NULL, 'item');
    INSERT INTO touched VALUES (NULL, OLD.project, NULL, 'item');
    INSERT INTO touched SELECT NEW.id, NULL, NULL, 'row'
    WHERE OLD.parent IS NOT NEW.parent OR OLD.project IS NOT NEW.project
        OR OLD.kind IS NOT NEW.kind OR OLD.source IS NOT NEW.source
        OR OLD.slug IS NOT NEW.slug OR OLD.ext_key IS NOT NEW.ext_key
        OR OLD.remote IS NOT NEW.remote OR OLD.identity IS NOT NEW.identity
        OR OLD.deleted IS NOT NEW.deleted;
    INSERT INTO touched SELECT OLD.parent, NULL, NULL, 'child'
    WHERE OLD.parent IS NOT NULL AND (OLD.parent IS NOT NEW.parent
        OR OLD.project IS NOT NEW.project OR OLD.deleted IS NOT NEW.deleted);
    INSERT INTO touched SELECT NULL, NULL, NULL, 'project'
    WHERE 'project' IN (OLD.kind, NEW.kind) AND (OLD.kind IS NOT NEW.kind
        OR OLD.slug IS NOT NEW.slug OR OLD.parent IS NOT NEW.parent
        OR OLD.state IS NOT NEW.state OR OLD.reason IS NOT NEW.reason
        OR OLD.deleted IS NOT NEW.deleted);
END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_item_drop AFTER DELETE ON main.items
BEGIN
    INSERT INTO touched VALUES (OLD.id, OLD.project, NULL, 'item');
    INSERT INTO touched VALUES (OLD.id, NULL, NULL, 'row');
    INSERT INTO touched VALUES (OLD.parent, NULL, NULL, 'child');
    INSERT INTO touched SELECT NULL, NULL, NULL, 'project' WHERE OLD.kind = 'project';
END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_event AFTER INSERT ON main.events
BEGIN INSERT INTO touched VALUES (NEW.item, NULL, NULL, NEW.kind); END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_link_add AFTER INSERT ON main.links
BEGIN INSERT INTO touched VALUES (NEW.item, NULL, NEW.other, 'link'); END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_link_change AFTER UPDATE ON main.links
BEGIN
    INSERT INTO touched VALUES (OLD.item, NULL, OLD.other, 'link');
    INSERT INTO touched VALUES (NEW.item, NULL, NEW.other, 'link');
END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_link_drop AFTER DELETE ON main.links
BEGIN INSERT INTO touched VALUES (OLD.item, NULL, OLD.other, 'link'); END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_thread_add AFTER INSERT ON main.threads
BEGIN INSERT INTO touched VALUES (NEW.item, NULL, NULL, 'thread'); END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_thread_change AFTER UPDATE ON main.threads
BEGIN
    INSERT INTO touched VALUES (OLD.item, NULL, NULL, 'thread');
    INSERT INTO touched VALUES (NEW.item, NULL, NULL, 'thread');
END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_thread_drop AFTER DELETE ON main.threads
BEGIN INSERT INTO touched VALUES (OLD.item, NULL, NULL, 'thread'); END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_message_add AFTER INSERT ON main.messages
BEGIN
    INSERT INTO touched
    SELECT item, NULL, NULL, 'thread' FROM threads WHERE id = NEW.thread;
END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_message_change AFTER UPDATE ON main.messages
BEGIN
    INSERT INTO touched SELECT item, NULL, NULL, 'thread' FROM threads
    WHERE id IN (OLD.thread, NEW.thread);
END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_message_drop AFTER DELETE ON main.messages
BEGIN
    INSERT INTO touched
    SELECT item, NULL, NULL, 'thread' FROM threads WHERE id = OLD.thread;
END;
"""


def among_items(column: str, items: list[int] | None) -> tuple[str, list[int]]:
    """A query's AND clause keeping the rows whose column is one of the
    items, and its arguments; nothing when items is None."""
    if items is None:
        return "", []
    return f" AND {column} IN ({','.join('?' * len(items))})", list(items)


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=10000")
    return db


def snapshot(source: Path, target: Path) -> None:
    """Copies a database read-only into a new file, even while it is in use."""
    reader = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    writer = sqlite3.connect(target)
    try:
        reader.backup(writer)
    finally:
        writer.close()
        reader.close()


class SqliteStore:
    def __init__(
        self,
        path: Path | None = None,
        actor: str = "user",
        session: str | None = None,
    ) -> None:
        self.path = path or paths.database()
        self.home = self.path
        self.actor = actor
        self.session = session or os.environ.get("CLAUDE_SESSION_ID") or None
        self.db = connect(self.path)
        self.items = ItemStore(self)
        self.events = EventStore(self)
        self.links = LinkStore(self)
        self.threads = ThreadStore(self)
        self.sessions = SessionStore(self)
        self.sync = SyncStore(self)
        self.reviewers = ReviewerStore(self)
        self.depth = 0
        self.tx_at: str | None = None
        self.tx_from = 0
        self.project_touched = ""
        # What memo() keeps, and the database's version it was read at.
        self.memos: dict[Any, Any] = {}
        self.memo_version: tuple[int, int] | None = None
        # What stamp() last said, and the database's version it was read at.
        self.stamped: tuple[Any, ...] = ()
        self.stamp_version: tuple[int, int] | None = None
        # Writes are watched once migrated: the triggers name its columns.
        self.watching = False
        self.migrate()
        self.db.executescript(WATCH)
        self.watching = True

    def memo(self, key: Any, compute: Callable[[], Any]) -> Any:
        """compute(), kept while the database stays as it was read: until
        this connection changes it or another commits. One look at the
        live view asks the same whole-database questions many times over.
        Never kept inside a transaction, which may still roll back; the
        result is shared, so callers must not change it."""
        if self.db.in_transaction:
            return compute()
        version = self.version()
        if version != self.memo_version:
            self.memo_version, self.memos = version, {}
        if key not in self.memos:
            self.memos[key] = compute()
        return self.memos[key]

    def version(self) -> tuple[int, int]:
        """Moves whenever the database changes: another connection commits
        (data_version) or this one writes (total_changes)."""
        return (
            self.db.execute("PRAGMA data_version").fetchone()[0],
            self.db.total_changes,
        )

    def stamp(self) -> tuple[Any, ...]:
        """Moves when what a reader shows may have changed: an event (every
        change to an item writes one), a link, a thread or message, a claim,
        a connector's state, a fact in meta, or a session's status. Not on
        what churns while agents work: a session's last activity, folder,
        branch and doing (hooks write them on every tool call), a sync
        writing back what it already had. A reader looks at those again on
        its own clock. Asked only when the database changed."""
        version = self.version()
        if version == self.stamp_version:
            return self.stamped
        counts = self.db.execute(
            "SELECT (SELECT MAX(id) FROM events),"
            " (SELECT MAX(id) FROM items), (SELECT COUNT(*) FROM items),"
            " (SELECT COUNT(*) FROM threads), (SELECT MAX(id) FROM threads),"
            " (SELECT COUNT(*) FROM threads WHERE status = 'open'),"
            " (SELECT COUNT(*) FROM messages), (SELECT MAX(id) FROM messages)"
        ).fetchone()
        rows = (
            # A sync drops and adds its links again: what, not when.
            "SELECT COUNT(*), TOTAL(item), TOTAL(LENGTH(other)),"
            " TOTAL(LENGTH(via)), TOTAL(LENGTH(title)) FROM links",
            "SELECT project, slug, session FROM claims ORDER BY project, slug",
            "SELECT * FROM sync_state ORDER BY connector",
            "SELECT * FROM meta ORDER BY key",
            "SELECT id, harness, agent, thread, pid, item, pane, status"
            " FROM sessions ORDER BY id",
        )
        self.stamp_version = version
        self.stamped = (
            tuple(counts),
            *(tuple(map(tuple, self.db.execute(sql))) for sql in rows),
        )
        return self.stamped

    def migrate(self) -> None:
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            # executescript commits on its own, so it runs outside atomic().
            self.db.executescript(SCHEMA)
            self.db.execute("PRAGMA user_version=1")
        if version < 2:
            # Rebuilding threads needs foreign keys off, outside a transaction.
            self.db.execute("PRAGMA foreign_keys=OFF")
            try:
                self.db.execute("BEGIN IMMEDIATE")
                try:
                    # Another process may have migrated while this one waited.
                    if self.db.execute("PRAGMA user_version").fetchone()[0] < 2:
                        for statement in MIGRATE_2:
                            self.db.execute(statement)
                        self.db.execute("PRAGMA user_version=2")
                    self.db.execute("COMMIT")
                except BaseException:
                    self.db.execute("ROLLBACK")
                    raise
            finally:
                self.db.execute("PRAGMA foreign_keys=ON")
        if version < 3:
            with self.atomic():
                if self.db.execute("PRAGMA user_version").fetchone()[0] < 3:
                    for statement in MIGRATE_3:
                        self.db.execute(statement)
                    self.db.execute("PRAGMA user_version=3")
        # Version 4 was never used: an early draft of 6 held it.
        if version < 5:
            with self.atomic():
                if self.db.execute("PRAGMA user_version").fetchone()[0] < 5:
                    self.migrate_5()
                    self.db.execute("PRAGMA user_version=5")

        self.step(6, MIGRATE_SESSIONS)
        if self.db.execute("PRAGMA user_version").fetchone()[0] < 7:
            with self.atomic():
                if self.db.execute("PRAGMA user_version").fetchone()[0] < 7:
                    self.migrate_7()
                    self.db.execute("PRAGMA user_version=7")
        if self.db.execute("PRAGMA user_version").fetchone()[0] < 9:
            with self.atomic():
                if self.db.execute("PRAGMA user_version").fetchone()[0] < 9:
                    self.migrate_9()
                    self.db.execute("PRAGMA user_version=9")
        if self.db.execute("PRAGMA user_version").fetchone()[0] < 10:
            with self.atomic():
                if self.db.execute("PRAGMA user_version").fetchone()[0] < 10:
                    for statement in MIGRATE_CLAIMS:
                        self.db.execute(statement)
                    self.db.execute("PRAGMA user_version=10")
        if self.db.execute("PRAGMA user_version").fetchone()[0] < 11:
            with self.atomic():
                if self.db.execute("PRAGMA user_version").fetchone()[0] < 11:
                    columns = {
                        r[1] for r in self.db.execute("PRAGMA table_info(items)")
                    }
                    # Each item's state, and where it sits, as worked out at
                    # the last write that could change them (derive.py).
                    for column, kind in DERIVED_COLUMNS:
                        if column not in columns:
                            self.db.execute(
                                f"ALTER TABLE items ADD COLUMN {column} {kind}"
                            )
                    self.db.execute("PRAGMA user_version=11")
            # Filled by the first write, which finds no config fingerprint.
        self.step(12, MIGRATE_DERIVE)
        self.step(13, MIGRATE_CLOSES)
        self.step(14, MIGRATE_FORGOTTEN)

    def migrate_9(self) -> None:
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(links)")}
        if "title" not in columns:
            self.db.execute(
                "ALTER TABLE links ADD COLUMN title TEXT NOT NULL DEFAULT ''"
            )

    def migrate_7(self) -> None:
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(items)")}
        if "owner" not in columns:
            self.db.execute(
                "ALTER TABLE items ADD COLUMN owner TEXT NOT NULL DEFAULT ''"
            )
        for name, agent in FIRST_OWNERS.items():
            self.db.execute(
                "UPDATE items SET owner = ? WHERE kind = 'project' AND slug = ?"
                " AND owner = '' AND deleted IS NULL",
                (agent, name),
            )

    def migrate_5(self) -> None:
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(items)")}
        for column in ("reason", "why"):
            if column not in columns:
                self.db.execute(
                    f"ALTER TABLE items ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
                )
        for statement in MIGRATE_5:
            self.db.execute(statement)
        for row in self.db.execute(
            "SELECT id, header FROM items WHERE kind = 'project'"
        ).fetchall():
            header = json.loads(row["header"])
            if "attention" in header:
                header.remove("attention")
                self.db.execute(
                    "UPDATE items SET header = ? WHERE id = ?",
                    (json.dumps(header), row["id"]),
                )

    def step(self, number: int, statements: tuple[str, ...]) -> None:
        """One migration that only adds: run once, in one transaction."""
        if self.db.execute("PRAGMA user_version").fetchone()[0] >= number:
            return
        with self.atomic():
            if self.db.execute("PRAGMA user_version").fetchone()[0] < number:
                for statement in statements:
                    self.db.execute(statement)
                self.db.execute(f"PRAGMA user_version={number}")

    def close(self) -> None:
        # A write outside atomic() left its touches for the next commit.
        if self.watching and self.touched_any():
            with self.atomic():
                pass
        self.watching = False
        self.db.close()

    def touched_any(self) -> bool:
        if not self.watching:
            return False
        return self.db.execute("SELECT 1 FROM touched LIMIT 1").fetchone() is not None

    def pending(self) -> bool:
        """This transaction wrote what the stored derived state does not
        follow yet."""
        return self.db.in_transaction and self.touched_any()

    def take_touched(
        self,
    ) -> tuple[dict[int, set[str]], set[str], set[str], set[str]]:
        """What this connection's writes touched since the last take: items
        with the kinds of write each took, projects, link refs, and every
        kind of write."""
        items: dict[int, set[str]] = {}
        projects: set[str] = set()
        refs: set[str] = set()
        kinds: set[str] = set()
        for item, project, ref, kind in self.db.execute("SELECT * FROM touched"):
            if item is not None:
                items.setdefault(item, set()).add(kind)
            if project:
                projects.add(project)
            if ref:
                refs.add(ref)
            kinds.add(kind)
        self.db.execute("DELETE FROM touched")
        return items, projects, refs, kinds

    def set_busy_timeout(self, ms: int) -> None:
        self.db.execute(f"PRAGMA busy_timeout={ms}")

    def copy_to(self, target: Path) -> None:
        """A consistent copy of the database, as a new file."""
        self.db.execute("VACUUM INTO ?", (str(target),))

    @contextlib.contextmanager
    def atomic(self) -> Iterator[None]:
        """One transaction around everything inside, however deeply nested."""
        if self.depth == 0:
            self.db.execute("BEGIN IMMEDIATE")
            # One call, one moment: its events share the time.
            self.tx_at = now()
            # The newest event before this transaction's own: derive.py
            # checks every writer since its last follow followed too.
            self.tx_from = self.events.last_id()
        self.depth += 1
        try:
            yield
        except BaseException:
            self.depth -= 1
            if self.depth == 0:
                self.tx_at = None
                self.db.execute("ROLLBACK")
            raise
        if self.depth == 1:
            try:
                self.follow()
            except BaseException:
                self.depth, self.tx_at = 0, None
                self.db.execute("ROLLBACK")
                raise
        self.depth -= 1
        if self.depth == 0:
            self.tx_at = None
            self.db.execute("COMMIT")

    def follow(self) -> None:
        """Brings the derived state of what this transaction touched up to
        date, inside it: the write and its consequences commit together.
        A follow that fails never costs the write: its derived writes roll
        back, the stored columns are marked untrusted (readers work
        everything out, the next follow refreshes it all), and the error
        is logged and shown in the view's header. Tests set STRICT."""
        if not self.touched_any():
            return
        touched = self.take_touched()
        self.db.execute("SAVEPOINT follow")
        try:
            # derive imports this module through state.py, so it is loaded
            # here. Long-running processes (cli, the MCP server) import it
            # at start: a deploy under them never mixes two versions. Keep
            # derive.py importable by the store.py before it all the same:
            # a process started before this rule loads it here.
            from . import derive

            derive.follow(self, *touched)
        except Exception as error:
            self.db.execute("ROLLBACK TO follow")
            self.db.execute("RELEASE follow")
            if STRICT:
                raise
            self.follow_failed(error)
            return
        self.db.execute("RELEASE follow")
        if self.sync.meta(DERIVE_ERROR):
            self.sync.set_meta(DERIVE_ERROR, "")

    def follow_failed(self, error: Exception) -> None:
        said = f"{type(error).__name__}: {error}"
        self.sync.set_meta(DERIVED_UPTO, "")
        self.sync.set_meta(DERIVE_ERROR, f"{now()} {said}")
        try:
            with paths.derive_log().open("a") as log:
                log.write(f"{now()} pid {os.getpid()} {said}\n")
                log.write("".join(traceback.format_exception(error)))
        except OSError:
            pass

    # Events

    def event(
        self,
        item: int | None,
        kind: str,
        payload: dict[str, Any] | None = None,
        at: str | None = None,
        key: str | None = None,
        actor: str | None = None,
    ) -> bool:
        """Appends an event; with a key seen before, adds nothing and says so."""
        return self.events.add(item, kind, payload, at, key, actor)

    # Items

    def project_row(self, name: str) -> sqlite3.Row:
        found = self.db.execute(
            "SELECT * FROM items WHERE kind = 'project' AND slug = ? AND deleted IS NULL",
            (name,),
        ).fetchone()
        if found is None:
            raise TrackError(f"no project {name}")
        return found

    def ticket_rows(self, name: str, deleted: bool = False) -> list[sqlite3.Row]:
        query = "SELECT * FROM items WHERE kind = 'ticket' AND project = ?"
        if not deleted:
            query += " AND deleted IS NULL"
        return self.db.execute(query + " ORDER BY pos, id", (name,)).fetchall()

    def item_id(self, name: str, ticket: str) -> int:
        """The project's item for "", else the ticket's; a deleted ticket's
        last item when no live one has the id."""
        if not ticket:
            return self.project_row(name)["id"]
        # The live one through items_live; the scan below only when none is.
        found = self.db.execute(
            "SELECT id FROM items WHERE project = ? AND kind = 'ticket' AND slug = ?"
            " AND deleted IS NULL",
            (name, ticket),
        ).fetchone()
        if found is not None:
            return found[0]
        found = self.db.execute(
            "SELECT id FROM items WHERE kind = 'ticket' AND project = ? AND slug = ?"
            " ORDER BY deleted IS NOT NULL, id DESC",
            (name, ticket),
        ).fetchone()
        if found is None:
            raise TrackError(f"{name}: no ticket {ticket}")
        return found[0]

    def item(self, id: int) -> sqlite3.Row:
        return self.db.execute("SELECT * FROM items WHERE id = ?", (id,)).fetchone()

    # Projects

    def projects(self, identity: str | None = None) -> list[str]:
        query = "SELECT slug FROM items WHERE kind = 'project' AND deleted IS NULL"
        args: tuple[str, ...] = ()
        if identity:
            query += " AND identity = ?"
            args = (identity,)
        return [r[0] for r in self.db.execute(query + " ORDER BY slug", args)]

    def identity(self, name: str) -> str:
        return self.project_row(name)["identity"]

    def repos(self, name: str) -> list[str]:
        """The project's repositories as paths git can open: a project
        may list them with ~, which a subprocess does not expand."""
        return [
            os.path.expanduser(r) for r in json.loads(self.project_row(name)["repos"])
        ]

    def project_here(
        self, path: str | None = None, identity: str | None = None
    ) -> str | None:
        """The project whose repos hold path (default: the working folder)."""
        found = self.projects_here(path, identity)
        return found[0] if found else None

    def projects_here(
        self, path: str | None = None, identity: str | None = None
    ) -> list[str]:
        """Every project whose repos hold path, the closest repo first:
        several projects can list one repository."""
        here = Path(path or os.getcwd()).resolve()
        found: list[tuple[int, str]] = []
        for name in self.projects(identity):
            depths = [
                len(repo.parts)
                for line in self.repos(name)
                if here == (repo := Path(os.path.expanduser(line)).resolve())
                or repo in here.parents
            ]
            if depths:
                found.append((max(depths), name))
        return [name for _, name in sorted(found, key=lambda f: -f[0])]

    def create(
        self,
        name: str,
        repos: list[str],
        identity: str = "private",
        owner: str = "",
        under: str | None = None,
    ) -> str:
        """A new project: a tab, or nested under another project, whose
        identity it takes, and whose owner too unless one is given."""
        if self.db.execute(
            "SELECT 1 FROM items WHERE kind = 'project' AND slug = ? AND deleted IS NULL",
            (name,),
        ).fetchone():
            raise TrackError(f"project {name} exists")
        parent = self.project_row(under) if under else None
        if parent is not None:
            identity, owner = parent["identity"], owner or parent["owner"]
        with self.atomic():
            at = now()
            cursor = self.db.execute(
                "INSERT INTO items (identity, kind, project, slug, title, header,"
                " repos, body, created, updated, owner, parent) VALUES (?, 'project',"
                " ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    identity,
                    name,
                    name,
                    name,
                    json.dumps(DEFAULT_HEADER),
                    json.dumps(repos),
                    f"# {name}\n\n{TABLE}",
                    at,
                    at,
                    owner,
                    parent["id"] if parent is not None else None,
                ),
            )
            payload: dict[str, Any] = {"repos": repos}
            if owner:
                payload["owner"] = owner
            if under:
                payload["under"] = under
            self.event(cursor.lastrowid, "create", payload, at=at)
        self.project_touched = name
        return f"{identity} identity, {self.path}"

    def owner(self, name: str) -> str:
        """The agent that rows the project; '' for the user."""
        return self.project_row(name)["owner"]

    def project_parent(self, name: str) -> str | None:
        """The project this one is nested under, or None for a tab."""
        parent = self.project_row(name)["parent"]
        if parent is None:
            return None
        row = self.item(parent)
        if row is None or row["deleted"] is not None or row["kind"] != "project":
            return None
        return row["slug"]

    def under(self, name: str) -> list[str]:
        """The projects nested under this one, at any depth."""
        found: list[str] = []
        ids = [self.project_row(name)["id"]]
        while ids:
            marks = ", ".join("?" * len(ids))
            rows = self.db.execute(
                "SELECT id, slug FROM items WHERE kind = 'project' AND deleted IS NULL"
                f" AND parent IN ({marks}) ORDER BY slug",
                ids,
            ).fetchall()
            rows = [r for r in rows if r["slug"] not in found and r["slug"] != name]
            found += [r["slug"] for r in rows]
            ids = [r["id"] for r in rows]
        return found

    def set_owner(self, name: str, agent: str) -> str:
        """Hands the project and everything under it to agent ('' for the
        user) at once, and records an owner event; returns the previous
        owner. Owners change hands; they are never shared."""
        with self.atomic():
            project = self.project_row(name)
            before = project["owner"]
            names = [name, *self.under(name)]
            marks = ", ".join("?" * len(names))
            self.db.execute(
                f"UPDATE items SET owner = ?, updated = ? WHERE kind = 'project'"
                f" AND deleted IS NULL AND slug IN ({marks})",
                (agent, now(), *names),
            )
            self.event(
                project["id"],
                "owner",
                {"from": before, "to": agent, "under": names[1:]},
            )
        self.project_touched = name
        return before

    def retired(self) -> set[str]:
        """The retired projects (none·retired), with every project under one."""
        return retired_among(self.items.projects())

    def retire(self, name: str) -> None:
        """Marks the project none·retired and records what it was, which
        revive puts back. Nothing else changes."""
        with self.atomic():
            project = self.project_row(name)
            before = {k: project[k] for k in ("state", "reason", "why")}
            self.db.execute(
                "UPDATE items SET state = 'none', reason = 'retired', why = '',"
                " updated = ? WHERE id = ?",
                (now(), project["id"]),
            )
            self.event(project["id"], "retire", before)
        self.project_touched = name

    def revive(self, name: str) -> None:
        """Puts back the state the project had when it was last retired."""
        with self.atomic():
            project = self.project_row(name)
            last = self.events.of(project["id"], ("retire",))
            before = json.loads(last[-1]["payload"]) if last else {}
            self.db.execute(
                "UPDATE items SET state = ?, reason = ?, why = ?, updated = ?"
                " WHERE id = ?",
                (
                    before.get("state", "todo"),
                    before.get("reason", ""),
                    before.get("why", ""),
                    now(),
                    project["id"],
                ),
            )
            self.event(project["id"], "revive", before)
        self.project_touched = name

    def rename(self, name: str, new: str) -> None:
        if new in self.projects():
            raise TrackError(f"project {new} exists")
        with self.atomic():
            project = self.project_row(name)
            body = project["body"]
            if body.startswith(f"# {name}\n") or body == f"# {name}":
                body = f"# {new}" + body[len(name) + 2 :]
            self.db.execute(
                "UPDATE items SET project = ?, updated = ? WHERE project = ?",
                (new, now(), name),
            )
            self.db.execute(
                "UPDATE items SET slug = ?, title = ?, body = ? WHERE id = ?",
                (new, new, body, project["id"]),
            )
            self.event(project["id"], "rename", {"from": name, "to": new})
        self.project_touched = new

    def remove(self, name: str) -> None:
        with self.atomic():
            project = self.project_row(name)
            at = now()
            self.db.execute(
                "UPDATE items SET deleted = ? WHERE project = ? AND deleted IS NULL",
                (at, name),
            )
            self.event(project["id"], "delete", {"project": name}, at=at)

    def history_hint(self, name: str) -> str:
        return f"track log {name}"

    # Plans

    def prose(self, name: str) -> str:
        return self.project_row(name)["body"]

    def plan_text(self, name: str) -> str:
        """The plan without its ticket table, which the ticket list shows."""
        return strip_table(self.prose(name))

    def plan_document(self, name: str) -> str:
        """plan.md as the user edits it: the prose with the table in place."""
        return render_plan(self.load(name), self.prose(name))

    def set_prose(self, name: str, prose: str) -> None:
        project = self.project_row(name)
        if project["body"] != prose:
            self.db.execute(
                "UPDATE items SET body = ?, updated = ? WHERE id = ?",
                (prose, now(), project["id"]),
            )
            self.event(project["id"], "edit", {"changes": ["plan prose"]})

    def load(self, name: str) -> Plan:
        project = self.project_row(name)
        header = json.loads(project["header"]) or list(DEFAULT_HEADER)
        tickets = self.ticket_rows(name)
        slugs = {t["id"]: t["slug"] for t in tickets}
        rows: list[Row] = []
        for t in tickets:
            extra = json.loads(t["extra"])
            row: dict[str, Any] = {}
            for column in header:
                if column == "id":
                    row["id"] = t["slug"]
                elif column == "parent":
                    row["parent"] = slugs.get(t["parent"], "")
                elif column in COLUMN_FIELDS:
                    row[column] = t[COLUMN_FIELDS[column]]
                else:
                    row[column] = extra.get(column, "")
            row.setdefault("parent", slugs.get(t["parent"], ""))
            row["status"] = Word.parse(t["state"])
            for column in ("origin", "reason", "why"):
                if t[column]:
                    row.setdefault(column, t[column])
            rows.append(row)  # type: ignore[arg-type]
        return Plan(name, header, rows, source=project["id"])

    def save(self, plan: Plan) -> None:
        """Writes the plan's rows, with an event for each ticket that changed."""
        plan.validate()
        states = plan.states()
        for row in plan.rows:
            row["status"] = states[row["id"]]
        with self.atomic():
            project = self.project_row(plan.name)
            if json.loads(project["header"]) != plan.header:
                self.db.execute(
                    "UPDATE items SET header = ? WHERE id = ?",
                    (json.dumps(plan.header), project["id"]),
                )
            existing = {t["slug"]: t for t in self.ticket_rows(plan.name)}
            ids: dict[str, int] = {s: t["id"] for s, t in existing.items()}
            at = self.tx_at or now()
            for pos, row in enumerate(plan.rows):
                fields = self.fields(row, plan.header, pos)
                old = existing.get(row["id"])
                if old is None:
                    cursor = self.db.execute(
                        "INSERT INTO items (identity, kind, project, slug, title,"
                        " state, size, pos, origin, reason, why, extra, created,"
                        " updated)"
                        " VALUES (?, 'ticket', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            project["identity"],
                            plan.name,
                            row["id"],
                            fields["title"],
                            fields["state"],
                            fields["size"],
                            pos,
                            fields["origin"],
                            fields["reason"],
                            fields["why"],
                            fields["extra"],
                            at,
                            at,
                        ),
                    )
                    ids[row["id"]] = cursor.lastrowid or 0
                    self.event(
                        ids[row["id"]],
                        "add",
                        {"status": fields["state"], "item": fields["title"]},
                        at=at,
                    )
                    continue
                changed = [k for k, v in fields.items() if old[k] != v]
                if not changed:
                    continue
                self.db.execute(
                    "UPDATE items SET "
                    + ", ".join(f"{k} = ?" for k in changed)
                    + ", updated = ? WHERE id = ?",
                    (*(fields[k] for k in changed), at, old["id"]),
                )
                if "state" in changed or "reason" in changed:
                    # A new reason under the same word (agent·work to
                    # agent·land) is a move too: the agent is told.
                    self.event(
                        old["id"],
                        "status",
                        {
                            "from": old["state"],
                            "to": fields["state"],
                            "from_reason": old["reason"],
                            "to_reason": fields["reason"],
                        },
                        at=at,
                    )
                # A new reason with a new word is part of the claim.
                moved = "state" in changed or "reason" in changed
                claim = ("state", "pos", "reason", "why") if moved else ()
                rest = [k for k in changed if k not in ("state", "pos", *claim)]
                if rest:
                    self.event(old["id"], "edit", {"changes": rest}, at=at)
            for row in plan.rows:
                parent = ids.get(row.get("parent", ""), project["id"])
                self.db.execute(
                    "UPDATE items SET parent = ? WHERE id = ? AND"
                    " (parent IS NULL OR parent != ?)",
                    (parent, ids[row["id"]], parent),
                )
            kept = {row["id"] for row in plan.rows}
            for slug, old in existing.items():
                if slug not in kept:
                    self.db.execute(
                        "UPDATE items SET deleted = ? WHERE id = ?", (at, old["id"])
                    )
                    self.event(old["id"], "delete", {"id": slug}, at=at)
        self.project_touched = plan.name

    @staticmethod
    def fields(row: Row, header: list[str], pos: int) -> dict[str, Any]:
        extra = {
            column: str(row.get(column, ""))  # type: ignore[misc]
            for column in header
            if column not in ("id", "parent") and column not in COLUMN_FIELDS
        }
        return {
            "title": row.get("item", ""),
            "state": str(row.get("status", Word.TODO)),
            "size": row.get("size", ""),
            "pos": pos,
            "origin": row.get("origin", ""),  # type: ignore[misc]
            "reason": row.get("reason", ""),
            "why": row.get("why", ""),
            "extra": json.dumps(extra, ensure_ascii=False, sort_keys=True),
        }

    # Notes

    def note_entries(self, item: int) -> list[str]:
        """Dated entries newest first: the last rewrite's, then later notes."""
        base: list[str] = []
        after = 0
        rewrite = self.db.execute(
            "SELECT id, payload FROM events WHERE item = ? AND kind = 'notes_rewrite'"
            " ORDER BY id DESC LIMIT 1",
            (item,),
        ).fetchone()
        if rewrite:
            base, after = json.loads(rewrite["payload"])["entries"], rewrite["id"]
        found = self.db.execute(
            "SELECT at, payload FROM events WHERE item = ? AND id > ? AND kind IN"
            " ('note', 'handoff') ORDER BY at DESC, id DESC",
            (item, after),
        ).fetchall()
        newer = []
        for event in found:
            payload = json.loads(event["payload"])
            newer.append(
                entry(stamp(event["at"]), payload.get("heading", ""), payload["text"])
            )
        return newer + base

    def read_notes(self, name: str, ticket: str) -> Notes:
        row = self.item(self.item_id(name, ticket))
        title = f"# {name}/{ticket}" if ticket else f"# {name}"
        return Notes(
            title, row["status_line"], row["notes_extra"], self.note_entries(row["id"])
        )

    def notes(self, name: str, ticket: str) -> str | None:
        """The notes newest first, or None when the ticket has none."""
        try:
            notes = self.read_notes(name, ticket)
        except TrackError:
            return None
        if not (notes.status or notes.preamble or notes.entries):
            return None
        return notes.render()

    def statuses(self, name: str) -> dict[str, str]:
        return {
            t["slug"]: " · ".join(t["status_line"].splitlines())
            for t in self.ticket_rows(name)
            if t["status_line"]
        }

    def noted(self, name: str) -> set[str]:
        return {
            t["slug"]
            for t in self.db.execute(
                "SELECT slug FROM items i WHERE kind = 'ticket' AND project = ?"
                " AND deleted IS NULL AND (status_line != '' OR notes_extra != ''"
                " OR EXISTS (SELECT 1 FROM events e WHERE e.item = i.id AND e.kind"
                " IN ('note', 'handoff', 'notes_rewrite')))",
                (name,),
            )
        }

    def last_note(self, name: str, ticket: str) -> str | None:
        """The ticket's status on one line, else the start of its newest note."""
        try:
            notes = self.read_notes(name, ticket)
        except TrackError:
            return None
        if notes.status:
            return " · ".join(notes.status.splitlines())
        for found in notes.entries:
            lines = [line for line in found.splitlines()[1:] if line.strip()]
            if lines:
                return lines[0].lstrip("- ").strip()
        return None

    def append_note(
        self,
        name: str,
        ticket: str,
        heading: str,
        text: str,
        kind: str = "note",
        payload: dict[str, Any] | None = None,
    ) -> None:
        """Adds a dated note above the older ones."""
        item = self.item_id(name, ticket)
        self.event(
            item, kind, {**(payload or {}), "heading": heading, "text": bullets(text)}
        )
        self.project_touched = name

    def set_status_line(self, name: str, ticket: str, text: str) -> None:
        """Replaces the short status above the notes; it is never appended to."""
        with self.atomic():
            item = self.item_id(name, ticket)
            self.db.execute(
                "UPDATE items SET status_line = ?, updated = ? WHERE id = ?",
                (text, now(), item),
            )
            self.event(item, "status_line", {"text": text})
        self.project_touched = name

    def write_notes(self, name: str, ticket: str, notes: Notes) -> None:
        """Takes a hand-edited notes file: status, free text and entries."""
        with self.atomic():
            item = self.item_id(name, ticket)
            current = self.read_notes(name, ticket)
            self.db.execute(
                "UPDATE items SET status_line = ?, notes_extra = ?, updated = ?"
                " WHERE id = ?",
                (notes.status, notes.preamble, now(), item),
            )
            if notes.entries != current.entries:
                self.event(item, "notes_rewrite", {"entries": notes.entries})

    def rename_notes(self, name: str, old: str, new: str) -> None:
        """Renames the ticket itself: its notes and events stay with it."""
        found = self.db.execute(
            "SELECT id FROM items WHERE kind = 'ticket' AND project = ? AND slug = ?"
            " AND deleted IS NULL",
            (name, old),
        ).fetchone()
        if found is None:
            return
        with self.atomic():
            self.db.execute("UPDATE items SET slug = ? WHERE id = ?", (new, found[0]))
            self.event(found[0], "rename", {"from": old, "to": new})

    def drop_notes(self, name: str, ticket: str) -> bool:
        """Whether the ticket had notes; deleting it keeps them, in its events."""
        return ticket in self.noted(name)

    # What an import sets as it finds it

    def set_notes_head(self, item: int, status: str, preamble: str) -> bool:
        row = self.item(item)
        if (row["status_line"], row["notes_extra"]) == (status, preamble):
            return False
        self.db.execute(
            "UPDATE items SET status_line = ?, notes_extra = ? WHERE id = ?",
            (status, preamble, item),
        )
        return True

    def set_repos(self, name: str, repos: list[str]) -> None:
        self.db.execute(
            "UPDATE items SET repos = ? WHERE kind = 'project' AND slug = ?"
            " AND deleted IS NULL",
            (json.dumps(repos), name),
        )

    def ghost(self, name: str, ticket: str) -> int:
        """An item for notes of a ticket the plan no longer has, kept deleted."""
        found = self.db.execute(
            "SELECT id FROM items WHERE kind = 'ticket' AND project = ? AND slug = ?"
            " ORDER BY deleted IS NOT NULL, id DESC",
            (name, ticket),
        ).fetchone()
        if found:
            return found[0]
        project = self.project_row(name)
        at = now()
        cursor = self.db.execute(
            "INSERT INTO items (identity, kind, project, slug, parent, state,"
            " created, updated, deleted) VALUES (?, 'ticket', ?, ?, ?, 'none', ?, ?, ?)",
            (project["identity"], name, ticket, project["id"], at, at, at),
        )
        return cursor.lastrowid or 0

    # Decisions

    def decision(
        self,
        thread: sqlite3.Row,
        item: sqlite3.Row | dict[str, Any] | None = None,
        messages: list[sqlite3.Row] | None = None,
    ) -> Decision:
        """A decision thread as a Decision; its item and messages read here
        unless given."""
        item = item or self.item(thread["item"])
        if messages is None:
            messages = self.db.execute(
                "SELECT author, text, at FROM messages WHERE thread = ?"
                " ORDER BY at, id",
                (thread["id"],),
            ).fetchall()
        return Decision(
            id=f"q{thread['num']}",
            question=thread["question"],
            options=tuple(json.loads(thread["options"])),
            pick=thread["pick"],
            ticket=item["slug"] if item["kind"] == "ticket" else "",
            context=thread["context"],
            status=thread["status"],
            answer=thread["answer"],
            answered_by=thread["answered_by"],
            created=thread["created"],
            answered=thread["answered"],
            project=item["project"],
            thread=tuple(Message(m["author"], m["text"], m["at"]) for m in messages),
        )

    def decisions(self, name: str, slugs: list[str] | None = None) -> list[Decision]:
        """A project's decisions in the order they were asked; with slugs,
        only the project's own and those on the tickets with those ids."""
        among, args = "", []
        if slugs is not None:
            marks = ",".join("?" * len(slugs))
            among = f" AND (i.kind != 'ticket' OR i.slug IN ({marks}))"
            args = list(slugs)
        found = self.db.execute(
            "SELECT t.*, i.slug, i.kind AS item_kind, i.project FROM threads t"
            " JOIN items i ON i.id = t.item"
            f" WHERE i.project = ? AND t.kind = 'decision'{among} ORDER BY t.num",
            (name, *args),
        ).fetchall()
        said: dict[int, list[sqlite3.Row]] = {}
        for m in self.db.execute(
            "SELECT m.thread, m.author, m.text, m.at FROM messages m"
            " JOIN threads t ON t.id = m.thread JOIN items i ON i.id = t.item"
            f" WHERE i.project = ? AND t.kind = 'decision'{among} ORDER BY m.at, m.id",
            (name, *args),
        ):
            said.setdefault(m["thread"], []).append(m)
        return [
            self.decision(
                t,
                {"slug": t["slug"], "kind": t["item_kind"], "project": t["project"]},
                said.get(t["id"], []),
            )
            for t in found
        ]

    def save_decisions(self, name: str, decisions: list[Decision]) -> None:
        """Writes each decision; new ones, new messages and settlements are events."""
        with self.atomic():
            for d in decisions:
                self.put_decision(name, d)
        self.project_touched = name

    def put_decision(self, name: str, d: Decision, key: str | None = None) -> None:
        item = self.item_id(name, d.ticket) if d.ticket else self.item_id(name, "")
        num = d.number
        old = self.db.execute("SELECT * FROM threads WHERE num = ?", (num,)).fetchone()
        values = (
            item,
            d.question,
            json.dumps(list(d.options), ensure_ascii=False),
            d.pick,
            d.context,
            d.status,
            d.answer,
            d.answered_by,
            d.created,
            d.answered,
        )
        if old is None:
            cursor = self.db.execute(
                "INSERT INTO threads (item, question, options, pick, context, status,"
                " answer, answered_by, created, answered, num, anchor) VALUES"
                " (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*values, num, json.dumps({"item": item})),
            )
            thread = cursor.lastrowid
            self.event(
                item,
                "ask",
                {"thread": d.id, "question": d.question},
                at=d.created or None,
                key=key and f"{key}:ask",
            )
        else:
            thread = old["id"]
            self.db.execute(
                "UPDATE threads SET item = ?, question = ?, options = ?, pick = ?,"
                " context = ?, status = ?, answer = ?, answered_by = ?, created = ?,"
                " answered = ? WHERE id = ?",
                (*values, thread),
            )
        if d.status != "open" and (old is None or old["status"] != d.status):
            self.event(
                item,
                "answer" if d.status == "answered" else "withdraw",
                {"thread": d.id, "answer": d.answer, "by": d.answered_by},
                at=d.answered or None,
                key=key and f"{key}:{d.status}",
            )
        for m in d.thread:
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO messages (thread, author, text, at)"
                " VALUES (?, ?, ?, ?)",
                (thread, m.author, m.text, m.created),
            )
            if cursor.rowcount:
                self.event(
                    item,
                    "reply",
                    {"thread": d.id, "author": m.author},
                    at=m.created,
                    actor=m.author,
                )

    def find_decision(self, id: str) -> Decision:
        wanted = decision_number(id)
        found = self.db.execute(
            "SELECT * FROM threads WHERE num = ?", (wanted,)
        ).fetchone()
        if found is None:
            raise TrackError(f"no decision q{wanted}")
        return self.decision(found)

    def next_decision_id(self) -> str:
        """Takes the next id, counted across all projects and never reused."""
        with self.atomic():
            highest = self.db.execute("SELECT MAX(num) FROM threads").fetchone()[0] or 0
            last = max(highest, int(self.sync.meta("decision_seq", "0") or 0))
            self.sync.set_meta("decision_seq", str(last + 1))
        return f"q{last + 1}"

    # History

    def commit(self, message: str) -> None:
        """Where FileStore committed: one event saying what the call did."""
        found = self.db.execute(
            "SELECT id FROM items WHERE kind = 'project' AND slug = ?"
            " ORDER BY deleted IS NOT NULL, id DESC",
            (self.project_touched,),
        ).fetchone()
        self.event(found[0] if found else None, "change", {"message": message})

    def log(self, name: str, limit: int = 50) -> list[str]:
        """The project's change events, newest first, as git log --oneline would."""
        found = self.db.execute(
            "SELECT e.at, e.actor, e.payload FROM events e JOIN items i ON"
            " i.id = e.item WHERE i.project = ? AND e.kind = 'change'"
            " ORDER BY e.id DESC LIMIT ?",
            (name, limit),
        ).fetchall()
        return [
            f"{stamp(e['at'])} {e['actor']:6} {json.loads(e['payload'])['message']}"
            for e in found
        ]


Store = SqliteStore


# The specific stores: one per table group, all over the one connection.
# Every write runs in atomic(), so what a write must also do has one place.

DatabaseError = sqlite3.Error


def retired_among(rows: list[sqlite3.Row]) -> set[str]:
    """Of the projects' rows, the retired ones and every one under them."""
    by_id = {r["id"]: r for r in rows}
    found = set()
    for row in rows:
        up, seen = row, set()
        while up is not None and up["id"] not in seen:
            if (up["state"], up["reason"]) == ("none", "retired"):
                found.add(row["slug"])
                break
            seen.add(up["id"])
            up = by_id.get(up["parent"])
    return found


# A bury this many days old sinks: no view shows the item, buried items
# shown or not, until it is dug up (unburied) or changes remotely; one
# this old is deleted for good (purge).
DEEP_DAYS = 7
PURGE_DAYS = 45


def days_ago(days: int, at: datetime.datetime | None = None) -> str:
    """The event time `days` before `at` (now), as events store it."""
    then = (at or datetime.datetime.now()) - datetime.timedelta(days=days)
    return then.isoformat(timespec="microseconds")


def buried_sql(deep_before: str) -> str:
    """Whether a bury hides the item a row names: 0 when its newest bury,
    unbury or resurface is not a bury, 2 when that bury is older than
    deep_before (sunk), else 1."""
    datetime.datetime.fromisoformat(deep_before)  # it goes into SQL as is
    return (
        "coalesce((SELECT CASE WHEN kind != 'bury' THEN 0"
        f" WHEN at < '{deep_before}' THEN 2 ELSE 1 END FROM events"
        " WHERE item = items.id AND kind IN ('bury', 'unbury', 'resurface')"
        " ORDER BY id DESC LIMIT 1), 0)"
    )


# What a look reads of an item: no bodies, the payload cut to SHOWN_REMOTE.
SHOWN = (
    "id, identity, kind, source, ext_key, project, slug, parent, title, state,"
    f" deleted, {', '.join(STATE_COLUMNS)}, {', '.join(PLACE_COLUMNS)}, buried,"
    " json_object("
    + ", ".join(f"'{k}', remote -> '$.{k}'" for k in SHOWN_REMOTE)
    + ") AS remote"
)
SHOWN_REMOTE_ITEMS = (
    "kind IN ('ticket', 'mr') AND source != 'local' AND deleted IS NULL"
    " AND buried IS NOT 2"
)
# Hidden from NOW: buried, or approved by the user as a reviewer.
HIDDEN = "(buried OR (st_own AND st_word = 'other' AND st_reason = 'reviewed'))"


class Table:
    def __init__(self, store: SqliteStore) -> None:
        self.store = store
        self.db = store.db


class ItemStore(Table):
    def states(self, ids: list[int] | None = None) -> dict[int, tuple]:
        """Each item's stored state (STATE_COLUMNS), all or those ids'."""
        query = (
            f"SELECT id, {', '.join(STATE_COLUMNS)} FROM items"
            " WHERE st_word IS NOT NULL"
        )
        if ids is None:
            return {r[0]: tuple(r[1:]) for r in self.db.execute(query)}
        found: dict[int, tuple] = {}
        for at in range(0, len(ids), 500):
            chunk = ids[at : at + 500]
            marks = ",".join("?" * len(chunk))
            for r in self.db.execute(query + f" AND id IN ({marks})", chunk):
                found[r[0]] = tuple(r[1:])
        return found

    def set_states(self, found: dict[int, tuple]) -> None:
        """Stores worked-out states that differ from the stored ones."""
        self.set_derived(STATE_COLUMNS, found, self.states(list(found)))

    def placements(self) -> list[sqlite3.Row]:
        """Every live item with where it sits (PLACE_COLUMNS)."""
        return self.db.execute(
            f"SELECT id, {', '.join(PLACE_COLUMNS)} FROM items"
            " WHERE deleted IS NULL ORDER BY id"
        ).fetchall()

    def places(self, routed: list[str] | None = None) -> list[sqlite3.Row]:
        """What a walk up the stored tree reads of every live item; with
        routed, only of the remote items routed into those projects and
        the items above them."""
        columns = (
            "id, kind, source, project, slug, parent, up_item, up_heading, tab,"
            " routed FROM items WHERE deleted IS NULL"
        )
        if routed is None:
            return self.db.execute(f"SELECT {columns} ORDER BY id").fetchall()
        marks = ",".join("?" * len(routed))
        return self.db.execute(
            "WITH RECURSIVE chain(id) AS (SELECT id FROM items"
            f" WHERE routed IN ({marks}) UNION SELECT i.up_item FROM items i"
            " JOIN chain ON i.id = chain.id WHERE i.up_item IS NOT NULL)"
            f" SELECT {columns} AND id IN chain ORDER BY id",
            routed,
        ).fetchall()

    def set_placements(self, found: dict[int, tuple]) -> None:
        """Stores worked-out placements that differ from the stored ones."""
        rows = self.chunked(
            f"SELECT id, {', '.join(PLACE_COLUMNS)} FROM items"
            " WHERE tab IS NOT NULL AND id IN ({})",
            sorted(found),
        )
        old = {r["id"]: tuple(r[c] for c in PLACE_COLUMNS) for r in rows}
        self.set_derived(PLACE_COLUMNS, found, old)

    def set_derived(
        self, columns: tuple[str, ...], found: dict[int, tuple], old: dict[int, tuple]
    ) -> None:
        changed = [(*v, id) for id, v in found.items() if old.get(id) != v]
        if not changed:
            return
        sets = ", ".join(f"{c} = ?" for c in columns)
        with self.store.atomic():
            # Flagged, so the change triggers let derived writes pass.
            self.db.execute("INSERT INTO deriving VALUES (1)")
            try:
                self.db.executemany(f"UPDATE items SET {sets} WHERE id = ?", changed)
            finally:
                self.db.execute("DELETE FROM deriving")

    def set_buried(self, ids: set[int] | None = None) -> None:
        """Stores whether a bury hides each of those items, every item when
        None: 1, or 2 for a bury that has sunk (DEEP_DAYS)."""
        query = f"SELECT id, buried, {buried_sql(days_ago(DEEP_DAYS))} FROM items"
        if ids is None:
            rows = self.db.execute(query).fetchall()
        else:
            rows = self.chunked(query + " WHERE id IN ({})", sorted(ids))
        self.set_derived(
            ("buried",), {r[0]: (r[2],) for r in rows}, {r[0]: (r[1],) for r in rows}
        )

    def buried(self) -> set[int] | None:
        """The items a bury hides, as stored; None when some are not."""
        found: set[int] = set()
        for id, buried in self.db.execute(
            "SELECT id, buried FROM items WHERE buried IS NOT 0"
        ):
            if buried is None:
                return None
            found.add(id)
        return found

    def sunk(self) -> set[int]:
        """The items whose bury has sunk, as stored."""
        return {r[0] for r in self.db.execute("SELECT id FROM items WHERE buried = 2")}

    def sinking(self) -> set[int]:
        """The items stored as buried whose bury has since grown old enough
        to sink: what a sink() pass stores again."""
        return {
            r[0]
            for r in self.db.execute(
                "SELECT i.id FROM items i JOIN events e ON e.id = (SELECT max(id)"
                " FROM events WHERE item = i.id"
                " AND kind IN ('bury', 'unbury', 'resurface'))"
                " WHERE i.buried = 1 AND e.kind = 'bury' AND e.at < ?",
                (days_ago(DEEP_DAYS),),
            )
        }

    def overdue(self, before: str) -> list[sqlite3.Row]:
        """The live items whose newest bury, unbury or resurface is a bury
        from before `before`, each with that bury's payload and time."""
        return self.db.execute(
            "SELECT i.id, i.kind, i.source, i.ext_key, i.project, i.slug,"
            " i.title, e.payload, e.at AS buried_at FROM items i JOIN events e ON e.id = (SELECT max(id)"
            " FROM events WHERE item = i.id"
            " AND kind IN ('bury', 'unbury', 'resurface'))"
            " WHERE i.deleted IS NULL AND e.kind = 'bury' AND e.at < ?"
            " ORDER BY i.id",
            (before,),
        ).fetchall()

    def erase(self, ids: list[int]) -> None:
        """Deletes items for good, with their events, links, threads and
        messages; what pointed at them (a session's branch, a child) lets
        go."""
        if not ids:
            return
        marks = ",".join("?" * len(ids))
        names = [str(i) for i in ids]
        with self.store.atomic():
            self.db.execute(
                "DELETE FROM messages WHERE thread IN"
                f" (SELECT id FROM threads WHERE item IN ({marks}))",
                ids,
            )
            self.db.execute(f"DELETE FROM threads WHERE item IN ({marks})", ids)
            self.db.execute(
                f"DELETE FROM links WHERE item IN ({marks}) OR other IN ({marks})",
                ids + names,
            )
            self.db.execute(
                f"UPDATE sessions SET item = NULL WHERE item IN ({marks})", ids
            )
            self.db.execute(
                f"UPDATE items SET parent = NULL WHERE parent IN ({marks})"
                f" AND id NOT IN ({marks})",
                ids + ids,
            )
            self.db.execute(
                "DELETE FROM claims WHERE (project, slug) IN (SELECT project, slug"
                f" FROM items WHERE kind = 'ticket' AND id IN ({marks}))",
                ids,
            )
            self.db.execute(f"DELETE FROM events WHERE item IN ({marks})", ids)
            self.db.execute(f"DELETE FROM items WHERE id IN ({marks})", ids)

    def forget(self, source: str, key: str, fingerprint: str, at: str) -> None:
        """Remembers a remote item a purge deleted, as it looked when buried."""
        with self.store.atomic():
            self.db.execute(
                "INSERT OR REPLACE INTO forgotten VALUES (?, ?, ?, ?)",
                (source, key, fingerprint, at),
            )

    def forgotten(self, source: str, key: str) -> str | None:
        """The fingerprint a purged remote item was deleted with, if it was."""
        found = self.db.execute(
            "SELECT fingerprint FROM forgotten WHERE source = ? AND ext_key = ?",
            (source, key),
        ).fetchone()
        return None if found is None else found[0]

    def unforget(self, source: str, key: str) -> None:
        with self.store.atomic():
            self.db.execute(
                "DELETE FROM forgotten WHERE source = ? AND ext_key = ?", (source, key)
            )

    def linked(self, item: int) -> list[int] | None:
        """The items linked to one, as stored; None when not."""
        found = self.db.execute(
            "SELECT linked FROM items WHERE id = ? AND deleted IS NULL", (item,)
        ).fetchone()
        return None if found is None or found[0] is None else json.loads(found[0])

    def whole(self) -> bool:
        """Every live item has its state, place and burial stored."""
        return (
            self.db.execute(
                "SELECT 1 FROM items WHERE deleted IS NULL AND (st_word IS NULL"
                " OR tab IS NULL OR buried IS NULL) LIMIT 1"
            ).fetchone()
            is None
        )

    def projects(self) -> list[sqlite3.Row]:
        """Every live project's row, without its plan prose, by name."""
        return self.db.execute(
            "SELECT id, project, slug, parent, identity, owner, state, reason, repos"
            " FROM items WHERE kind = 'project' AND deleted IS NULL ORDER BY slug"
        ).fetchall()

    def tab_counts(self, buried: bool, projects: list[str]) -> dict[str, tuple]:
        """By stored tab, how many items wait on the user and how many of
        them are reviews: remote items (buried ones only when asked) and
        the leaf tickets of the named projects."""
        marks = ",".join("?" * len(projects))
        rows = self.db.execute(
            "SELECT tab, count(*), sum(st_reason = 'review') FROM items"
            " WHERE deleted IS NULL AND st_own AND st_word = 'user' AND ("
            "(kind IN ('ticket', 'mr') AND source != 'local' AND (? OR NOT buried))"
            f" OR (kind = 'ticket' AND source = 'local' AND project IN ({marks})"
            " AND NOT EXISTS (SELECT 1 FROM items c WHERE c.parent = items.id"
            " AND c.kind = 'ticket' AND c.project = items.project"
            " AND c.deleted IS NULL))) GROUP BY tab",
            (int(buried), *projects),
        ).fetchall()
        return {r[0]: (r[1], r[2]) for r in rows}

    def remote_tabs(self) -> dict[tuple[str, str], str]:
        """Each remote item's stored tab, by connector and key."""
        return {
            (r[0], r[1]): r[2]
            for r in self.db.execute(
                f"SELECT source, ext_key, tab FROM items WHERE {SHOWN_REMOTE_ITEMS}"
            )
        }

    def remote_identities(self) -> set[str]:
        return {
            r[0]
            for r in self.db.execute(
                f"SELECT DISTINCT identity FROM items WHERE {SHOWN_REMOTE_ITEMS}"
            )
        }

    def shown(
        self,
        identity: str | None = None,
        hidden: bool = True,
        routed: list[str] | None = None,
        tabs: list[str] | None = None,
        ids: list[int] | None = None,
        up: list[int] | None = None,
        headings: list[str] | None = None,
        mrs: bool = False,
    ) -> list[sqlite3.Row]:
        """Remote items as a look reads them (SHOWN), tickets first, each by
        id: the identity's; without those a bury or an approval hides
        unless hidden; and only those routed into, in the tabs, with the
        ids, under the items, of the headings (tickets: their Linear
        project, '' for none) or the change requests named."""
        where, args = [SHOWN_REMOTE_ITEMS], []
        if identity:
            where.append("identity = ?")
            args.append(identity)
        if not hidden:
            where.append(f"NOT {HIDDEN}")
        anyof = []
        for column, values in (
            ("routed", routed),
            ("tab", tabs),
            ("id", ids),
            ("up_item", up),
        ):
            if values is not None:
                anyof.append(f"{column} IN ({','.join('?' * len(values))})")
                args += values
        if headings is not None:
            anyof.append(
                "(kind = 'ticket' AND coalesce(remote ->> '$.project', '')"
                f" IN ({','.join('?' * len(headings))}))"
            )
            args += headings
        if mrs:
            anyof.append("kind = 'mr'")
        if anyof:
            where.append("(" + " OR ".join(anyof) + ")")
        return self.db.execute(
            f"SELECT {SHOWN} FROM items WHERE {' AND '.join(where)}"
            " ORDER BY kind != 'ticket', id",
            args,
        ).fetchall()

    def plan_leaves(self, project: str | None = None) -> list[sqlite3.Row]:
        """Every live local ticket and project, or the named project's, with
        its stored state, and whether a ticket is a leaf (no live ticket of
        its project under it); tickets in plan order."""
        where = "" if project is None else " AND project = ?"
        return self.db.execute(
            "SELECT id, kind, project, slug, title, state, header,"
            f" {', '.join(STATE_COLUMNS)}, tab, NOT EXISTS (SELECT 1 FROM items c"
            " WHERE c.parent = items.id AND c.kind = 'ticket'"
            " AND c.project = items.project AND c.deleted IS NULL) AS leaf"
            " FROM items WHERE source = 'local' AND deleted IS NULL"
            f" AND kind IN ('ticket', 'project'){where} ORDER BY project, pos, id",
            () if project is None else (project,),
        ).fetchall()

    def chunked(self, query: str, ids: list) -> list[sqlite3.Row]:
        """query, its {} an id list, for any number of ids."""
        found: list[sqlite3.Row] = []
        for at in range(0, len(ids), 500):
            chunk = ids[at : at + 500]
            found += self.db.execute(
                query.format(",".join("?" * len(chunk))), chunk
            ).fetchall()
        return found

    def by_ids(self, ids: set[int]) -> list[sqlite3.Row]:
        found: list[sqlite3.Row] = []
        listed = sorted(ids)
        for at in range(0, len(listed), 500):
            chunk = listed[at : at + 500]
            marks = ",".join("?" * len(chunk))
            found += self.db.execute(
                f"SELECT * FROM items WHERE id IN ({marks}) ORDER BY id", chunk
            ).fetchall()
        return found

    # What a write's follow (derive.py) looks up

    LIVE_REF = (
        "SELECT min(id) FROM items WHERE kind IN ('ticket', 'mr')"
        " AND deleted IS NULL AND "
    )

    def ref_id(self, ref: str) -> int | None:
        """The live item a link's ref (remote.refs) names; the lowest id
        when several give the same ref, as remote.find_graph has it."""
        how, _, value = ref.partition(":")
        remote = self.LIVE_REF + "source != 'local' AND "
        local = self.LIVE_REF + "source = 'local' AND "
        found: list[int | None] = []
        if how == "key":
            found.append(
                self.db.execute(remote + "ext_key = ?", (value,)).fetchone()[0]
            )
        elif how == "url":
            found.append(
                self.db.execute(
                    remote + f"{URL_REF} = ? AND {URL} != ''", (value,)
                ).fetchone()[0]
            )
        elif how == "local":
            # Either side of any slash may hold one: try each split.
            for at in [i for i, c in enumerate(value) if c == "/"]:
                found.append(
                    self.db.execute(
                        local + "project = ? AND slug = ?",
                        (value[:at], value[at + 1 :]),
                    ).fetchone()[0]
                )
        elif how == "item" and value.isdigit():
            found.append(self.db.execute(local + "id = ?", (int(value),)).fetchone()[0])
        return min((f for f in found if f is not None), default=None)

    def key_id(self, source: str, key: str) -> int | None:
        """The live ticket or change request with the key; the newest of
        several, as tree.Parents keys them."""
        return self.db.execute(
            "SELECT max(id) FROM items WHERE source = ? AND ext_key = ?"
            " AND deleted IS NULL AND kind IN ('ticket', 'mr')",
            (source, key),
        ).fetchone()[0]

    def below(self, ids: set[int]) -> set[int]:
        """The live items under those, at any depth, as stored (up_item)."""
        marks = ",".join("?" * len(ids))
        return {
            r[0]
            for r in self.db.execute(
                "WITH RECURSIVE down(id) AS (SELECT id FROM items"
                f" WHERE up_item IN ({marks}) UNION SELECT i.id FROM items i"
                " JOIN down ON i.up_item = down.id)"
                " SELECT id FROM items WHERE id IN down AND deleted IS NULL",
                sorted(ids),
            )
        }

    def by_parent(self, ids: set[int]) -> set[int]:
        """The live items whose parent column names one of those."""
        rows = self.chunked(
            "SELECT id FROM items WHERE parent IN ({}) AND deleted IS NULL",
            sorted(ids),
        )
        return {r[0] for r in rows}

    def remote_children(self, source: str, keys: list[str]) -> set[int]:
        """The live synced tickets whose remote parent is one of the keys."""
        marks = ",".join("?" * len(keys))
        return {
            r[0]
            for r in self.db.execute(
                "SELECT id FROM items WHERE kind = 'ticket' AND source != 'local'"
                f" AND source = ? AND {REMOTE_PARENT} IN ({marks})"
                " AND deleted IS NULL",
                (source, *keys),
            )
        }

    def plan_rows(self, project: str) -> list[sqlite3.Row]:
        """A plan's tickets as its states roll up: each one's parent, its
        own columns and stored state, in plan order (ticket_rows)."""
        return self.db.execute(
            "SELECT id, parent, slug, state, reason, why,"
            f" {', '.join(STATE_COLUMNS)} FROM items WHERE kind = 'ticket'"
            " AND project = ? AND deleted IS NULL ORDER BY pos, id",
            (project,),
        ).fetchall()

    def every(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM items").fetchall()

    def live(self) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM items WHERE deleted IS NULL ORDER BY id"
        ).fetchall()

    def remote(self, identity: str | None = None) -> list[sqlite3.Row]:
        """Every synced ticket and change request, the identity's if given."""
        query = (
            "SELECT * FROM items WHERE kind IN ('ticket', 'mr') AND source != 'local'"
            " AND deleted IS NULL"
        )
        args: tuple[str, ...] = ()
        if identity:
            query += " AND identity = ?"
            args = (identity,)
        return self.db.execute(query + " ORDER BY id", args).fetchall()

    def by_key(self, source: str, key: str) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT * FROM items WHERE source = ? AND ext_key = ? AND deleted IS NULL"
            " AND kind IN ('ticket', 'mr')",
            (source, key),
        ).fetchone()

    REMOTE_BASE = (
        "SELECT * FROM items WHERE kind IN ('ticket', 'mr') AND source != 'local'"
        " AND deleted IS NULL AND "
    )
    REMOTE_MATCH = {
        "key": "ext_key = ?",
        "ref": "json_extract(remote, '$.ref') = ?",
        "legacy": "json_extract(remote, '$.legacy') = ?",
        "url": "rtrim(json_extract(remote, '$.url'), '/') = ?",
    }

    def remote_by_key(self, source: str, key: str) -> sqlite3.Row | None:
        return self.db.execute(
            self.REMOTE_BASE + "source = ? AND ext_key = ?", (source, key)
        ).fetchone()

    def remote_matching(self, field: str, value: str) -> list[sqlite3.Row]:
        """Synced items whose key, ref, legacy key or URL is the value; field
        key_ending matches a key that ends in it."""
        if field == "key_ending":
            return self.db.execute(
                self.REMOTE_BASE + "ext_key LIKE ?", (f"%{value}",)
            ).fetchall()
        return self.db.execute(
            self.REMOTE_BASE + self.REMOTE_MATCH[field], (value,)
        ).fetchall()

    def ongoing_local(self) -> list[sqlite3.Row]:
        """Local leaf tickets in a live state. A group's stored state is
        derived from its leaves (v11), so groups are left out."""
        return self.db.execute(
            "SELECT * FROM items WHERE source = 'local' AND kind = 'ticket'"
            " AND state IN ('user', 'agent', 'other') AND deleted IS NULL"
            " AND NOT EXISTS (SELECT 1 FROM items AS child"
            " WHERE child.parent = items.id AND child.deleted IS NULL)"
        ).fetchall()

    def add_remote(
        self,
        identity: str,
        kind: str,
        source: str,
        key: str,
        project: str,
        title: str,
        state: str,
        remote: str,
        synced: str | None,
        at: str | None,
    ) -> int:
        """A synced item, seen at synced, made and updated at."""
        with self.store.atomic():
            cursor = self.db.execute(
                "INSERT INTO items (identity, kind, source, ext_key, project, slug,"
                " title, state, remote, synced_at, created, updated) VALUES"
                " (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (identity, kind, source, key, project, key, title, state, remote)
                + (synced, at, at),
            )
        return cursor.lastrowid or 0

    def set_remote(
        self,
        item: int,
        title: str,
        state: str,
        remote: str,
        at: str,
        identity: str,
        changed: bool,
    ) -> None:
        with self.store.atomic():
            self.db.execute(
                "UPDATE items SET title = ?, state = ?, remote = ?, synced_at = ?,"
                " identity = ?"
                + (", updated = ?" if changed else "")
                + " WHERE id = ?",
                (title, state, remote, at, identity, *((at,) if changed else ()), item),
            )

    def held_by(self, source: str) -> list[sqlite3.Row]:
        """The connector's tickets and change requests: id and key."""
        return self.db.execute(
            "SELECT id, ext_key FROM items WHERE source = ? AND deleted IS NULL"
            " AND kind IN ('ticket', 'mr')",
            (source,),
        ).fetchall()

    def twin(self, source: str, key: str) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT id FROM items WHERE source = ? AND ext_key = ? AND deleted IS NULL",
            (source, key),
        ).fetchone()

    def mark_deleted(self, item: int, at: str) -> None:
        with self.store.atomic():
            self.db.execute("UPDATE items SET deleted = ? WHERE id = ?", (at, item))

    def hand_over(self, item: int, source: str, identity: str) -> None:
        with self.store.atomic():
            self.db.execute(
                "UPDATE items SET source = ?, identity = ? WHERE id = ?",
                (source, identity, item),
            )

    def stale(self, source: str, cutoff: str, limit: int) -> list[sqlite3.Row]:
        """Open remote items not synced since the cutoff, oldest first."""
        return self.db.execute(
            "SELECT ext_key FROM items WHERE source = ? AND deleted IS NULL AND kind IN"
            " ('ticket', 'mr') AND state NOT IN ('merged', 'closed') AND"
            " COALESCE(json_extract(remote, '$.status_type'), '') NOT IN"
            " ('completed', 'canceled', 'duplicate') AND (synced_at IS NULL OR"
            " synced_at < ?) ORDER BY synced_at LIMIT ?",
            (source, cutoff, limit),
        ).fetchall()

    def remote_rows(self) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM items WHERE deleted IS NULL AND kind IN ('ticket', 'mr')"
        ).fetchall()

    def owned_projects(self, agent: str, names: list[str]) -> list[str]:
        """The projects among names the agent owns, by name."""
        marks = ", ".join("?" * len(names))
        return [
            r[0]
            for r in self.db.execute(
                "SELECT slug FROM items WHERE kind = 'project' AND deleted IS NULL"
                f" AND owner = ? AND slug IN ({marks}) ORDER BY slug",
                (agent, *names),
            )
        ]

    def mr_by_key(self, key: str) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT * FROM items WHERE ext_key = ? AND kind = 'mr' AND deleted IS NULL",
            (key,),
        ).fetchone()

    def has_ticket(self, project: str, slug: str) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM items WHERE project = ? AND slug = ?"
                " AND kind = 'ticket' AND deleted IS NULL",
                (project, slug),
            ).fetchone()
            is not None
        )

    def has_children(self, parent: int) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM items WHERE parent = ? AND deleted IS NULL", (parent,)
            ).fetchone()
            is not None
        )

    def child_tickets(self, parent: int) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM items WHERE parent = ? AND kind = 'ticket'"
            " AND deleted IS NULL",
            (parent,),
        ).fetchall()

    def move(self, item: int, parent: int) -> None:
        """Puts the item last under the parent."""
        with self.store.atomic():
            last = self.db.execute(
                "SELECT MAX(pos) FROM items WHERE parent = ? AND deleted IS NULL",
                (parent,),
            ).fetchone()[0]
            self.db.execute(
                "UPDATE items SET parent = ?, pos = ? WHERE id = ?",
                (parent, (last if last is not None else -1) + 1, item),
            )

    def set_project(self, item: int, project: str) -> None:
        with self.store.atomic():
            self.db.execute(
                "UPDATE items SET project = ? WHERE id = ?", (project, item)
            )


class EventStore(Table):
    def last_id(self) -> int:
        found = self.db.execute("SELECT MAX(id) FROM events").fetchone()[0]
        return found or 0

    def add(
        self,
        item: int | None,
        kind: str,
        payload: dict[str, Any] | None = None,
        at: str | None = None,
        key: str | None = None,
        actor: str | None = None,
    ) -> bool:
        """Appends an event; with a key seen before, adds nothing and says so."""
        with self.store.atomic():
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO events"
                " (item, kind, at, actor, session, payload, key)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    item,
                    kind,
                    at or self.store.tx_at or now(),
                    actor or self.store.actor,
                    self.store.session,
                    json.dumps(payload or {}, ensure_ascii=False),
                    key,
                ),
            )
        return cursor.rowcount > 0

    def of(self, item: int, kinds: tuple[str, ...] = ()) -> list[sqlite3.Row]:
        query = "SELECT * FROM events WHERE item = ?"
        args: list[Any] = [item]
        if kinds:
            query += f" AND kind IN ({','.join('?' * len(kinds))})"
            args.extend(kinds)
        return self.db.execute(query + " ORDER BY id", args).fetchall()

    def latest(self, item: int, limit: int) -> list[sqlite3.Row]:
        """The item's newest events, newest first."""
        return self.db.execute(
            "SELECT * FROM events WHERE item = ? ORDER BY id DESC LIMIT ?",
            (item, limit),
        ).fetchall()

    def tasks(self, identity: str | None) -> list[sqlite3.Row]:
        """Task flags and resolutions with their item's key, oldest first."""
        query = (
            "SELECT e.at, e.kind, e.payload, i.ext_key FROM events e JOIN items i ON"
            " i.id = e.item WHERE e.kind IN ('task_flagged', 'task_resolved')"
        )
        args: tuple[str, ...] = ()
        if identity:
            query += " AND i.identity = ?"
            args = (identity,)
        return self.db.execute(query + " ORDER BY e.at, e.id", args).fetchall()

    def user_reviews(self, project: str | None) -> list[sqlite3.Row]:
        """The user's review comments, replies and verdicts, with their item."""
        query = (
            "SELECT e.id, e.at, e.payload, i.project, i.slug, i.kind AS item_kind"
            " FROM events e LEFT JOIN items i ON i.id = e.item WHERE e.actor = 'user'"
            " AND e.kind IN ('review_comment', 'review_reply', 'review_verdict')"
            " AND e.key IS NULL"  # imported history is not news
        )
        args: tuple[str, ...] = ()
        if project:
            query += " AND i.project = ?"
            args = (project,)
        return self.db.execute(query + " ORDER BY e.id", args).fetchall()

    def review_sessions(self) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT id, kind, payload FROM events WHERE kind IN"
            " ('review_opened', 'review_closed') ORDER BY id"
        ).fetchall()

    def review_closes(self, project: str | None) -> list[sqlite3.Row]:
        query = (
            "SELECT e.id, e.at, e.payload, i.project, i.slug, i.kind AS item_kind"
            " FROM events e LEFT JOIN items i ON i.id = e.item"
            " WHERE e.kind = 'review_closed' AND e.key IS NULL"
        )
        args: tuple[str, ...] = ()
        if project:
            query += " AND i.project = ?"
            args = (project,)
        return self.db.execute(query + " ORDER BY e.id", args).fetchall()

    def user_moves(self, since: str, project: str | None) -> list[sqlite3.Row]:
        """The user's own status changes since a time."""
        query = (
            "SELECT e.id, e.at, e.payload, i.project, i.slug, i.kind AS item_kind"
            " FROM events e JOIN items i ON i.id = e.item WHERE e.kind = 'status'"
            " AND e.actor = 'user' AND e.key IS NULL AND e.at >= ?"
        )
        args: tuple[str, ...] = (since,)
        if project:
            query += " AND i.project = ?"
            args += (project,)
        return self.db.execute(query + " ORDER BY e.id", args).fetchall()

    def owner_changes(self, since: str, project: str | None) -> list[sqlite3.Row]:
        query = (
            "SELECT e.id, e.at, e.actor, e.payload, i.slug FROM events e"
            " JOIN items i ON i.id = e.item WHERE e.kind = 'owner' AND e.at >= ?"
        )
        args: tuple[str, ...] = (since,)
        if project:
            query += " AND i.slug = ?"
            args += (project,)
        return self.db.execute(query + " ORDER BY e.id", args).fetchall()

    def observations(self, since: str) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT e.id, e.at, e.payload, e.item FROM events e WHERE"
            " e.kind = 'observe' AND e.key IS NULL AND e.at >= ? ORDER BY e.id",
            (since,),
        ).fetchall()

    def last_landings(self, items: list[int] | None = None) -> list[sqlite3.Row]:
        """When each item's review (of those items if given) last closed with
        every commit approved."""
        among, args = among_items("item", items)
        return self.db.execute(
            "SELECT item, MAX(at) FROM events WHERE kind = 'review_closed'"
            f" AND json_extract(payload, '$.outcome') = 'land'{among} GROUP BY item",
            args,
        ).fetchall()

    def last_closes(self, items: list[int] | None = None) -> list[sqlite3.Row]:
        """Each item's last review close (of those items if given): item,
        time and verdicts."""
        among, args = among_items("item", items)
        return self.db.execute(
            "SELECT e.item, e.at, json_extract(e.payload, '$.verdicts') FROM events e"
            " WHERE e.id IN (SELECT MAX(id) FROM events WHERE kind = 'review_closed'"
            f"{among} GROUP BY item)",
            args,
        ).fetchall()

    def last_burial(self, item: int) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT id, kind, payload FROM events WHERE item = ? AND kind IN"
            " ('bury', 'unbury', 'resurface') ORDER BY id DESC LIMIT 1",
            (item,),
        ).fetchone()

    def last_burials(self) -> list[sqlite3.Row]:
        """Each buried-or-not item's newest bury, unbury or resurface."""
        return self.db.execute(
            "SELECT e.item, e.kind, e.at FROM events e JOIN (SELECT item, max(id) AS id"
            " FROM events WHERE kind IN ('bury', 'unbury', 'resurface')"
            " GROUP BY item) last ON e.id = last.id"
        ).fetchall()

    def history(
        self, kinds: tuple[str, ...], items: list[int] | None = None
    ) -> list[sqlite3.Row]:
        """Events of the kinds, oldest first, of the items if given."""
        query = (
            f"SELECT id, item, kind, at, actor, payload FROM events WHERE kind IN"
            f" ({','.join('?' * len(kinds))})"
        )
        args: list[Any] = list(kinds)
        if items is not None:
            query += f" AND item IN ({','.join('?' * len(items))})"
            args += items
        return self.db.execute(query + " ORDER BY at, id", args).fetchall()

    def has_key(self, key: str) -> bool:
        return (
            self.db.execute("SELECT 1 FROM events WHERE key = ?", (key,)).fetchone()
            is not None
        )

    def verdicts_and_prunes(self, repo: str) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT kind, payload FROM events WHERE kind IN ('review_verdict',"
            " 'review_prune') AND json_extract(payload, '$.repo') = ? ORDER BY id",
            (repo,),
        ).fetchall()

    def review_extent(
        self, kinds: tuple[str, ...], repo: str
    ) -> tuple[int, int | None]:
        """How many events of the kinds the repository has, and the newest id."""
        found = self.db.execute(
            f"SELECT COUNT(*), MAX(id) FROM events WHERE kind IN"
            f" ({','.join('?' * len(kinds))}) AND json_extract(payload, '$.repo') = ?",
            (*kinds, repo),
        ).fetchone()
        return found[0], found[1]

    def handed_off_leaf(self, projects: list[str], rng: str) -> int | None:
        """The leaf ticket of the projects whose latest handoff names the range."""
        found = self.db.execute(
            "SELECT e.item FROM events e JOIN items i ON i.id = e.item"
            " WHERE e.kind = 'handoff' AND json_extract(e.payload, '$.range') = ?"
            f" AND i.project IN ({','.join('?' * len(projects))})"
            " AND i.kind = 'ticket' AND i.deleted IS NULL"
            " AND NOT EXISTS (SELECT 1 FROM items c WHERE c.parent = i.id"
            "  AND c.deleted IS NULL)"
            " ORDER BY e.id DESC LIMIT 1",
            (rng, *projects),
        ).fetchone()
        return found["item"] if found else None

    def open_reviews(self) -> list[sqlite3.Row]:
        """review_opened events with no review_closed, oldest first."""
        return self.db.execute(
            "SELECT * FROM events o WHERE o.kind = 'review_opened' AND NOT EXISTS"
            " (SELECT 1 FROM events c WHERE c.kind = 'review_closed'"
            " AND json_extract(c.payload, '$.opened') = o.id) ORDER BY o.id"
        ).fetchall()

    def user_comments_since(self, after: int, repo: str) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT payload FROM events WHERE id > ? AND actor = 'user' AND kind IN"
            " ('review_comment', 'review_reply') AND json_extract(payload, '$.repo') = ?"
            " ORDER BY id",
            (after, repo),
        ).fetchall()

    def review_closed(self, opened: int) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM events WHERE kind = 'review_closed'"
                " AND json_extract(payload, '$.opened') = ?",
                (opened,),
            ).fetchone()
            is not None
        )

    def last_close_since(self, since: int, item: int) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT payload FROM events WHERE kind = 'review_closed' AND id > ?"
            " AND item = ? ORDER BY id DESC LIMIT 1",
            (since, item),
        ).fetchone()

    def newest(self) -> int:
        return self.db.execute("SELECT coalesce(max(id), 0) FROM events").fetchone()[0]

    def placed(self, items: list[int] | None = None) -> list[sqlite3.Row]:
        """Every placing by hand, of those items if given, oldest first."""
        among, args = among_items("item", items)
        return self.db.execute(
            f"SELECT item, payload FROM events WHERE kind = 'place'{among} ORDER BY id",
            args,
        ).fetchall()

    def placed_under(self, items: list[int]) -> set[int]:
        """The items ever placed by hand under one of those."""
        among, args = among_items(PLACED_UNDER, items)
        return {
            r[0]
            for r in self.db.execute(
                f"SELECT item FROM events WHERE kind = 'place'{among}", args
            )
        }

    def moved_at(self, project: str, items: list[int] | None = None) -> dict[int, str]:
        """When each item of the project (of those items if given) last
        moved, news-wise."""
        among, args = among_items("e.item", items)
        return {
            row[0]: row[1]
            for row in self.db.execute(
                "SELECT e.item, MAX(e.at) FROM events e JOIN items i ON i.id = e.item"
                " WHERE i.project = ? AND e.kind IN ('status', 'handoff', 'add',"
                f" 'edit', 'ask', 'reply', 'message'){among} GROUP BY e.item",
                (project, *args),
            )
        }


class LinkStore(Table):
    def add(self, item: int, other: str, via: str, title: str = "") -> None:
        """Records a link once; a title given again replaces the old one."""
        with self.store.atomic():
            self.db.execute(
                "INSERT INTO links (item, other, via, created, title)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT (item, other, via) DO UPDATE SET title = excluded.title"
                " WHERE excluded.title != ''",
                (item, other, via, now(), title),
            )

    def wanted_by(self, identity: str) -> list[sqlite3.Row]:
        """The keys and remotes the identity's items link to."""
        return self.db.execute(
            "SELECT DISTINCT l.other FROM links l JOIN items i ON i.id = l.item WHERE"
            " i.identity = ? AND l.via IN ('key', 'remote')",
            (identity,),
        ).fetchall()

    def clear_via(self, item: int, vias: tuple[str, ...]) -> None:
        with self.store.atomic():
            self.db.execute(
                f"DELETE FROM links WHERE item = ? AND via IN ({','.join('?' * len(vias))})",
                (item, *vias),
            )

    def touching(self, item: int, refs: list[str]) -> list[sqlite3.Row]:
        """The links but a branch's an item holds, and those naming it by one
        of its refs."""
        marks = ",".join("?" * len(refs))
        return self.db.execute(
            "SELECT item, other, via FROM links WHERE item = ? AND via != 'branch'"
            " UNION SELECT item, other, via FROM links"
            f" WHERE other IN ({marks}) AND via != 'branch'",
            (item, *refs),
        ).fetchall()

    def between(self) -> list[sqlite3.Row]:
        """Every link but a branch's: item, other and how."""
        return self.db.execute(
            "SELECT item, other, via FROM links WHERE via != 'branch'"
        ).fetchall()

    def drop_between(
        self, via: str, one: int, theirs: list[str], two: int, mine: list[str]
    ) -> None:
        """Forgets the links of one kind between two items, either way."""
        with self.store.atomic():
            self.db.execute(
                f"DELETE FROM links WHERE via = ? AND ((item = ? AND other IN"
                f" ({','.join('?' * len(theirs))})) OR (item = ? AND other IN"
                f" ({','.join('?' * len(mine))})))",
                (via, one, *theirs, two, *mine),
            )

    def retarget(self, old: str, new: str) -> None:
        with self.store.atomic():
            self.db.execute("UPDATE links SET other = ? WHERE other = ?", (new, old))

    def branches(self, item: int) -> list[str]:
        return [
            str(r["other"])
            for r in self.db.execute(
                "SELECT other FROM links WHERE item = ? AND via = 'branch'"
                " ORDER BY other",
                (item,),
            )
        ]

    def has_branch(self, item: int) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM links WHERE item = ? AND via = 'branch'", (item,)
            ).fetchone()
            is not None
        )

    def newest_branch(self, item: int) -> str:
        found = self.db.execute(
            "SELECT other FROM links WHERE item = ? AND via = 'branch'"
            " ORDER BY created DESC",
            (item,),
        ).fetchone()
        return found[0] if found else ""

    def ticket_of_branch(self, project: str, name: str) -> str:
        """The slug of the project's ticket a branch link names, or ""."""
        found = self.db.execute(
            "SELECT i.slug FROM links l JOIN items i ON i.id = l.item WHERE"
            " l.via = 'branch' AND l.other = ? AND i.project = ? AND i.deleted IS NULL"
            " ORDER BY l.created DESC",
            (name, project),
        ).fetchone()
        return found[0] if found else ""

    def urls(self, item: int) -> list[sqlite3.Row]:
        """URLs attached by hand, or a remote's: other and title."""
        return self.db.execute(
            "SELECT other, title FROM links WHERE item = ? AND other LIKE 'url:%'"
            " AND via IN ('url', 'remote') ORDER BY via = 'remote', created",
            (item,),
        ).fetchall()

    def remove_url(self, item: int, url: str) -> bool:
        """Drops a hand-attached URL; whether there was one."""
        with self.store.atomic():
            return bool(
                self.db.execute(
                    "DELETE FROM links WHERE item = ? AND other = ? AND via = 'url'",
                    (item, url),
                ).rowcount
            )


class ThreadStore(Table):
    def get(self, id: int) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM threads WHERE id = ?", (id,)).fetchone()

    def code_thread(self, repo: str, ref: str) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT * FROM threads WHERE kind = 'code' AND repo = ? AND ref = ?",
            (repo, ref),
        ).fetchone()

    def code_message(self, repo: str, ref: str) -> sqlite3.Row | None:
        """A reply in a code thread by its ref, with its thread's item."""
        return self.db.execute(
            "SELECT m.*, t.item AS item FROM messages m"
            " JOIN threads t ON t.id = m.thread"
            " WHERE t.kind = 'code' AND t.repo = ? AND m.ref = ?",
            (repo, ref),
        ).fetchone()

    def update_code(
        self, thread: int, record: str, question: str, status: str, anchor: str
    ) -> None:
        with self.store.atomic():
            self.db.execute(
                "UPDATE threads SET record = ?, question = ?, status = ?, anchor = ?"
                " WHERE id = ?",
                (record, question, status, anchor, thread),
            )

    def update_reply(self, message: int, record: str, text: str) -> None:
        with self.store.atomic():
            self.db.execute(
                "UPDATE messages SET record = ?, text = ? WHERE id = ?",
                (record, text, message),
            )

    def add_reply(
        self, thread: int, author: str, text: str, at: str, ref: str, record: str
    ) -> None:
        with self.store.atomic():
            self.db.execute(
                "INSERT INTO messages (thread, author, text, at, ref, record)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (thread, author, text, at, ref, record),
            )

    def add_code(
        self,
        item: int | None,
        repo: str,
        ref: str,
        record: str,
        anchor: str,
        question: str,
        status: str,
        created: str,
    ) -> None:
        with self.store.atomic():
            self.db.execute(
                "INSERT INTO threads (kind, item, repo, ref, record, anchor, question,"
                " status, created) VALUES ('code', ?, ?, ?, ?, ?, ?, ?, ?)",
                (item, repo, ref, record, anchor, question, status, created),
            )

    def adopt_code(self, item: int, repo: str, branch: str) -> None:
        """Item-less code threads of a branch join the item."""
        with self.store.atomic():
            self.db.execute(
                "UPDATE threads SET item = ? WHERE kind = 'code' AND repo = ? AND"
                " item IS NULL AND json_extract(anchor, '$.branch') = ?",
                (item, repo, branch),
            )

    def prune_code(self, repo: str, ref: str) -> None:
        """Retires the code threads and replies of a ref, freeing the ref."""
        with self.store.atomic():
            self.db.execute(
                "UPDATE threads SET status = 'pruned', ref = ref || '~' || id"
                " WHERE kind = 'code' AND repo = ? AND ref = ?",
                (repo, ref),
            )
            self.db.execute(
                "UPDATE messages SET ref = ref || '~' || id WHERE ref = ? AND thread"
                " IN (SELECT id FROM threads WHERE kind = 'code' AND repo = ?)",
                (ref, repo),
            )

    def live_code(self, repo: str) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT id, record FROM threads WHERE kind = 'code' AND repo = ? AND"
            " status != 'pruned' ORDER BY created, id",
            (repo,),
        ).fetchall()

    def records(self, thread: int) -> list[sqlite3.Row]:
        """The records of a thread's replies, in order."""
        return self.db.execute(
            "SELECT record FROM messages WHERE thread = ? AND record IS NOT NULL"
            " ORDER BY at, id",
            (thread,),
        ).fetchall()

    def code_listing(self, repo: str | None, status: str | None) -> list[sqlite3.Row]:
        query = "SELECT * FROM threads WHERE kind = 'code' AND status != 'pruned'"
        args: list[str] = []
        if repo:
            query += " AND repo = ?"
            args.append(repo)
        if status:
            query += " AND status = ?"
            args.append(status)
        return self.db.execute(query + " ORDER BY created, id", args).fetchall()

    def code_repos(self, ref: str) -> set[str]:
        """The repositories with a code thread or reply of this ref."""
        return {
            r[0]
            for r in self.db.execute(
                "SELECT t.repo FROM threads t WHERE t.kind = 'code' AND t.ref = ?"
                " UNION SELECT t.repo FROM messages m JOIN threads t ON t.id = m.thread"
                " WHERE t.kind = 'code' AND m.ref = ?",
                (ref, ref),
            )
        }

    def open(self, kind: str, item: int, question: str, created: str) -> int:
        with self.store.atomic():
            cursor = self.db.execute(
                "INSERT INTO threads (kind, item, question, status, created)"
                " VALUES (?, ?, ?, 'open', ?)",
                (kind, item, question, created),
            )
        return cursor.lastrowid or 0

    def set_ref(self, thread: int, ref: str) -> None:
        with self.store.atomic():
            self.db.execute("UPDATE threads SET ref = ? WHERE id = ?", (ref, thread))

    def add_message(self, thread: int, author: str, text: str, at: str) -> None:
        with self.store.atomic():
            self.db.execute(
                "INSERT INTO messages (thread, author, text, at) VALUES (?, ?, ?, ?)",
                (thread, author, text, at),
            )

    def by_ref(self, kind: str, ref: str) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT * FROM threads WHERE kind = ? AND ref = ?", (kind, ref)
        ).fetchone()

    def open_of(
        self, kind: str, item: int | None = None, items: list[int] | None = None
    ) -> list[sqlite3.Row]:
        """Open threads of the kind, of the item or items if given, oldest
        first."""
        query = "SELECT * FROM threads WHERE kind = ? AND status = 'open'"
        args: list[Any] = [kind]
        if item is not None:
            query += " AND item = ?"
            args.append(item)
        among, more = among_items("item", items)
        return self.db.execute(
            query + among + " ORDER BY id", [*args, *more]
        ).fetchall()

    def messages(self, thread: int) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM messages WHERE thread = ? ORDER BY at, id", (thread,)
        ).fetchall()

    def newest_code_replies(self, items: list[int] | None = None) -> list[sqlite3.Row]:
        """Each open code thread's newest message (of those items' threads
        if given): item, author, time, its record and the thread's."""
        among, args = among_items("t.item", items)
        return self.db.execute(
            "SELECT t.item, m.author, m.at, m.record, t.record FROM threads t"
            " JOIN messages m ON m.thread = t.id"
            " WHERE t.kind = 'code' AND t.status = 'open' AND t.item IS NOT NULL"
            f"{among} AND m.id = ("
            "  SELECT n.id FROM messages n WHERE n.thread = t.id"
            "  ORDER BY n.at DESC, n.id DESC LIMIT 1)",
            args,
        ).fetchall()


class SessionStore(Table):
    def live_of(self, agent: str) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM sessions WHERE agent = ? AND status != 'ended'", (agent,)
        ).fetchall()

    def get(self, id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM sessions WHERE id = ?", (id,)).fetchone()

    def every(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM sessions").fetchall()

    def touch(self, id: str, status: str, active: str | None, doing: str) -> None:
        """A seen session's status; its last_active and doing when given."""
        sets, args = ["status = ?"], [status]
        if active is not None:
            sets.append("last_active = ?")
            args.append(active)
        if doing:
            sets.append("doing = ?")
            args.append(doing)
        with self.store.atomic():
            self.db.execute(
                f"UPDATE sessions SET {', '.join(sets)} WHERE id = ?", (*args, id)
            )

    def save(
        self,
        id: str,
        harness: str,
        agent: str,
        codex_home: str,
        thread: str,
        transcript: str,
        pid: int | None,
        cwd: str,
        branch: str,
        item: int | None,
        pane: str,
        status: str,
        doing: str,
        at: str,
    ) -> None:
        with self.store.atomic():
            self.db.execute(
                "INSERT INTO sessions (id, harness, agent, codex_home, thread,"
                " transcript, pid, cwd, branch, item, pane, status, doing, started,"
                " last_active) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET agent = excluded.agent,"
                " codex_home = excluded.codex_home, thread = excluded.thread,"
                " transcript = CASE WHEN excluded.transcript != ''"
                " THEN excluded.transcript ELSE transcript END,"
                " pid = coalesce(excluded.pid, pid), cwd = excluded.cwd,"
                " branch = excluded.branch, item = excluded.item,"
                " pane = excluded.pane, status = excluded.status,"
                " doing = CASE WHEN excluded.doing != '' THEN excluded.doing"
                " ELSE doing END,"
                " last_active = CASE WHEN excluded.status = 'working'"
                " THEN excluded.last_active ELSE last_active END",
                (
                    id,
                    harness,
                    agent,
                    codex_home,
                    thread,
                    transcript,
                    pid,
                    cwd,
                    branch,
                    item,
                    pane,
                    status,
                    doing,
                    at,
                    at,
                ),
            )

    def set_status(self, id: str, status: str) -> None:
        with self.store.atomic():
            self.db.execute("UPDATE sessions SET status = ? WHERE id = ?", (status, id))

    def looked(self, id: str, event: int) -> None:
        """The session has looked at every event up to this id."""
        with self.store.atomic():
            self.db.execute(
                "UPDATE sessions SET last_event = ? WHERE id = ?", (event, id)
            )

    def claim(self, project: str, slug: str, session: str, at: str) -> None:
        with self.store.atomic():
            self.db.execute(
                "INSERT INTO claims (project, slug, session, at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (project, slug) DO UPDATE"
                " SET session = excluded.session, at = excluded.at",
                (project, slug, session, at),
            )

    def unclaim(self, session: str, project: str = "", slug: str = "") -> int:
        """Lets go of the session's claims, one ticket's or all; how many."""
        query = "DELETE FROM claims WHERE session = ?"
        args: list[str] = [session]
        if slug:
            query += " AND slug = ?"
            args.append(slug)
        if project:
            query += " AND project = ?"
            args.append(project)
        with self.store.atomic():
            return self.db.execute(query, args).rowcount

    def holder(self, project: str, slug: str) -> str:
        found = self.db.execute(
            "SELECT session FROM claims WHERE project = ? AND slug = ?",
            (project, slug),
        ).fetchone()
        return found[0] if found else ""

    def held_by_others(self, session: str, agent: str, since: str) -> list[sqlite3.Row]:
        """Claims of the agent's other live sessions active since: held_project,
        held_slug and the session's columns."""
        return self.db.execute(
            "SELECT c.project AS held_project, c.slug AS held_slug, s.*"
            " FROM claims c JOIN sessions s ON s.id = c.session"
            " WHERE c.session != ? AND s.agent = ? AND s.status != 'ended'"
            " AND s.last_active >= ?",
            (session, agent, since),
        ).fetchall()

    def working_under(self, item: int) -> list[sqlite3.Row]:
        """Status of the unended sessions on the item or a ticket under it."""
        return self.db.execute(
            "SELECT s.status FROM sessions s JOIN items i ON i.id = s.item"
            " WHERE s.status != 'ended' AND (i.id = ? OR i.parent = ?)",
            (item, item),
        ).fetchall()


class SyncStore(Table):
    def states(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM sync_state ORDER BY connector").fetchall()

    def record_ok(self, connector: str, cursor: str | None, at: str) -> None:
        with self.store.atomic():
            self.db.execute(
                "INSERT INTO sync_state (connector, cursor, last_ok, last_error)"
                " VALUES (?, ?, ?, NULL) ON CONFLICT(connector) DO UPDATE SET"
                " cursor = excluded.cursor, last_ok = excluded.last_ok,"
                " last_error = NULL",
                (connector, cursor, at),
            )

    def record_error(self, connector: str, error: str) -> None:
        with self.store.atomic():
            self.db.execute(
                "INSERT INTO sync_state (connector, last_error) VALUES (?, ?)"
                " ON CONFLICT(connector) DO UPDATE SET last_error = excluded.last_error",
                (connector, error),
            )

    def meta(self, key: str, default: str = "") -> str:
        found = self.db.execute(
            "SELECT value FROM meta WHERE key = ?", (key,)
        ).fetchone()
        return found[0] if found else default

    def set_meta(self, key: str, value: str) -> None:
        with self.store.atomic():
            self.db.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )


class ReviewerStore(Table):
    """Dashgpt's reviewer tables, with its names and shapes; each is made on
    first write."""

    LEDGER_TABLES = (
        "reviewer_rotation_cache",
        "reviewer_buddy",
        "reviewer_unavailable",
    )

    def has_table(self, name: str) -> bool:
        return bool(
            self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone()
        )

    def rotation_data(self, source: str) -> str | None:
        """The cached rotation's JSON for the source channel."""
        if not self.has_table("reviewer_rotation_cache"):
            return None
        row = self.db.execute(
            "SELECT data FROM reviewer_rotation_cache WHERE source = ?", (source,)
        ).fetchone()
        return row[0] if row else None

    def set_rotation_data(self, source: str, data: str) -> None:
        with self.store.atomic():
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS reviewer_rotation_cache"
                " (source TEXT PRIMARY KEY, data TEXT NOT NULL)"
            )
            self.db.execute(
                "INSERT OR REPLACE INTO reviewer_rotation_cache (source, data)"
                " VALUES (?, ?)",
                (source, data),
            )

    def buddy(self, source_url: str) -> str | None:
        if not self.has_table("reviewer_buddy"):
            return None
        row = self.db.execute(
            "SELECT username FROM reviewer_buddy WHERE source_url = ?", (source_url,)
        ).fetchone()
        return row[0] if row else None

    def set_buddy(self, source_url: str, username: str) -> None:
        with self.store.atomic():
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS reviewer_buddy"
                " (source_url TEXT PRIMARY KEY, username TEXT NOT NULL)"
            )
            self.db.execute(
                "INSERT OR REPLACE INTO reviewer_buddy (source_url, username)"
                " VALUES (?, ?)",
                (source_url, username),
            )

    def unavailable(self) -> frozenset[str]:
        if not self.has_table("reviewer_unavailable"):
            return frozenset()
        return frozenset(
            r[0] for r in self.db.execute("SELECT username FROM reviewer_unavailable")
        )

    def mark_unavailable(self, username: str, reason: str = "") -> None:
        with self.store.atomic():
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS reviewer_unavailable"
                " (username TEXT PRIMARY KEY, reason TEXT NOT NULL DEFAULT '')"
            )
            self.db.execute(
                "INSERT OR REPLACE INTO reviewer_unavailable (username, reason)"
                " VALUES (?, ?)",
                (username, reason),
            )

    def clear_unavailable(self, username: str) -> None:
        with self.store.atomic():
            if self.has_table("reviewer_unavailable"):
                self.db.execute(
                    "DELETE FROM reviewer_unavailable WHERE username = ?", (username,)
                )

    def import_ledger(self, ledger: Ledger) -> dict[str, int]:
        """Copies dashgpt's reviewer tables as they are; rows added, per table."""
        added: dict[str, int] = {}
        present = ledger.tables()
        with self.store.atomic():
            for table in self.LEDGER_TABLES:
                if table not in present:
                    continue
                columns = ledger.columns(table)
                self.db.execute(
                    f"CREATE TABLE IF NOT EXISTS {table} ("
                    + ", ".join(
                        f"{c} TEXT PRIMARY KEY" if i == 0 else f"{c} TEXT"
                        for i, c in enumerate(columns)
                    )
                    + ")"
                )
                for r in ledger.rows(table):
                    cursor = self.db.execute(
                        f"INSERT OR IGNORE INTO {table} ({', '.join(columns)}) VALUES"
                        f" ({', '.join('?' * len(columns))})",
                        tuple(r),
                    )
                    added[table] = added.get(table, 0) + cursor.rowcount
        return added


class Ledger:
    """Dashgpt's own database, only read."""

    def __init__(self, path: Path) -> None:
        if not path.exists():
            raise TrackError(f"{path}: no dashgpt database")
        self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self.db.row_factory = sqlite3.Row

    def close(self) -> None:
        self.db.close()

    def tables(self) -> set[str]:
        return {
            r[0]
            for r in self.db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }

    def columns(self, table: str) -> list[str]:
        return [r[1] for r in self.db.execute(f"PRAGMA table_info({table})")]

    def rows(self, table: str) -> list[sqlite3.Row]:
        return self.db.execute(f"SELECT * FROM {table}").fetchall()

    def tracked_items(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM tracked_items ORDER BY key").fetchall()

    def history_items(self) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM history_items ORDER BY created_at, id"
        ).fetchall()

    def actions(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM actions ORDER BY id").fetchall()
