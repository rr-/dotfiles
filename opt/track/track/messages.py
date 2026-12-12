"""Messages the user lands on an item for an agent to pick up.

The user writes one from the live view (c on an item) or with `track
message KEY`: it opens a thread of kind "message" on the item, local or
remote. While the user wrote last, the ball is an agent's (blue). The
next agent session whose folder belongs to the item gets the message in
its prompt (`track inbox --session`); it answers in the same thread with
track_review_reply (ref m12), which hands the item back to its usual ball.
With no such session the message waits; nothing is started for it.

Which sessions an item belongs to:
- a local item: sessions in its project, as `track --here` resolves it
  (the folder is one of the project's repos, or inside one);
- a remote item: sessions in a git repository, clone or worktree, one of
  whose remotes points at the item's forge repository (taken from its URL,
  and from the URLs of change requests linked to it), and sessions in the
  project of a local ticket linked to it. Remotes match on host and path;
  a remote whose host is an ssh alias (no dot in it) matches on path only.
"""

from __future__ import annotations

import datetime
import json
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import remote as rem
from .decisions import message_text
from .model import TrackError
from .store import Store, now

KIND = "message"
REF = re.compile(r"m[1-9][0-9]*")
SUMMARY = 160


def forge_repo(url: str) -> str:
    """host/owner/repo of a forge URL or git remote, lowercased; or ""."""
    url = url.strip()
    if not url:
        return ""
    scp = re.fullmatch(r"(?:[^@/]+@)?([^:/]+):(?!//)(.+)", url)
    if scp and "://" not in url:
        host, path = scp.group(1), scp.group(2)
    else:
        parsed = urlparse(url)
        host, path = parsed.hostname or "", parsed.path
    path = path.split("/-/", 1)[0]  # GitLab: group/repo/-/merge_requests/12
    parts = [p for p in path.strip("/").split("/") if p]
    if host.endswith("github.com") and len(parts) > 2:
        parts = parts[:2]  # owner/repo/pull/2
    path = "/".join(parts).removesuffix(".git")
    return f"{host.lower()}/{path.lower()}" if host and path else ""


