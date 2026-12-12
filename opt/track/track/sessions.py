"""The agents' sessions: who is running where, and what each is told.

Every hook of both harnesses (Claude Code and Codex) carries the session's
id, its cwd and its transcript path; register() keeps one row per session
from them. Codex's session_id is its thread UUID, which `codex queue`
needs to wake it; its CODEX_HOME comes from the hook's environment.

A session's scope comes from its row, never from the repository alone:

1. the project of the item its branch belongs to;
2. else the projects that list its repository and whose owner is its
   agent (items.owner; a nested project holds its parent's);
3. else the one project that lists its repository, when only one does.

Projects owned by another agent count in none of them: owners change
hands but never mix, so only the owner's sessions hear a project's news,
and the previous owner's sessions hear once that it left them.

4. Within the scope, a ticket that another live session of the same
   agent holds is not heard. A session holds a ticket from the moment it
   acts on it through track (handoff, set, note, update, split, a
   decision) or works on its branch; the latest session to act takes it
   over. A holder that ends, or stays quiet for CLAIM_HOURS, lets go.
   Tickets nobody holds still reach every session in scope.

A repository that no project lists at all keeps the forge match: the
session hears about items on forge repositories its git remotes point at,
so a work session still hears messages on its merge requests and tickets.

Standard library only: the PostToolUse hook imports it.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import here, messages
from .store import Store, now

AGENTS = {"claude": "kuu", "codex": "koko"}
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
THREAD_WINDOW = 600  # seconds between a rollout's start and the session's
QUIET = 24 * 3600  # a Codex rollout untouched this long: the session is over
DOING_EVERY = 30  # seconds between two tool calls' doing lines of a session
DOING_WIDTH = 100
FILE_TOOLS = ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit")


# Which news wakes an idle agent. Slice 3 renames the states; only the
# three functions below know their words.


def claim(state: str, reason: str = "") -> str:
    """word·reason, as the agent is told it: agent·land, user·review."""
    return f"{state}·{reason}" if reason else state


def state_wakes(before: str, after: str) -> bool:
    """A state move that hands the agent work: approved to land, or sent
    back with replies to answer."""
    return after in HANDS_AGENT and before != after


HANDS_AGENT = ("agent·land", "agent·reply")


def hands_agent(state: str, reason: str = "") -> bool:
    """An item's state that waits on its agent; a session's first look
    lists the items in its scope that are in one."""
    return claim(state, reason) in HANDS_AGENT


def wakes(line: Mapping[str, Any]) -> bool:
    """A news line an idle agent is woken for; the rest ride along to its
    next turn."""
    kind = line.get("type")
    if kind in ("answer", "message", "item_message", "review_closed"):
        return True
    if kind == "review":
        # A comment or reply in git review: the user is waiting on an answer.
        return (line.get("record") or {}).get("type") != "approval"
    if kind == "state":
        return state_wakes(
            claim(str(line.get("from") or ""), str(line.get("from_reason") or "")),
            claim(str(line.get("to") or ""), str(line.get("to_reason") or "")),
        )
    if kind == "forge":
        state = (line.get("changed") or {}).get("state") or []
        return len(state) == 2 and state[1] == "merged"
    return False


# Rows


def harness_of(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
    """codex when the payload or the environment says so, else claude."""
    transcript = str(payload.get("transcript_path") or "")
    codex_home = env.get("CODEX_HOME", "")
    if "turn_id" in payload or "/.codex" in transcript:
        return "codex"
    if codex_home and transcript.startswith(codex_home):
        return "codex"
    return "claude"


def harness_pid(name: str, start: int | None = None) -> int | None:
    """The harness process this hook runs under: the nearest ancestor
    named claude or codex (or node running it); None when not found."""
    pid = os.getppid() if start is None else start
    for _ in range(12):
        if pid <= 1:
            return None
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return None
        comm = stat[stat.index("(") + 1 : stat.rindex(")")]
        if comm == name:
            return pid
        if comm == "node":
            try:
                argv = Path(f"/proc/{pid}/cmdline").read_bytes()
            except OSError:
                argv = b""
            if name.encode() in argv:
                return pid
        pid = int(stat[stat.rindex(")") + 2 :].split()[1])
    return None


def doing_of(payload: Mapping[str, Any]) -> str:
    """One line on what the session does: its prompt, quoted, or its tool
    call ("Bash: pytest -q", "Edit track/x.py"); "" for neither."""
    from .bus import SHELLS, shell_command

    prompt = str(payload.get("prompt") or "").strip()
    tool = str(payload.get("tool_name") or "")
    given = payload.get("tool_input") or {}
    if prompt:
        said = f"“{prompt.splitlines()[0]}”"
    elif tool in SHELLS:
        said = f"{tool}: {shell_command(given)}"
    elif not tool:
        return ""
    elif not isinstance(given, dict):
        said = tool
    elif tool in FILE_TOOLS and (
        path := given.get("file_path") or given.get("notebook_path")
    ):
        cwd = str(payload.get("cwd") or "")
        path = str(path)
        if cwd and path.startswith(cwd.rstrip("/") + "/"):
            path = path[len(cwd.rstrip("/")) + 1 :]
        said = f"{tool} {path}"
    else:
        name = tool.removeprefix("mcp__").replace("__", ".")
        what = next(
            (
                str(given[k])
                for k in ("description", "pattern", "query", "url", "id")
                if given.get(k)
            ),
            "",
        )
        said = f"{name} {what}" if what else name
    said = " ".join(said.split())
    return said if len(said) <= DOING_WIDTH else said[: DOING_WIDTH - 1] + "…"


def doing_stamp(id: str) -> Path | None:
    """The file whose time says when the session's doing line last moved."""
    from .inbox import session_file

    try:
        return session_file(id).with_suffix(".doing")
    except ValueError:
        return None


