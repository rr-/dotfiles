"""What is news for an agent session since it last looked, as JSON lines.

The user's lines: an answer to a decision, a reply the user wrote under
one, a code review record the user left in git review (a comment or
reply, or a whole commit's verdict), as git review keeps it, with the
repository and the item it belongs to, and a message the user landed on
an item (messages.py says which items it is about). For a registered
session (sessions.py) two more from its start on: the user's own state
moves on items (the live view, an approval), so an agent never asks for
what the user already did, and forge facts sync and react saw on remote
items (merged, closed, pipeline, conflicts, approvals).

A session hears the lines in its scope (sessions.scope). The seen file
lists the lines already printed, one key each, so a line whose time is
older than one already printed still prints once; it is the one record
of what was delivered, whichever hook or waiter delivered it. A seen file
from before the keys (one timestamp) counts every line up to that time
as seen.

The hooks: SessionStart and a first prompt give the first look (all
marked seen, but messages still waiting on an agent and items whose
state waits on it); UserPromptSubmit and PostToolUse (bus.news) add the
unread lines as context, behind a gate: the newest event id the session
looked at, kept in its row; `track wait` wakes an idle session with the
lines that wake (sessions.wakes).
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import re
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from . import messages, paths
from .store import Store

# Claude Code caps a hook's context at 10,000 characters
CONTEXT_LIMIT = 9500
RECORD_LIMIT = 500
MESSAGE_LIMIT = 3000
STALE_SECONDS = 7 * 24 * 3600
# The fields of a remote item's change that are news for its agent.
FORGE_FACTS = ("state", "status", "pipeline", "conflicts", "approved", "approvals")


def unseen(
    store: Store,
    seen: Path,
    project: str | None = None,
    keep: Callable[[dict], bool] | None = None,
    mark_only: bool = False,
    since: str | None = None,
    fits: Callable[[list[str]], int] | None = None,
) -> list[str]:
    """The lines to print; the seen file moves past them. keep narrows the
    lines; mark_only marks everything seen and prints nothing, but a
    message still waiting on an agent, which every session may take.
    With since (a session's start), the user's state moves and the forge
    facts from then on are lines too. fits says how many of the lines
    fit where they go; only those are marked seen, the rest stay unread."""
    lines = seen.read_text().split("\n") if seen.exists() else []
    keys = {line for line in lines if "|" in line}
    legacy = next((line for line in lines if line and "|" not in line), "")
    found: list[tuple[str, int, str, dict]] = []
    for name in [project] if project else store.projects():
        for d in store.decisions(name):
            if d.status == "answered":
                answer = {
                    "type": "answer",
                    "id": d.id,
                    "project": d.project,
                    "ticket": d.ticket,
                    "question": d.question,
                    "answer": d.answer,
                    "answered_by": d.answered_by,
                    "answered": d.answered,
                }
                found.append(
                    (d.answered, d.number, f"answer|{d.id}|{d.answered}", answer)
                )
            for m in d.thread:
                if m.author == "user":
                    message = {
                        "type": "message",
                        "id": d.id,
                        "project": d.project,
                        "ticket": d.ticket,
                        "text": m.text,
                        "created": m.created,
                    }
                    found.append(
                        (m.created, d.number, f"message|{d.id}|{m.created}", message)
                    )
    found += reviewed(store, project) + reviews_closed(store, project)
    found += [
        item
        for item in messages.lines(store)
        if not project or project in item[3]["projects"]
    ]
    if since is not None:
        found += moved(store, since, project) + observed(store, since, project)
        found += handed(store, since, project)
    found.sort(key=lambda item: item[:2])
    if legacy:
        keys |= {key for when, _, key, _ in found if when <= legacy}
    if mark_only:
        keys |= {item[2] for item in found if not item[3].get("waiting")}
    new = [item for item in found if item[2] not in keys]
    if keep is not None:
        new = [item for item in new if keep(item[3])]
    if fits is not None:
        new = new[: fits([json.dumps(item[3], ensure_ascii=False) for item in new])]
    if new or legacy or mark_only:
        seen.parent.mkdir(parents=True, exist_ok=True)
        partial = seen.with_name(seen.name + ".tmp")
        partial.write_text(
            "".join(f"{k}\n" for k in sorted(keys | {i[2] for i in new}))
        )
        partial.replace(seen)
    found = [(when, number, line) for when, number, _, line in new]
    return [json.dumps(line, ensure_ascii=False) for _, _, line in found]


def reviewed(store: Store, project: str | None) -> list[tuple[str, int, str, dict]]:
    """The user's git review records kept through track review-store."""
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
    found = []
    spans = review_spans(store)
    for event in store.db.execute(query + " ORDER BY e.id", args):
        payload = json.loads(event["payload"])
        rec = payload.get("record", {})
        if rec.get("type") == "approval" and rec.get("path"):
            continue  # a file's verdict marks progress; the commit's decides
        inside = any(
            repo == payload.get("repo") and start < event["id"] < end
            for repo, start, end in spans
        )
        if inside and rec.get("type") == "approval":
            continue  # a git review's close says what its verdicts did
        # Comments go out as the user leaves them, review open or not, so
        # the agent can answer while the user is still reading.
        line = {
            "type": "review",
            "project": event["project"] or "",
            "ticket": event["slug"] if event["item_kind"] == "ticket" else "",
            "repo": payload.get("repo", ""),
            "record": rec,
        }
        found.append((event["at"], 0, f"review|{event['id']}", line))
    return found


def review_spans(store: Store) -> list[tuple[str, int, float]]:
    """Each git review session's repository and event ids, open to close
    (or on, while it is open)."""
    spans: dict[int, tuple[str, int, float]] = {}
    for event in store.db.execute(
        "SELECT id, kind, payload FROM events WHERE kind IN"
        " ('review_opened', 'review_closed') ORDER BY id"
    ):
        payload = json.loads(event["payload"])
        if event["kind"] == "review_opened":
            spans[event["id"]] = (payload.get("repo", ""), event["id"], float("inf"))
        elif (start := payload.get("opened")) in spans:
            spans[start] = (*spans[start][:2], event["id"])
    return list(spans.values())


def reviews_closed(store: Store, project: str | None) -> list[tuple]:
    """A git review closed: what it left, comments in one bundle, and
    whether the item moved."""
    query = (
        "SELECT e.id, e.at, e.payload, i.project, i.slug, i.kind AS item_kind"
        " FROM events e LEFT JOIN items i ON i.id = e.item"
        " WHERE e.kind = 'review_closed' AND e.key IS NULL"
    )
    args: tuple[str, ...] = ()
    if project:
        query += " AND i.project = ?"
        args = (project,)
    found = []
    for event in store.db.execute(query + " ORDER BY e.id", args):
        payload = json.loads(event["payload"])
        ticket = event["slug"] if event["item_kind"] == "ticket" else ""
        where = f"{event['project']}/{ticket}" if ticket else event["project"] or ""
        line = {
            "type": "review_closed",
            "project": event["project"] or "",
            "ticket": ticket,
            "where": where or payload.get("repo", ""),
            "repo": payload.get("repo", ""),
            "range": payload.get("range", ""),
            "outcome": payload.get("outcome", ""),
            "said": payload.get("said", ""),
            "comments": payload.get("comments", []),
            "changes_asked": payload.get("changes_asked", []),
            "at": event["at"],
        }
        found.append((event["at"], 0, f"review_closed|{event['id']}", line))
    return found


def moved(store: Store, since: str, project: str | None) -> list[tuple]:
    """The user's own state moves on items (the live view, a review's
    approval), so an agent never asks for what the user already did."""
    query = (
        "SELECT e.id, e.at, e.payload, i.project, i.slug, i.kind AS item_kind"
        " FROM events e JOIN items i ON i.id = e.item WHERE e.kind = 'status'"
        " AND e.actor = 'user' AND e.key IS NULL AND e.at >= ?"
    )
    args: tuple[str, ...] = (since,)
    if project:
        query += " AND i.project = ?"
        args += (project,)
    found = []
    for event in store.db.execute(query + " ORDER BY e.id", args):
        payload = json.loads(event["payload"])
        ticket = event["slug"] if event["item_kind"] == "ticket" else ""
        line = {
            "type": "state",
            "project": event["project"],
            "ticket": ticket,
            "where": f"{event['project']}/{ticket}" if ticket else event["project"],
            "from": payload.get("from", ""),
            "to": payload.get("to", ""),
            "from_reason": payload.get("from_reason", ""),
            "to_reason": payload.get("to_reason", ""),
            "by": "user",
            "at": event["at"],
        }
        found.append((event["at"], 0, f"state|{event['id']}", line))
    return found


def handed(store: Store, since: str, project: str | None) -> list[tuple]:
    """Projects handed from one agent to another: the new owner hears it
    with the project's news, the previous one is told it left them."""
    query = (
        "SELECT e.id, e.at, e.actor, e.payload, i.slug FROM events e"
        " JOIN items i ON i.id = e.item WHERE e.kind = 'owner' AND e.at >= ?"
    )
    args: tuple[str, ...] = (since,)
    if project:
        query += " AND i.slug = ?"
        args += (project,)
    found = []
    for event in store.db.execute(query + " ORDER BY e.id", args):
        payload = json.loads(event["payload"])
        line = {
            "type": "owner",
            "project": event["slug"],
            "projects": [event["slug"], *payload.get("under", [])],
            "from": payload.get("from", ""),
            "to": payload.get("to", ""),
            "by": event["actor"],
            "at": event["at"],
        }
        found.append((event["at"], 0, f"owner|{event['id']}", line))
    return found


def observed(store: Store, since: str, project: str | None) -> list[tuple]:
    """Forge facts sync and react saw on remote items: merged, closed,
    pipeline, conflicts, approvals."""
    from . import remote as rem

    links = None
    found = []
    for event in store.db.execute(
        "SELECT e.id, e.at, e.payload, e.item FROM events e WHERE"
        " e.kind = 'observe' AND e.key IS NULL AND e.at >= ? ORDER BY e.id",
        (since,),
    ):
        changed = {
            name: change
            for name, change in json.loads(event["payload"]).get("changed", {}).items()
            if name in FORGE_FACTS
        }
        row = store.item(event["item"])
        if not changed or row is None or not rem.is_remote(row):
            continue
        links = links or rem.graph(store)
        projects = messages.item_projects(store, row, links)
        if project and project not in projects:
            continue
        line = {
            "type": "forge",
            "project": "",
            "projects": projects,
            "ticket": row["ext_key"],
            "where": messages.where(row),
            "repos": messages.item_repos(store, row, links),
            "changed": changed,
            "at": event["at"],
        }
        found.append((event["at"], 0, f"forge|{event['id']}", line))
    return found


def session_file(session: str) -> Path:
    name = re.sub(r"[^A-Za-z0-9_-]", "", session)
    if not name:
        raise ValueError("a session id is letters, digits, - and _")
    return paths.home() / "inbox" / f"{name}.seen"


@contextlib.contextmanager
def delivery_lock(session: str, wait: bool = True) -> Iterator[bool]:
    """The session's delivery lock, which the prompt hook, the tool hook and
    the waiter take, so a wake never lands on a turn that has started.
    Without wait it yields False at once when another holds it."""
    path = session_file(session).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def clean_stale(directory: Path, now: float) -> None:
    for pattern in ("*.seen", "*.lock", "*.wait", "*.doing", "*.sent"):
        for path in directory.glob(pattern):
            try:
                if now - path.stat().st_mtime > STALE_SECONDS:
                    path.unlink()
            except OSError:
                pass


def repo_here(cwd: str) -> str | None:
    try:
        common = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
            timeout=2,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    path = Path(common).resolve()
    return str(path.parent if path.name == ".git" else path)


def word(state: str, reason: str | None) -> str:
    return f"{state}·{reason}" if reason else state


def review_line(data: dict) -> str:
    """One git review record the user just left: a comment, a reply or a
    commit's verdict."""
    rec = data.get("record") or {}
    where = (
        f"{data['project']}/{data['ticket']}"
        if data.get("ticket")
        else (data.get("project") or data.get("repo", ""))
    )
    if rec.get("type") == "approval":
        verdict = rec.get("verdict") or rec.get("status") or "approved"
        title = rec.get("commit_title") or rec.get("commit", "")
        return f"the user marked {title} in {where} {verdict} in git review"
    at = rec.get("path", "")
    if rec.get("line"):
        at += f":{rec['line']}"
    on = f" on {rec['commit_title']}" if rec.get("commit_title") else ""
    to = f" (reply to #{rec['reply_to']})" if rec.get("reply_to") else ""
    return (
        f"the user commented in git review of {where}, #{rec.get('id')}{on}"
        f" {at}{to}: {rec.get('text', '')}\n"
        "  answer it now with track_review_reply (never resolve); the user"
        " is still reviewing and reads your reply live"
    )


def describe(data: dict) -> tuple[str, int]:
    """A line as an agent's context shows it, and how long it may be."""
    kind = data.get("type")
    if kind == "item_message":
        return messages.prompt_line(data), MESSAGE_LIMIT
    if kind == "state" and data.get("current"):
        title = f" ({data['title']})" if data.get("title") else ""
        now = word(data["to"], data.get("to_reason"))
        return f"{data['where']} is {now}: it waits on you{title}", RECORD_LIMIT
    if kind == "state":
        was = word(data["from"], data.get("from_reason"))
        now = word(data["to"], data.get("to_reason"))
        said = f"the user moved {data['where']} from {was} to {now}"
        return said, RECORD_LIMIT
    if kind == "review_closed":
        head = f"the user closed git review of {data['where']} ({data['range']})"
        then = {
            "reply": "it is agent·reply: answer the comments, fix what they ask",
            "land": "it is agent·land: land it",
        }.get(data.get("outcome", ""), "nothing moved")
        said = f"{head}: {data.get('said', '')}; {then}"
        ids = [f"#{c.get('id')}" for c in data.get("comments", [])]
        if ids:
            said += f"; its comments {', '.join(ids)} came to you as they were left"
        return said, MESSAGE_LIMIT
    if kind == "review":
        return review_line(data), MESSAGE_LIMIT
    if kind == "owner":
        names = ", ".join(data.get("projects") or [data.get("project", "")])
        to = data.get("to") or "the user"
        was = data.get("from") or "the user"
        return f"{names} moved from {was} to {to}; its news goes to {to}", RECORD_LIMIT
    if kind == "forge":
        facts = "; ".join(
            f"{name} {json.dumps(change[0])} → {json.dumps(change[1])}"
            for name, change in data.get("changed", {}).items()
        )
        return f"{data['where']}: {facts}", RECORD_LIMIT
    return json.dumps(data, ensure_ascii=False), RECORD_LIMIT


NEWS = "News since this session last looked (track inbox):"
MORE = 80  # room kept for the line saying more is coming


def entries(lines: list[str], head: str) -> list[str]:
    """The lines as context shows them, as many as fit under the cap."""
    out: list[str] = []
    size = len(head) + MORE
    for line in lines:
        said, limit = describe(json.loads(line))
        entry = "\n" + said[:limit]
        if size + len(entry) > CONTEXT_LIMIT:
            break
        out.append(entry)
        size += len(entry)
    return out


def context(lines: list[str], text: str = NEWS, left: int = 0) -> str:
    """The lines under the head; left counts lines unseen kept unread
    because they did not fit."""
    shown = entries(lines, text)
    text += "".join(shown)
    left += len(lines) - len(shown)
    if left:
        text += f"\n({left} more, still unread: they come next)"
    return text


FIRST_LOOK = "Waiting on this session's agent (track inbox, first look):"


class Cut:
    """unseen's fits for context under a head, remembering whether all of
    the lines fitted: while some wait, the gate must not close."""

    def __init__(self, head: str) -> None:
        self.head = head
        self.left = 0

    def __call__(self, lines: list[str]) -> int:
        n = len(entries(lines, self.head))
        self.left = len(lines) - n
        return n


def settled(store: Store, row: sqlite3.Row, seen: Path) -> sqlite3.Row:
    """The session's row once its earlier deliveries are settled: lines a
    Claude session never received are unread again (track.receipts)."""
    from . import receipts, sessions

    if row["harness"] != "claude":
        return row
    if receipts.check(seen, str(row["transcript"] or "")):
        receipts.forget(store, row["id"])
        return sessions.get(store, row["id"]) or row
    return row


def delivery(
    store: Store, row: sqlite3.Row, seen: Path, head: str
) -> tuple[list[str], str]:
    """news() with a receipt: its lines and the head that tags them."""
    from . import receipts

    row = settled(store, row, seen)
    before = seen.read_bytes()
    lines, left = news(store, row, seen)
    if not lines:
        return [], ""
    mark = receipts.tag()
    if row["harness"] == "claude":
        receipts.note(seen, before, mark)
    return lines, context(lines, receipts.tagged(head, mark), left)


def first_look(store: Store, row: sqlite3.Row, seen: Path) -> tuple[list[str], int]:
    """A new session's look: everything there so far is marked seen, but
    messages still waiting on an agent and items in its scope whose state
    waits on it print."""
    from . import sessions

    found = sessions.scope(store, row)
    top = sessions.newest(store)
    cut = Cut(FIRST_LOOK)
    lines = unseen(store, seen, keep=found.keep, mark_only=True, fits=cut)
    if not cut.left:
        sessions.looked(store, row["id"], top)
    lines += [
        json.dumps(line, ensure_ascii=False) for line in sessions.pending(store, found)
    ]
    seen.parent.mkdir(parents=True, exist_ok=True)
    seen.touch(exist_ok=True)
    return lines, cut.left


def news(store: Store, row: sqlite3.Row, seen: Path) -> tuple[list[str], int]:
    """What is unread in the session's scope, and how many more lines wait
    because they did not fit. The gate: when no event was written since
    the session last looked, one query and nothing more; while lines wait
    it stays open."""
    from . import sessions

    top = sessions.newest(store)
    if row["last_event"] >= top:
        return [], 0
    found = sessions.scope(store, row)
    cut = Cut(NEWS)
    lines = unseen(store, seen, keep=found.keep, since=row["started"], fits=cut)
    if not cut.left:
        sessions.looked(store, row["id"], top)
    return lines, cut.left


def output(event: str, text: str) -> str:
    data = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}
    return json.dumps(data, ensure_ascii=False)


