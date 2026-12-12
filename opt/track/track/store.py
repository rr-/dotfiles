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
from collections.abc import Iterator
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

SCHEMA_VERSION = 10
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


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=10000")
    return db


class SqliteStore:
    def __init__(
        self,
        path: Path | None = None,
        actor: str = "user",
        session: str | None = None,
    ) -> None:
        self.path = path or paths.db()
        self.home = self.path
        self.actor = actor
        self.session = session or os.environ.get("CLAUDE_SESSION_ID") or None
        self.db = connect(self.path)
        self.depth = 0
        self.tx_at: str | None = None
        self.project_touched = ""
        self.migrate()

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
        self.db.close()

    @contextlib.contextmanager
    def atomic(self) -> Iterator[None]:
        """One transaction around everything inside, however deeply nested."""
        if self.depth == 0:
            self.db.execute("BEGIN IMMEDIATE")
            # One call, one moment: its events share the time.
            self.tx_at = now()
        self.depth += 1
        try:
            yield
        except BaseException:
            self.depth -= 1
            if self.depth == 0:
                self.tx_at = None
                self.db.execute("ROLLBACK")
            raise
        self.depth -= 1
        if self.depth == 0:
            self.tx_at = None
            self.db.execute("COMMIT")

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
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO events (item, kind, at, actor, session, payload, key)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                item,
                kind,
                at or self.tx_at or now(),
                actor or self.actor,
                self.session,
                json.dumps(payload or {}, ensure_ascii=False),
                key,
            ),
        )
        return cursor.rowcount > 0

    def events(self, item: int, kinds: tuple[str, ...] = ()) -> list[sqlite3.Row]:
        query = "SELECT * FROM events WHERE item = ?"
        args: list[Any] = [item]
        if kinds:
            query += f" AND kind IN ({','.join('?' * len(kinds))})"
            args.extend(kinds)
        return self.db.execute(query + " ORDER BY id", args).fetchall()

    def meta(self, key: str, default: str = "") -> str:
        found = self.db.execute(
            "SELECT value FROM meta WHERE key = ?", (key,)
        ).fetchone()
        return found[0] if found else default

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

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
        return json.loads(self.project_row(name)["repos"])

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
        rows = self.db.execute(
            "SELECT id, slug, parent, state, reason FROM items"
            " WHERE kind = 'project' AND deleted IS NULL"
        ).fetchall()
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
            last = self.events(project["id"], ("retire",))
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

    def link(self, item: int, other: str, via: str, title: str = "") -> None:
        """Records a link once; a title given again replaces the old one."""
        self.db.execute(
            "INSERT INTO links (item, other, via, created, title) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT (item, other, via) DO UPDATE SET title = excluded.title"
            " WHERE excluded.title != ''",
            (item, other, via, now(), title),
        )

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

    def decision(self, thread: sqlite3.Row) -> Decision:
        item = self.item(thread["item"])
        messages = self.db.execute(
            "SELECT author, text, at FROM messages WHERE thread = ? ORDER BY at, id",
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

    def decisions(self, name: str) -> list[Decision]:
        """A project's decisions in the order they were asked."""
        found = self.db.execute(
            "SELECT t.* FROM threads t JOIN items i ON i.id = t.item"
            " WHERE i.project = ? AND t.kind = 'decision' ORDER BY t.num",
            (name,),
        ).fetchall()
        return [self.decision(t) for t in found]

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
            last = max(highest, int(self.meta("decision_seq", "0") or 0))
            self.set_meta("decision_seq", str(last + 1))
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