def due(id: str, at: float | None = None) -> bool:
    """Whether a tool call may set the session's doing line: the last move
    is DOING_EVERY seconds old."""
    import time

    stamp = doing_stamp(id)
    if stamp is None:
        return False
    try:
        written = stamp.stat().st_mtime
    except OSError:
        return True
    return (time.time() if at is None else at) - written >= DOING_EVERY


def moved(id: str, at: float | None = None) -> None:
    """The session's doing line moved now (or at)."""
    stamp = doing_stamp(id)
    if stamp is None:
        return
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
        if at is not None:
            os.utime(stamp, (at, at))
    except OSError:
        pass


def find_thread(codex_home: str, cwd: str, started: str) -> str:
    """The thread of the Codex rollout under codex_home that began in cwd
    near started; "" when none or more than one matches."""
    import datetime

    try:
        when = datetime.datetime.fromisoformat(started).astimezone()
    except ValueError:
        return ""
    found = set()
    for path in Path(codex_home, "sessions").glob("**/rollout-*.jsonl"):
        try:
            with open(path) as handle:
                first = json.loads(handle.readline() or "{}")
            meta = first.get("payload") or {}
            begun = datetime.datetime.fromisoformat(
                str(meta.get("timestamp") or "").replace("Z", "+00:00")
            )
        except (OSError, ValueError):
            continue
        if first.get("type") != "session_meta" or meta.get("cwd") != cwd:
            continue
        if abs((begun - when).total_seconds()) <= THREAD_WINDOW and meta.get("id"):
            found.add(str(meta["id"]))
    return found.pop() if len(found) == 1 else ""


def listing(store: Store, cwd: str) -> list[str]:
    """The projects that list the repository holding cwd (or its main
    checkout, for a worktree), at the deepest repository that matches."""
    from .inbox import repo_here

    places = [Path(cwd).resolve()]
    if main := repo_here(cwd):
        places.append(Path(main))
    best: tuple[int, list[str]] = (0, [])
    for name in store.projects():
        for line in store.repos(name):
            repo = Path(os.path.expanduser(line)).resolve()
            if any(p == repo or repo in p.parents for p in places):
                depth = len(repo.parts)
                if depth > best[0]:
                    best = (depth, [name])
                elif depth == best[0] and name not in best[1]:
                    best[1].append(name)
    return sorted(best[1])