def same_repo(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    host_a, _, path_a = a.partition("/")
    host_b, _, path_b = b.partition("/")
    alias = "." not in host_a or "." not in host_b
    return alias and path_a == path_b


def git_remotes(cwd: str) -> set[str]:
    """The forge repositories the cwd's git remotes point at."""
    try:
        out = subprocess.run(
            ["git", "config", "--get-regexp", r"^remote\..*\.url$"],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return set()
    found = {
        forge_repo(line.split(None, 1)[1]) for line in out.splitlines() if " " in line
    }
    return found - {""}


def item_repos(
    store: Store, row: sqlite3.Row, links: rem.Graph | None = None
) -> list[str]:
    """A remote item's forge repositories: its own, and its linked MRs'."""
    if not rem.is_remote(row):
        return []
    links = links or rem.graph(store)
    found = {forge_repo(str(rem.remote_of(row).get("url") or ""))}
    for other in links.of(row["id"]):
        linked = store.item(other)
        if linked is not None and rem.is_remote(linked) and linked["kind"] == "mr":
            found.add(forge_repo(str(rem.remote_of(linked).get("url") or "")))
    return sorted(found - {""})


def item_projects(
    store: Store, row: sqlite3.Row, links: rem.Graph | None = None
) -> list[str]:
    """The local projects an item belongs to: its own, or its linked tickets'."""
    if not rem.is_remote(row):
        return [row["project"]]
    links = links or rem.graph(store)
    found = set()
    for other in links.of(row["id"]):
        linked = store.item(other)
        if linked is not None and not rem.is_remote(linked):
            found.add(linked["project"])
    return sorted(found)


def where(row: sqlite3.Row) -> str:
    """How a line names the item: opentouhou-cases#2, or project/ticket."""
    if rem.is_remote(row):
        return rem.label(row)
    return (
        f"{row['project']}/{row['slug']}" if row["kind"] == "ticket" else row["project"]
    )


def item_for(store: Store, project: str, ticket: str) -> sqlite3.Row:
    """The item a live-view line or a key names."""
    if project.startswith("@"):
        return rem.need(store, ticket, project)
    if project:
        return store.item(store.item_id(project, ticket))
    return rem.resolve_item(store, ticket)


def post(store: Store, item: int, text: str, author: str = "user") -> str:
    """Opens a message thread on the item; returns its ref."""
    text = message_text(text)
    at = now()
    with store.atomic():
        cursor = store.db.execute(
            "INSERT INTO threads (kind, item, question, status, created)"
            " VALUES (?, ?, ?, 'open', ?)",
            (KIND, item, " ".join(text.split())[:SUMMARY], at),
        )
        ref = f"m{cursor.lastrowid}"
        store.db.execute(
            "UPDATE threads SET ref = ? WHERE id = ?", (ref, cursor.lastrowid)
        )
        add(store, cursor.lastrowid or 0, item, ref, author, text, at)
    return ref


def add(
    store: Store, thread: int, item: int, ref: str, author: str, text: str, at: str
) -> None:
    store.db.execute(
        "INSERT INTO messages (thread, author, text, at) VALUES (?, ?, ?, ?)",
        (thread, author, text, at),
    )
    store.event(
        item, "message", {"thread": ref, "author": author, "text": text}, actor=author
    )


def find(store: Store, ref: str) -> sqlite3.Row | None:
    if not REF.fullmatch(ref.strip()):
        return None
    return store.db.execute(
        "SELECT * FROM threads WHERE kind = ? AND ref = ?", (KIND, ref.strip())
    ).fetchone()


def reply(store: Store, ref: str, text: str, author: str = "agent") -> dict[str, Any]:
    """Adds a message to the thread; an agent's hands the item back."""
    thread = find(store, ref)
    if thread is None:
        raise TrackError(f"no message thread {ref!r}")
    text = message_text(text)
    at = now()
    with store.atomic():
        add(store, thread["id"], thread["item"], thread["ref"], author, text, at)
    return {"ref": thread["ref"], "author": author, "text": text, "created": at}


def threads(store: Store, item: int | None = None) -> list[dict[str, Any]]:
    """Message threads, oldest first, each with its messages."""
    query = "SELECT * FROM threads WHERE kind = ? AND status = 'open'"
    args: list[Any] = [KIND]
    if item is not None:
        query += " AND item = ?"
        args.append(item)
    out = []
    for t in store.db.execute(query + " ORDER BY id", args).fetchall():
        said = [
            {"author": m["author"], "text": m["text"], "created": m["at"]}
            for m in store.db.execute(
                "SELECT * FROM messages WHERE thread = ? ORDER BY at, id", (t["id"],)
            )
        ]
        out.append(
            {
                "ref": t["ref"],
                "item": t["item"],
                "messages": said,
                "waiting": bool(said) and said[-1]["author"] == "user",
            }
        )
    return out


def waiting(store: Store) -> dict[int, dict[str, Any]]:
    """Items with a message on an agent: the oldest such thread of each."""
    found: dict[int, dict[str, Any]] = {}
    for t in threads(store):
        if t["waiting"]:
            found.setdefault(t["item"], t)
    return found


USER_AUTHORS = ("me", "user")  # git review writes "me"


def unread(store: Store) -> dict[int, tuple[int, str]]:
    """Items with code review replies the user has not seen: open threads
    whose newest message is an agent's that git review never drew on the
    user's screen (it marks a comment `seen` once shown; opening the
    review is not reading it, and a resolved thread is dealt with, as is
    every reply before a close that approved every commit, or before a
    close whose page did not hold the thread's commit: a thread on a
    commit dropped or renamed on the branch has no page to be seen on). Each
    item: how many, and the newest's time, local and naive like every
    other state's since (git review writes UTC)."""
    signed: dict[int, str] = {}  # the last close with every commit approved
    for item, at in store.db.execute(
        "SELECT item, MAX(at) FROM events WHERE kind = 'review_closed'"
        " AND json_extract(payload, '$.outcome') = 'land' GROUP BY item"
    ):
        local = datetime.datetime.fromisoformat(at)
        signed[item] = local.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    shown: dict[int, tuple[str, set[str]]] = {}  # the last close's commits
    for item, at, verdicts in store.db.execute(
        "SELECT e.item, e.at, json_extract(e.payload, '$.verdicts') FROM events e"
        " WHERE e.id IN (SELECT MAX(id) FROM events WHERE kind = 'review_closed'"
        " GROUP BY item)"
    ):
        titles = {
            str(v.get("title") or "")
            for v in json.loads(verdicts or "[]")
            if isinstance(v, dict)
        }
        if titles:
            local = datetime.datetime.fromisoformat(at)
            utc = local.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            shown[item] = (utc, titles)
    found: dict[int, tuple[int, str]] = {}
    for item, author, at, record, root in store.db.execute(
        "SELECT t.item, m.author, m.at, m.record, t.record FROM threads t"
        " JOIN messages m ON m.thread = t.id"
        " WHERE t.kind = 'code' AND t.status = 'open' AND t.item IS NOT NULL"
        " AND m.id = ("
        "  SELECT n.id FROM messages n WHERE n.thread = t.id"
        "  ORDER BY n.at DESC, n.id DESC LIMIT 1)"
    ):
        if author in USER_AUTHORS or json.loads(record or "{}").get("seen"):
            continue
        if at <= signed.get(item, ""):
            continue  # approved after it: a thread on a dropped commit
        closed, titles = shown.get(item, ("", set()))
        title = str(json.loads(root or "{}").get("commit_title") or "")
        if title and at <= closed and title not in titles:
            continue  # its commit was not on the page: renamed or dropped
        count, newest = found.get(item, (0, ""))
        found[item] = (count + 1, max(newest, local_time(at)))
    return found


def local_time(at: str) -> str:
    """git review's UTC time (…Z) as track keeps times: local, naive."""
    try:
        moment = datetime.datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return at
    if moment.tzinfo is None:
        return at
    return moment.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")


def lines(store: Store) -> list[tuple[str, int, str, dict]]:
    """Inbox lines: every message the user wrote on an item."""
    links = rem.graph(store)
    out = []
    for t in threads(store):
        row = store.item(t["item"])
        if row is None:
            continue
        remote = rem.is_remote(row)
        for m in t["messages"]:
            if m["author"] != "user":
                continue
            line = {
                "type": "item_message",
                "ref": t["ref"],
                "project": "" if remote else row["project"],
                "projects": item_projects(store, row, links),
                "ticket": row["ext_key"] if remote else row["slug"],
                "where": where(row),
                "repos": item_repos(store, row, links),
                "text": m["text"],
                "created": m["created"],
                "waiting": t["waiting"],
            }
            out.append(
                (m["created"], 0, f"item_message|{t['ref']}|{m['created']}", line)
            )
    return out


def prompt_line(line: dict[str, Any]) -> str:
    """An item message as an agent's prompt shows it."""
    return (
        f"message on {line['where']}: {json.dumps(line['text'], ensure_ascii=False)}"
        f" (answer with track_review_reply ref={line['ref']})"
    )


def panel(store: Store, item: int) -> str:
    """The item's message threads as Markdown for the side panel, or ""."""
    found = threads(store, item)
    if not found:
        return ""
    out = ["## Messages", ""]
    for t in found:
        state = "waits on an agent" if t["waiting"] else "answered"
        out.append(f"{t['ref']} ({state})")
        for m in t["messages"]:
            who = "you" if m["author"] == "user" else m["author"]
            body = m["text"].replace("\n", "\n  ")
            out.append(f"- {m['created'][:16].replace('T', ' ')} {who}: {body}")
        out.append("")
    return "\n".join(out).rstrip()


def compose(store: Store, item: int, editor: str) -> str | None:
    """Asks for a message in the editor; None when left empty."""
    import tempfile

    row = store.item(item)
    head = [
        f"# Message on {where(row)}: an agent in its repository gets it.",
        "# Lines starting with # are dropped; an empty message sends nothing.",
    ]
    for t in threads(store, item):
        for m in t["messages"]:
            head.append(f"# {t['ref']} {m['author']}: {' '.join(m['text'].split())}")
    with tempfile.TemporaryDirectory(prefix="track-") as folder:
        path = Path(folder) / "message.md"
        path.write_text("\n" + "\n".join(head) + "\n")
        subprocess.run([editor, str(path)])
        text = "\n".join(
            line for line in path.read_text().splitlines() if not line.startswith("#")
        ).strip()
    return text or None