def payload_of(stdin: str) -> dict:
    payload = json.loads(stdin or "{}")
    return payload if isinstance(payload, dict) else {}


def hook(store: Store, stdin: str, event: str = "UserPromptSubmit") -> str:
    """A session's hook: its news as additional context, or "". The
    session's first look (SessionStart, or the first prompt without one)
    marks what is there as seen and prints what waits on it; SessionStart
    prints nothing else. PostToolUse is bus.news."""
    from . import sessions

    payload = payload_of(stdin)
    session = str(payload.get("session_id") or "")
    if not re.sub(r"[^A-Za-z0-9_-]", "", session):
        return ""
    seen = session_file(session)
    with delivery_lock(session):
        working = event != "SessionStart"
        doing = sessions.doing_of(payload) if working else ""
        row = sessions.register(
            store, payload, status="working" if working else "idle", doing=doing
        )
        if doing:
            sessions.moved(session)
        if row is None:
            return ""
        if not seen.exists():
            lines, left = first_look(store, row, seen)
            text = context(lines, FIRST_LOOK, left) if lines else ""
        elif event == "SessionStart":
            return ""
        else:
            lines, text = delivery(store, row, seen, NEWS)
    clean_stale(seen.parent, time.time())
    return output(event, text) if lines else ""


def ended(store: Store, stdin: str) -> None:
    """SessionEnd: the session is over; its waiter stops."""
    from . import sessions

    session = str(payload_of(stdin).get("session_id") or "")
    if session:
        sessions.set_status(store, session, "ended")