def item_of(store: Store, names: list[str], branch: str) -> int | None:
    """The item the branch belongs to in one of the listing projects."""
    for name in names:
        if slug := here.ticket_for_branch(store, name, branch):
            return store.item_id(name, slug)
    return None


def get(store: Store, id: str) -> sqlite3.Row | None:
    return store.db.execute("SELECT * FROM sessions WHERE id = ?", (id,)).fetchone()


def register(
    store: Store,
    payload: Mapping[str, Any],
    env: Mapping[str, str] | None = None,
    status: str = "working",
    full: bool = True,
    pid: int | None = None,
    doing: str = "",
) -> sqlite3.Row | None:
    """Records the session a hook's payload names; returns its row, or None
    without a session id. A prompt or tool call (working) moves
    last_active, and doing, when given, replaces its line; full looks
    again at the folder, branch, item and pid, which a row seen before
    skips unless its cwd moved."""
    env = os.environ if env is None else env
    id = str(payload.get("session_id") or "")
    if not id:
        return None
    cwd = str(payload.get("cwd") or os.getcwd())
    at = now()
    old = get(store, id)
    if old is not None and not full and old["cwd"] == cwd:
        sets, args = ["status = ?"], [status]
        if status == "working":
            sets.append("last_active = ?")
            args.append(at)
        if doing:
            sets.append("doing = ?")
            args.append(doing)
        store.db.execute(
            f"UPDATE sessions SET {', '.join(sets)} WHERE id = ?", (*args, id)
        )
        return get(store, id)
    harness = old["harness"] if old is not None else harness_of(payload, env)
    agent = env.get("TRACK_AGENT") or AGENTS[harness]
    codex_home = ""
    thread = ""
    if harness == "codex":
        codex_home = env.get("CODEX_HOME") or str(Path.home() / ".codex")
        if UUID.fullmatch(id):
            thread = id
        else:
            started = old["started"] if old is not None else at
            thread = find_thread(codex_home, cwd, started)
    branch = here.branch(cwd)
    item = item_of(store, listing(store, cwd), branch)
    if harness == "codex":
        pid = None  # its hooks may run under the shared app-server daemon
    elif pid is None:
        pid = harness_pid(harness)
    transcript = str(payload.get("transcript_path") or "")
    with store.atomic():
        store.db.execute(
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
            " doing = CASE WHEN excluded.doing != '' THEN excluded.doing ELSE doing END,"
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
                env.get("TMUX_PANE", ""),
                status,
                doing,
                at,
                at,
            ),
        )
    return get(store, id)


def set_status(store: Store, id: str, status: str) -> None:
    store.db.execute("UPDATE sessions SET status = ? WHERE id = ?", (status, id))


def looked(store: Store, id: str, event: int) -> None:
    """The session has looked at every event up to this id."""
    store.db.execute("UPDATE sessions SET last_event = ? WHERE id = ?", (event, id))


def newest(store: Store) -> int:
    return store.db.execute("SELECT coalesce(max(id), 0) FROM events").fetchone()[0]


def alive(row: sqlite3.Row, at: float | None = None) -> bool:
    """Whether the session can still be running. Claude: its pid. Codex,
    whose hooks may run under a shared daemon: its rollout was written in
    the last day (an unknown or missing one says nothing)."""
    import time

    if row["harness"] == "codex":
        if not row["transcript"]:
            return True
        try:
            written = Path(row["transcript"]).stat().st_mtime
        except OSError:
            return True
        return (time.time() if at is None else at) - written < QUIET
    return pid_alive(row["pid"])


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return True  # unknown: only the session's end or the timeout stop it
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# Scope


@dataclass(frozen=True)
class Scope:
    projects: frozenset[str] = frozenset()
    forges: frozenset[str] = frozenset()  # only for a repository no project lists
    repo: str = ""
    why: str = ""
    agent: str = ""
    # (project, ticket) pairs that another live session of the agent holds.
    held: frozenset[tuple[str, str]] = frozenset()

    def keep(self, line: Mapping[str, Any]) -> bool:
        ticket = str(line.get("ticket") or "")
        if ticket and (str(line.get("project") or ""), ticket) in self.held:
            return False
        # A project handed to another agent: the one it left hears it once.
        if (
            line.get("type") == "owner"
            and self.agent
            and line.get("from") == self.agent
        ):
            return True
        named = set(line.get("projects") or ()) | {str(line.get("project") or "")}
        if self.projects & named:
            return True
        if self.repo and line.get("repo") == self.repo:
            return True
        return any(
            messages.same_repo(mine, theirs)
            for mine in self.forges
            for theirs in line.get("repos") or ()
        )


def owned(store: Store, agent: str, names: list[str]) -> list[str]:
    """Rule 2: the projects among names whose owner is the agent."""
    if not agent or not names:
        return []
    marks = ", ".join("?" * len(names))
    return [
        r[0]
        for r in store.db.execute(
            "SELECT slug FROM items WHERE kind = 'project' AND deleted IS NULL"
            f" AND owner = ? AND slug IN ({marks}) ORDER BY slug",
            (agent, *names),
        )
    ]


def elsewhere(store: Store, agent: str, name: str) -> bool:
    """The project is owned by another agent: owners never mix, so a
    session of any other agent never hears its news."""
    owner = store.project_row(name)["owner"]
    return bool(owner) and owner != agent


def scope(store: Store, row: sqlite3.Row) -> Scope:
    """What the session hears about, by the rules in the module's text,
    less the tickets that another live session holds (rule 4)."""
    found = scope_of(store, row)
    held = held_elsewhere(store, row)
    return dataclasses.replace(found, held=held) if held else found


def scope_of(store: Store, row: sqlite3.Row) -> Scope:
    from .inbox import repo_here

    agent = row["agent"]
    retired = store.retired()
    if row["item"] is not None:
        item = store.item(row["item"])
        if (
            item is not None
            and item["deleted"] is None
            and item["project"] not in retired
            and not elsewhere(store, agent, item["project"])
        ):
            return Scope(frozenset({item["project"]}), why="branch", agent=agent)
    cwd = str(row["cwd"] or "")
    names = listing(store, cwd) if cwd else []
    if gone := [name for name in names if name in retired]:
        names = [name for name in names if name not in retired]
        if not names:
            return Scope(why=f"retired: {', '.join(gone)}", agent=agent)
    if mine := owned(store, agent, names):
        return Scope(frozenset(mine), why="owner", agent=agent)
    free = [name for name in names if not elsewhere(store, agent, name)]
    if len(free) == 1:
        return Scope(frozenset(free), why="repository", agent=agent)
    if names:
        why = "several projects list the repository" if free else "owned by others"
        return Scope(why=why, agent=agent)
    repo = repo_here(cwd) if cwd else None
    if repo is None:
        return Scope(why="not in a repository", agent=agent)
    return Scope(
        forges=frozenset(messages.git_remotes(repo)),
        repo=repo,
        why="forge remotes",
        agent=agent,
    )


# Rule 4: tickets held by sessions

CLAIM_HOURS = 12  # a holder quiet this long lets its tickets go


def take(store: Store, session: str, project: str, slug: str) -> None:
    """The session holds the ticket from now on: it acted on it."""
    if not session or not project or not slug:
        return
    store.db.execute(
        "INSERT INTO claims (project, slug, session, at) VALUES (?, ?, ?, ?)"
        " ON CONFLICT (project, slug) DO UPDATE"
        " SET session = excluded.session, at = excluded.at",
        (project, slug, session, now()),
    )


def release(store: Store, session: str, project: str = "", slug: str = "") -> int:
    """The session stops holding the ticket, or every ticket it holds
    without slug; project "" matches any. Returns how many it let go."""
    query = "DELETE FROM claims WHERE session = ?"
    args: list[str] = [session]
    if slug:
        query += " AND slug = ?"
        args.append(slug)
    if project:
        query += " AND project = ?"
        args.append(project)
    return store.db.execute(query, args).rowcount


def holder(store: Store, project: str, slug: str) -> str:
    """The session that holds the ticket, or "" when none does."""
    found = store.db.execute(
        "SELECT session FROM claims WHERE project = ? AND slug = ?",
        (project, slug),
    ).fetchone()
    return found[0] if found else ""