def main(argv: list[str] | None = None, store: Store | None = None) -> None:
    store = store or Store()
    parser = argparse.ArgumentParser(
        prog="track inbox",
        description="Print decisions answered, replies the user wrote, "
        "messages the user landed on items and "
        "the user's code review (git review through track) "
        "since the seen file's time as JSON lines, and move the seen file on. "
        "Without the file, all of them print. With --session, the seen file "
        "is the session's own, and a registered session also gets the user's "
        "state moves and forge facts in its scope; with no ID it is a hook "
        "(the hook's JSON on stdin, the session's news as context; --event "
        "names the hook). A session's first look only marks what is there as "
        "seen, but for what waits on its agent.",
    )
    parser.add_argument("seen", type=Path, nargs="?", help="the seen file")
    parser.add_argument("--project", help="only this project")
    parser.add_argument(
        "--session", nargs="?", const="", metavar="ID", help="one agent session"
    )
    parser.add_argument(
        "--event",
        default="UserPromptSubmit",
        choices=("UserPromptSubmit", "SessionStart", "SessionEnd"),
        help="the hook running it (with --session and no ID)",
    )
    a = parser.parse_args(argv)
    try:
        if a.session == "":
            stdin = sys.stdin.read()
            if a.event == "SessionEnd":
                ended(store, stdin)
            elif out := hook(store, stdin, a.event):
                print(out)
            return
        if a.session is not None:
            from . import sessions

            seen = session_file(a.session)
            first = not seen.exists()
            row = sessions.get(store, a.session)
            keep = sessions.scope(store, row).keep if row is not None else None
            since = row["started"] if row is not None else None
            for line in unseen(store, seen, a.project, keep, first, since):
                print(line)
            seen.parent.mkdir(parents=True, exist_ok=True)
            seen.touch(exist_ok=True)
            return
        if a.seen is None:
            parser.error("give a seen file or --session")
        for line in unseen(store, a.seen, a.project):
            print(line)
    except (ValueError, OSError) as error:
        print(f"track inbox: {error}", file=sys.stderr)
        sys.exit(1)