def held_elsewhere(store: Store, row: sqlite3.Row) -> frozenset[tuple[str, str]]:
    """The tickets that another live session of the same agent holds."""
    import datetime

    quiet = datetime.datetime.now() - datetime.timedelta(hours=CLAIM_HOURS)
    rows = store.db.execute(
        "SELECT c.project AS held_project, c.slug AS held_slug, s.*"
        " FROM claims c JOIN sessions s ON s.id = c.session"
        " WHERE c.session != ? AND s.agent = ? AND s.status != 'ended'"
        " AND s.last_active >= ?",
        (row["id"], row["agent"], quiet.isoformat(timespec="microseconds")),
    ).fetchall()
    return frozenset((r["held_project"], r["held_slug"]) for r in rows if alive(r))


# The strip: what each agent session is doing, at the end of NOW

STUCK = 30  # minutes working without a tool call that earn a ⚠
GONE_SHOWN = 60  # minutes a gone session stays on the strip
MARK = {"working": "🔵", "idle": "⚪", "gone": "➖"}


@dataclass(frozen=True)
class Strip:
    """One session's line on the strip."""

    id: str
    agent: str
    harness: str
    pane: str  # $TMUX_PANE, which g selects the window of
    status: str  # working | idle | gone
    minutes: int  # since its last prompt or tool call
    doing: str
    scope: tuple[str, ...]  # the projects it hears about; a repository's name
    warnings: tuple[str, ...] = ()
    window: str = ""  # the pane's tmux window, when the view knows it

    def label(self) -> str:
        """🔵 koko working 2m, as a tab's header shows its agent."""
        return f"{MARK[self.status]} {self.agent} {self.status} {ago(self.minutes)}"


def ago(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 48 * 60:
        return f"{minutes // 60}h"
    return f"{minutes // 1440}d"


def strip(store: Store, at: float | None = None) -> list[Strip]:
    """The agent sessions worth a line, working first, then idle, then gone
    (ended, or its process is): a gone one only for an hour."""
    import datetime
    import time

    at = time.time() if at is None else at
    out = []
    for row in store.db.execute("SELECT * FROM sessions"):
        try:
            then = datetime.datetime.fromisoformat(row["last_active"]).timestamp()
        except ValueError:
            continue
        minutes = max(0, int((at - then) // 60))
        status = row["status"]
        if status == "ended" or not alive(row, at):
            status = "gone"
        if status == "gone" and minutes > GONE_SHOWN:
            continue
        found = scope(store, row)
        heard = tuple(sorted(found.projects))
        if not heard and found.repo:
            heard = (Path(found.repo).name,)
        warnings = []
        if status == "working" and minutes >= STUCK:
            warnings.append(f"no tool call for {ago(minutes)}")
        if not heard:
            warnings.append("no scope")
        if row["harness"] == "codex" and not row["thread"]:
            warnings.append("no thread: cannot be woken")
        out.append(
            Strip(
                row["id"],
                row["agent"],
                row["harness"],
                row["pane"],
                status,
                minutes,
                row["doing"],
                heard,
                tuple(warnings),
            )
        )
    order = {"working": 0, "idle": 1, "gone": 2}
    return sorted(out, key=lambda s: (order[s.status], s.minutes, s.agent))


def owner_line(found: list[Strip], owner: str, projects: tuple[str, ...]) -> str:
    """The owner's session for a tab's projects, as its header shows it:
    the busiest, most recent one that hears about them; "" for none."""
    for line in found:
        if line.agent == owner and set(line.scope) & set(projects):
            return line.label()
    return ""


def pending(store: Store, found: Scope) -> list[dict[str, Any]]:
    """Items in the scope whose state waits on the agent (the first look)."""
    out = []
    for name in sorted(found.projects):
        if name not in store.projects():
            continue
        for row in store.ticket_rows(name):
            if hands_agent(row["state"], row["reason"]):
                out.append(
                    {
                        "type": "state",
                        "project": name,
                        "ticket": row["slug"],
                        "where": f"{name}/{row['slug']}",
                        "from": "",
                        "to": row["state"],
                        "to_reason": row["reason"],
                        "title": row["title"],
                        "current": True,
                    }
                )
    return out
