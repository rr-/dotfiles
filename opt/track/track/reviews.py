"""git review's records kept in track, and git review run on an item.

git review knows nothing of track: it keeps its records behind whatever
command `git config review.store` names (see `git review --help`). Here is
that command, `track review-store <op> <context>`, and `track review`,
which runs git review with it configured.

A root comment is a thread of kind "code": its anchor is {repo, branch,
commit_title (or unit), path, side, line_text, before, after, hunk, line},
its question the comment's text, its record the root record, merged with
later updates. A reply is a message carrying its record. A verdict (an
approval record) is a review_verdict event. Every record kept is one event
(review_comment, review_reply, review_update or review_verdict) whose
payload holds the repository and the record, so the events alone replay
the review; git review prune is a review_prune event.

A record belongs to the item its branch belongs to (as --here resolves a
branch: a branch link from a handoff, the slug as the branch's last part,
a title opening with it). One on a branch no item claims is kept with no
item, under its repository: git review shows it all the same, it moves no
state, and it joins the item once a review of that branch finds one.

The repository is the folder holding the common .git (the .git folder
itself for a bare one), so every worktree shares one review.

git review <range> opens and closes through the store too: open is a
review_opened event {pid, range} on the branch's item, close a
review_closed with the comments made since in one bundle and each
commit's verdict by git review's own rule. Comments and verdicts move
nothing until the close; it sends the item back to its agent
(agent·reply) for any comment or change asked, lands it (agent·land)
when every commit is approved and no worker is on it, and otherwise
only records what was approved. A git review that died without closing
is closed by the next sync or react from git review list --json. sync
also makes track the review store of the repositories [reviews] adopt
names. Only a track store hears open and close: a repository that keeps
review.jsonl moves no state on close (track review uses track's store).
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shlex
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import changes, messages, paths
from .here import branch as current_branch
from .here import ticket_for_branch
from .model import TrackError, Word
from .store import Store, now

EVENT_KINDS = (
    "review_comment",
    "review_reply",
    "review_update",
    "review_verdict",
    "review_prune",
)
BIN = Path(__file__).resolve().parents[1] / "bin" / "track"


def stamp_file(db: Path) -> Path:
    """Touched on every write to the database's review, for git review to
    watch: the database's own files change on reads too."""
    return db.with_name(db.name + ".review")


def repo_of(git_dir: str) -> str:
    common = Path(git_dir).resolve()
    return str(common.parent if common.name == ".git" else common)


@dataclass(frozen=True)
class Context:
    repo: str
    worktree: str
    branch: str  # "" for a tree review

    @classmethod
    def parse(cls, text: str) -> Context:
        data = json.loads(text)
        if not isinstance(data, dict) or not data.get("git_dir"):
            raise TrackError("review-store: the context names no git_dir")
        repo = repo_of(data["git_dir"])
        return cls(repo, data.get("worktree") or repo, data.get("branch") or "")


def item_for(store: Store, worktree: str, branch: str) -> int | None:
    """The item a branch of the repository at worktree belongs to, in
    any project that lists the repository."""
    name = branch or current_branch(worktree)
    for project in store.projects_here(worktree):
        ticket = ticket_for_branch(store, project, name)
        if ticket:
            return store.item_id(project, ticket)
    return None


def touch(store: Store) -> None:
    stamp_file(store.path).touch()


# Writing


def anchor(repo: str, rec: dict) -> dict:
    keys = ("branch", "commit_title", "unit", "path", "side", "line_text")
    keys += ("before", "after", "hunk", "line")
    return {"repo": repo, **{k: rec[k] for k in keys if k in rec}}


def find_thread(store: Store, repo: str, ref: str) -> sqlite3.Row | None:
    return store.db.execute(
        "SELECT * FROM threads WHERE kind = 'code' AND repo = ? AND ref = ?",
        (repo, ref),
    ).fetchone()


def find_message(store: Store, repo: str, ref: str) -> sqlite3.Row | None:
    return store.db.execute(
        "SELECT m.*, t.item AS item FROM messages m JOIN threads t ON t.id = m.thread"
        " WHERE t.kind = 'code' AND t.repo = ? AND m.ref = ?",
        (repo, ref),
    ).fetchone()


def actor_of(rec: dict) -> str:
    author = str(rec.get("author", "me"))
    return "user" if author == "me" else author


def append(
    store: Store,
    ctx: Context,
    rec: dict,
    item: int | None = None,
    key: str | None = None,
    guess: bool = True,
) -> bool:
    """Keeps one record; with an import key seen before, keeps nothing.
    guess lets a verdict, which names no branch, take the context's (or
    else the worktree's) branch's item."""
    if not isinstance(rec, dict):
        raise TrackError("review-store: a record is a JSON object")
    with store.atomic():
        if (
            key
            and store.db.execute(
                "SELECT 1 FROM events WHERE key = ?", (key,)
            ).fetchone()
        ):
            return False
        if item is None and rec.get("branch"):
            item = item_for(store, ctx.worktree, str(rec["branch"]))
        if item is None and guess and rec.get("type") == "approval":
            item = item_for(store, ctx.worktree, ctx.branch)
        if item is not None and ctx.branch:
            adopt(store, ctx.repo, ctx.branch, item)
        payload = {"repo": ctx.repo, "record": rec}
        if rec.get("type") == "approval":
            kind = "review_verdict"
        elif isinstance(rec.get("id"), str):
            kind, item = put_comment(store, ctx, rec, item)
        else:
            raise TrackError("review-store: a record has an id or is an approval")
        store.event(item, kind, payload, key=key, actor=actor_of(rec))
    touch(store)
    return True


def put_comment(
    store: Store, ctx: Context, rec: dict, item: int | None
) -> tuple[str, int | None]:
    """Writes a comment or an update to one; gives its event kind and item."""
    ref = rec["id"]
    if (thread := find_thread(store, ctx.repo, ref)) is not None:
        merged = json.loads(thread["record"]) | rec
        store.db.execute(
            "UPDATE threads SET record = ?, question = ?, status = ?, anchor = ?"
            " WHERE id = ?",
            (
                json.dumps(merged, ensure_ascii=False),
                str(merged.get("text", "")),
                str(merged.get("status", "open")),
                json.dumps(anchor(ctx.repo, merged), ensure_ascii=False),
                thread["id"],
            ),
        )
        return "review_update", thread["item"]
    if (message := find_message(store, ctx.repo, ref)) is not None:
        merged = json.loads(message["record"]) | rec
        store.db.execute(
            "UPDATE messages SET record = ?, text = ? WHERE id = ?",
            (
                json.dumps(merged, ensure_ascii=False),
                str(merged.get("text", "")),
                message["id"],
            ),
        )
        return "review_update", message["item"]
    parent = rec.get("reply_to")
    root = None
    if isinstance(parent, str):
        root = find_thread(store, ctx.repo, parent)
        if root is None and (up := find_message(store, ctx.repo, parent)):
            root = store.db.execute(
                "SELECT * FROM threads WHERE id = ?", (up["thread"],)
            ).fetchone()
    record = json.dumps(rec, ensure_ascii=False)
    if root is not None:
        store.db.execute(
            "INSERT INTO messages (thread, author, text, at, ref, record)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                root["id"],
                str(rec.get("author", "")),
                str(rec.get("text", "")),
                str(rec.get("created", "")) or now(),
                ref,
                record,
            ),
        )
        return "review_reply", root["item"]
    # A root, or a reply whose thread is gone, which git review shows as one.
    store.db.execute(
        "INSERT INTO threads (kind, item, repo, ref, record, anchor, question,"
        " status, created) VALUES ('code', ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            item,
            ctx.repo,
            ref,
            record,
            json.dumps(anchor(ctx.repo, rec), ensure_ascii=False),
            str(rec.get("text", "")),
            str(rec.get("status", "open")),
            str(rec.get("created", "")) or now(),
        ),
    )
    return "review_comment", item


def adopt(store: Store, repo: str, branch: str, item: int) -> None:
    """Item-less threads of a branch join the item it now belongs to."""
    store.db.execute(
        "UPDATE threads SET item = ? WHERE kind = 'code' AND repo = ? AND item IS"
        " NULL AND json_extract(anchor, '$.branch') = ?",
        (item, repo, branch),
    )


def drop(store: Store, ctx: Context, ids: list[str], titles: list[str]) -> None:
    """Forgets the threads and verdicts of commits that landed."""
    with store.atomic():
        for ref in ids:
            store.db.execute(
                "UPDATE threads SET status = 'pruned', ref = ref || '~' || id"
                " WHERE kind = 'code' AND repo = ? AND ref = ?",
                (ctx.repo, ref),
            )
            store.db.execute(
                "UPDATE messages SET ref = ref || '~' || id WHERE ref = ? AND thread"
                " IN (SELECT id FROM threads WHERE kind = 'code' AND repo = ?)",
                (ref, ctx.repo),
            )
        store.event(
            None, "review_prune", {"repo": ctx.repo, "ids": ids, "titles": titles}
        )
    touch(store)


# Reading


def records(store: Store, repo: str) -> list[dict]:
    """The repository's records, replaying as git review's file would."""
    out: list[dict] = []
    threads = store.db.execute(
        "SELECT id, record FROM threads WHERE kind = 'code' AND repo = ? AND"
        " status != 'pruned' ORDER BY created, id",
        (repo,),
    ).fetchall()
    for thread in threads:
        out.append(json.loads(thread["record"]))
        for m in store.db.execute(
            "SELECT record FROM messages WHERE thread = ? AND record IS NOT NULL"
            " ORDER BY at, id",
            (thread["id"],),
        ):
            out.append(json.loads(m["record"]))
    verdicts: list[dict] = []
    for event in store.db.execute(
        "SELECT kind, payload FROM events WHERE kind IN ('review_verdict',"
        " 'review_prune') AND json_extract(payload, '$.repo') = ? ORDER BY id",
        (repo,),
    ):
        payload = json.loads(event["payload"])
        if event["kind"] == "review_verdict":
            verdicts.append(payload["record"])
        else:
            gone = set(payload.get("titles", []))
            verdicts = [v for v in verdicts if v.get("commit_title") not in gone]
    return out + verdicts


def code_threads(
    store: Store, repo: str | None = None, status: str | None = "open"
) -> list[dict[str, Any]]:
    """Code review threads with their replies, for agents answering them."""
    query = "SELECT * FROM threads WHERE kind = 'code' AND status != 'pruned'"
    args: list[str] = []
    if repo:
        query += " AND repo = ?"
        args.append(repo)
    if status:
        query += " AND status = ?"
        args.append(status)
    out = []
    for t in store.db.execute(query + " ORDER BY created, id", args).fetchall():
        rec = json.loads(t["record"] or "{}")
        replies = [
            {"ref": m["ref"], "author": m["author"], "text": m["text"], "at": m["at"]}
            for m in store.db.execute(
                "SELECT * FROM messages WHERE thread = ? ORDER BY at, id", (t["id"],)
            )
        ]
        where = {
            k: rec[k]
            for k in ("branch", "commit_title", "path", "line_text")
            if k in rec
        }
        out.append(
            {
                "ref": t["ref"],
                "repo": t["repo"],
                "item": t["item"],
                "status": t["status"],
                "author": rec.get("author", "me"),
                "text": t["question"],
                **where,
                "replies": replies,
            }
        )
    return out


def reply(
    store: Store, ref: str, text: str, repo: str | None = None, author: str = "claude"
) -> dict[str, Any]:
    """Appends a reply to a code review thread (or to a reply in one), as
    git review would; it never resolves the thread. A message thread's ref
    (m12, a message the user landed on an item) takes the reply instead."""
    if not text.strip():
        raise TrackError("the reply's text must not be empty")
    if messages.find(store, ref) is not None:
        return messages.reply(store, ref, text, "agent")
    query = (
        "SELECT t.repo FROM threads t WHERE t.kind = 'code' AND t.ref = ?"
        " UNION SELECT t.repo FROM messages m JOIN threads t ON t.id = m.thread"
        " WHERE t.kind = 'code' AND m.ref = ?"
    )
    repos = sorted({r[0] for r in store.db.execute(query, (ref, ref))})
    if repo:
        repo = str(Path(repo).expanduser().resolve())
        repos = [r for r in repos if r == repo]
    if not repos:
        raise TrackError(f"no code review thread {ref!r}")
    if len(repos) > 1:
        raise TrackError(f"{ref!r} names threads in {', '.join(repos)}; pass repo")
    rec = {
        "id": secrets.token_hex(3),
        "author": author,
        "text": text,
        "created": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "reply_to": ref,
    }
    append(store, Context(repos[0], repos[0], ""), rec)
    return {"repo": repos[0], **rec}


def version(store: Store, repo: str) -> str:
    found = store.db.execute(
        f"SELECT COUNT(*), MAX(id) FROM events WHERE kind IN"
        f" ({','.join('?' * len(EVENT_KINDS))}) AND json_extract(payload, '$.repo') = ?",
        (*EVENT_KINDS, repo),
    ).fetchone()
    return f"{found[0]}:{found[1] or 0}"


def store_main(argv: list[str], store: Store | None = None) -> None:
    """track review-store OP CONTEXT: git review's store protocol."""
    if len(argv) != 2:
        raise TrackError(
            "usage: track review-store"
            " load|append|version|drop|watch|open|close CONTEXT"
        )
    op, ctx = argv[0], Context.parse(argv[1])
    if op == "watch":
        print(stamp_file(store.path if store else paths.db()))
        return
    store = store or Store()
    if op == "load":
        for rec in records(store, ctx.repo):
            print(json.dumps(rec, ensure_ascii=False))
    elif op == "version":
        print(version(store, ctx.repo))
    elif op == "append":
        for line in sys.stdin.read().splitlines():
            if line.strip():
                append(store, ctx, json.loads(line))
    elif op == "drop":
        body = json.loads(sys.stdin.read() or "{}")
        drop(store, ctx, list(body.get("ids", [])), list(body.get("titles", [])))
    elif op in ("open", "close"):
        info = json.loads(sys.stdin.read() or "{}")
        if not isinstance(info, dict):
            raise TrackError(f"review-store {op}: a JSON object on stdin")
        if op == "open":
            opened(store, ctx, info)
        elif said := closed(store, ctx, info):
            print(said, file=sys.stderr)
    else:
        raise TrackError(f"review-store: no operation {op}")


# After a review


def item_repo(store: Store, item: int) -> list[str]:
    row = store.item(item)
    return [os.path.expanduser(r) for r in store.repos(row["project"])]


# Opening and closing a review

# A review's comments and verdicts move nothing while it is open; its
# close does, by the rules below (DESIGN.md §10). Covered is git
# review's own word: every commit approved at its diff as it is now.
BUNDLED = ("id", "text", "path", "line", "line_text", "commit_title", "reply_to")


def by_range(store: Store, projects: str | list[str], rng: str) -> int | None:
    """The leaf ticket whose latest review handoff names this range: the
    one under review, whatever ticket the branch's name matches. projects
    are those that list the repository: one repository can serve several."""
    names = [projects] if isinstance(projects, str) else list(projects)
    if not rng or not names:
        return None
    found = store.db.execute(
        "SELECT e.item FROM events e JOIN items i ON i.id = e.item"
        " WHERE e.kind = 'handoff' AND json_extract(e.payload, '$.range') = ?"
        f" AND i.project IN ({','.join('?' * len(names))})"
        " AND i.kind = 'ticket' AND i.deleted IS NULL"
        " AND NOT EXISTS (SELECT 1 FROM items c WHERE c.parent = i.id"
        "  AND c.deleted IS NULL)"
        " ORDER BY e.id DESC LIMIT 1",
        (rng, *names),
    ).fetchone()
    return found["item"] if found else None


def opened(store: Store, ctx: Context, info: dict) -> None:
    """git review <range> started: review_opened on the ticket handed off
    for review with that range, else on the branch's item."""
    rng = str(info.get("range") or "")
    item = by_range(store, store.projects_here(ctx.worktree), rng)
    if item is None and ctx.branch:
        item = item_for(store, ctx.worktree, ctx.branch)
    payload = {
        "repo": ctx.repo,
        "worktree": ctx.worktree,
        "branch": ctx.branch,
        "pid": info.get("pid"),
        "started": started_at(info.get("pid")),
        "range": str(info.get("range") or ""),
    }
    with store.atomic():
        store.event(item, "review_opened", payload, actor="user")
    touch(store)


def still_open(store: Store) -> list[sqlite3.Row]:
    """The reviews opened and not closed, oldest first."""
    return store.db.execute(
        "SELECT * FROM events o WHERE o.kind = 'review_opened' AND NOT EXISTS"
        " (SELECT 1 FROM events c WHERE c.kind = 'review_closed'"
        " AND json_extract(c.payload, '$.opened') = o.id) ORDER BY o.id"
    ).fetchall()


def closed(store: Store, ctx: Context, info: dict) -> str:
    """git review quit: closes the review it opened, by its pid."""
    for row in reversed(still_open(store)):
        payload = json.loads(row["payload"])
        if payload.get("repo") == ctx.repo and payload.get("pid") == info.get("pid"):
            return close(store, row, info)
    return ""


def started_at(pid: object) -> str:
    """The process's start time in clock ticks since boot, from /proc; ""
    when it cannot be read."""
    if not isinstance(pid, int) or pid <= 0:
        return ""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return ""
    return stat[stat.rindex(")") + 2 :].split()[19]


def alive(pid: object, started: str = "") -> bool:
    """Whether the process still runs, and is the one that opened the
    review: a pid used again has another start time."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return not started or started_at(pid) in ("", started)


def reap(store: Store, lister: Any = None) -> list[str]:
    """Closes the reviews whose git review died without closing, from what
    git review list --json says of their range now."""
    said = []
    for row in still_open(store):
        payload = json.loads(row["payload"])
        if alive(payload.get("pid"), str(payload.get("started") or "")):
            continue
        status = (lister or list_status)(
            store, payload.get("worktree") or payload["repo"], payload["range"]
        )
        said.append(close(store, row, status or {}))
    return [s for s in said if s]


def being_worked(store: Store, item: int, word: str, reason: str) -> bool:
    """A worker still on the item: it is agent·work or agent·reply with a
    session on it (or a ticket under it) alive, or such a session is
    in the middle of a turn."""
    sessions = store.db.execute(
        "SELECT s.status FROM sessions s JOIN items i ON i.id = s.item"
        " WHERE s.status != 'ended' AND (i.id = ? OR i.parent = ?)",
        (item, item),
    ).fetchall()
    if any(s["status"] == "working" for s in sessions):
        return True
    return bool(sessions) and (word, reason) in (
        (Word.AGENT, "work"),
        (Word.AGENT, "reply"),
    )


def plural(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def close(store: Store, opened_row: sqlite3.Row, status: dict) -> str:
    """Records review_closed and moves the item for what the review left:
    comments or changes asked go back to the agent; covered lands it,
    unless a worker is still on it; else nothing moves."""
    op = json.loads(opened_row["payload"])
    repo, item = op["repo"], opened_row["item"]
    bundle = []
    for event in store.db.execute(
        "SELECT payload FROM events WHERE id > ? AND actor = 'user' AND kind IN"
        " ('review_comment', 'review_reply') AND json_extract(payload, '$.repo') = ?"
        " ORDER BY id",
        (opened_row["id"], repo),
    ):
        rec = json.loads(event["payload"]).get("record", {})
        bundle.append({k: rec[k] for k in BUNDLED if rec.get(k) is not None})
    commits = [c for c in status.get("commits") or [] if isinstance(c, dict)]
    verdicts = [{"title": c.get("title"), "verdict": c.get("verdict")} for c in commits]
    asked = [v["title"] for v in verdicts if v["verdict"] == "changes requested"]
    approved = [v["title"] for v in verdicts if v["verdict"] == "approved"]
    covered = bool(status.get("covered")) and bool(commits)
    row = store.item(item) if item is not None else None
    if (
        row is not None
        and store.db.execute(
            "SELECT 1 FROM items WHERE parent = ? AND deleted IS NULL", (item,)
        ).fetchone()
    ):
        # A group's state comes from its leaves: the review moves the leaf
        # handed off with its range, or nothing.
        item = by_range(store, row["project"], op.get("range", ""))
        row = store.item(item) if item is not None else None
    local = row is not None and row["kind"] == "ticket" and row["source"] == "local"
    ticket = row["slug"] if local else ""
    plan = store.load(row["project"]) if ticket else None
    leaf = plan.row(ticket) if plan else {}
    word, reason = str(leaf.get("status", "")), str(leaf.get("reason", ""))
    outcome, move = "", None
    if bundle or asked:
        why = ", ".join(
            filter(
                None,
                [
                    bundle and plural(len(bundle), "comment"),
                    asked and f"changes asked on {len(asked)}",
                ],
            )
        )
        outcome, said, move = "reply", why, ("agent", "reply", why)
    elif covered and not being_worked(store, item, word, reason):
        said = f"{plural(len(approved), 'commit')} approved"
        outcome, move = "land", ("agent", "land", said)
    elif covered:
        n = plural(len(approved), "commit")
        outcome, said = "approved", f"{n} approved; not landing while you work"
    else:
        left = [v["title"] for v in verdicts if v["verdict"] != "approved"]
        said = f"{len(approved)} of {len(verdicts)} commits approved"
        if left:
            said += "; not yet: " + "; ".join(str(t) for t in left)
    if word in (Word.DONE, Word.NONE) or (word, reason) == (Word.AGENT, "merging"):
        move = None  # past review: the event says what was said
    payload = {
        "repo": repo,
        "range": op.get("range", ""),
        "opened": opened_row["id"],
        "pid": op.get("pid"),
        "comments": bundle,
        "changes_asked": asked,
        "verdicts": verdicts,
        "covered": covered,
        "outcome": outcome,
        "said": said,
    }
    actor = store.actor
    with store.atomic():
        if store.db.execute(
            "SELECT 1 FROM events WHERE kind = 'review_closed'"
            " AND json_extract(payload, '$.opened') = ?",
            (opened_row["id"],),
        ).fetchone():
            # Another closer (the quit and a reap) got there first.
            return ""
        if move and plan is not None:
            # The review moved it, not a hand on the state: the news is the
            # review_closed line, not a state line besides.
            store.actor = "review"
            try:
                changes.set_status(store, plan, ticket, *move)
            finally:
                store.actor = actor
        where = item if item is not None else opened_row["item"]
        store.event(where, "review_closed", payload, actor="user")
        if ticket:
            store.append_note(
                row["project"], ticket, "review", f"review closed: {said}"
            )
            store.commit(
                f"{row['project']}: {ticket} review closed, {outcome or 'no move'}"
            )
    touch(store)
    return f"{ticket or repo}: {said}"


def list_status(store: Store, worktree: str, rng: str) -> dict | None:
    """git review list --json on the range, with track as its store; None
    when git review cannot say."""
    env = {**os.environ, "TRACK_DB": str(store.path)}
    env.pop("GIT_REVIEW_STORE", None)
    args = ["git", "-c", f"review.store={store_command()}", "review", "list"]
    try:
        proc = subprocess.run(
            [*args, "--json", rng],
            cwd=worktree,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        data = json.loads(proc.stdout) if proc.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return data if isinstance(data, dict) and "commits" in data else None


def review_status(
    store: Store,
    project: str,
    ticket: str,
    rng: str,
    branch: str,
    lister: Any = None,
) -> dict | None:
    """What git review says of the range a review handoff names, in the
    project's repository that has it; None when it cannot say."""
    try:
        item = store.item_id(project, ticket)
        head = branch.strip() or rng.rpartition("..")[2] or "HEAD"
        for repo in item_repo(store, item):
            if (
                not Path(repo).is_dir()
                or git(repo, "rev-parse", "--verify", "-q", head) is None
            ):
                continue
            worktree = (branch and worktree_with(repo, branch)) or repo
            return (lister or list_status)(store, worktree, rng.strip() or head)
    except (TrackError, KeyError, sqlite3.Error):
        return None
    return None


def enlist(store: Store, cfg: Any) -> list[str]:
    """Makes track the review store of the repositories a project lists
    that the config adopts ([reviews] adopt), after bringing each one's
    review.jsonl over once, so git review and gdp from a shell keep their
    records here too. A repository with a review.store already (track's,
    or one set by hand) is left as it is; one not adopted keeps its file."""
    command = f"{shlex.quote(str(BIN))} review-store"
    said, seen = [], set()
    for name in store.projects():
        for repo in map(os.path.expanduser, store.repos(name)):
            if repo in seen or not Path(repo).is_dir() or not cfg.adopts(repo):
                continue
            seen.add(repo)
            if git(repo, "rev-parse", "--git-common-dir") is None:
                continue
            if git(repo, "config", "--get", "review.store"):
                continue
            added, _, _ = import_repo(store, repo)
            if git(repo, "config", "--local", "review.store", command) is not None:
                said.append(f"{repo}: track keeps its review ({added} imported)")
    return said


def tend(store: Store, cfg: Any) -> list[str]:
    """What sync does for reviews: closes the dead ones, enlists repos."""
    return reap(store) + enlist(store, cfg)


# Running git review on an item


@dataclass(frozen=True)
class Target:
    project: str
    ticket: str
    worktree: str
    range: str


def git(cwd: str, *args: str) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", cwd, *args], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def last_review_handoff(store: Store, item: int) -> dict[str, Any]:
    for event in reversed(store.events(item, ("handoff",))):
        payload = json.loads(event["payload"])
        if payload.get("next") == "review":
            return payload
    return {}


def worktree_with(repo: str, branch: str) -> str | None:
    """The worktree of repo with branch checked out."""
    out = git(repo, "worktree", "list", "--porcelain") or ""
    path = None
    for line in out.splitlines():
        if line.startswith("worktree "):
            path = line.removeprefix("worktree ")
        elif line == f"branch refs/heads/{branch}" and path:
            return path
    return None


def target_for(store: Store, project: str, ticket: str) -> Target:
    """Where and what to review for an item: the range its last review
    handoff named, else its linked branch, in the repo that has it."""
    item = store.item_id(project, ticket)
    handoff = last_review_handoff(store, item)
    rng, branch = handoff.get("range", ""), handoff.get("branch", "")
    if not branch:
        linked = store.db.execute(
            "SELECT other FROM links WHERE item = ? AND via = 'branch'"
            " ORDER BY created DESC",
            (item,),
        ).fetchone()
        branch = linked[0] if linked else ""
    if not rng and not branch:
        raise TrackError(
            f"{ticket}: nothing to review; hand off with next=review and a range "
            "or branch, or give the range"
        )
    head = branch or rng.rpartition("..")[2] or "HEAD"
    for repo in item_repo(store, item):
        if (
            not Path(repo).is_dir()
            or git(repo, "rev-parse", "--verify", "-q", head) is None
        ):
            continue
        worktree = (branch and worktree_with(repo, branch)) or repo
        return Target(project, ticket, worktree, rng or branch)
    raise TrackError(f"{ticket}: no repo of {project} has {head}")


def store_command() -> str:
    return shlex.join([sys.executable, str(BIN), "review-store"])


def launch(
    store: Store,
    target: Target,
    run: Any = subprocess.run,
) -> str:
    """Runs git review on the target with track as its store; its close
    moves the state. Says what the close said."""
    since = store.db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
    args = ["git", "-c", f"review.store={store_command()}", "review"]
    env = {**os.environ, "TRACK_DB": str(store.path)}
    env.pop("GIT_REVIEW_STORE", None)
    run([*args, target.range], cwd=target.worktree, env=env, check=False)
    reap(store)
    found = store.db.execute(
        "SELECT payload FROM events WHERE kind = 'review_closed' AND id > ?"
        " AND item = ? ORDER BY id DESC LIMIT 1",
        (since, store.item_id(target.project, target.ticket)),
    ).fetchone()
    if found is None:
        return f"{target.ticket}: reviewed, nothing new"
    return f"{target.ticket}: {json.loads(found['payload'])['said']}"


def resolve_target(store: Store, arg: str | None, cwd: str) -> Target:
    """An item (project/ticket, or a ticket of the folder's project) or a
    range in the folder's repository, whose item is the folder's."""
    from . import config
    from .here import resolve

    if arg and "/" in arg and not arg.startswith(("/", ".")):
        project, _, ticket = arg.partition("/")
        if project in store.projects():
            return target_for(store, project, ticket)
    here = resolve(store, config.load(), cwd)
    project = here.project or store.project_here(cwd)
    if project and arg and arg in {r["slug"] for r in store.ticket_rows(project)}:
        return target_for(store, project, arg)
    if not project:
        raise TrackError(f"{cwd} is in no project's repos")
    ticket = here.ticket
    if arg:
        if not ticket:
            name = arg.rpartition("..")[2]
            ticket = ticket_for_branch(store, project, name)
        if not ticket:
            raise TrackError(f"{arg}: no item of {project} it belongs to")
        root = git(cwd, "rev-parse", "--show-toplevel") or cwd
        return Target(project, ticket, root, arg)
    if not ticket:
        raise TrackError(f"this branch ({here.branch}) is no item of {project}")
    return target_for(store, project, ticket)


def review_main(argv: list[str], store: Store | None = None) -> None:
    import argparse

    parser = argparse.ArgumentParser(
        prog="track review",
        description="Run git review on an item, with track keeping its "
        "comments and verdicts; then comments send the item back to the agent "
        "and approving every commit lands it.",
    )
    parser.add_argument(
        "target",
        nargs="?",
        help="project/ticket, a ticket of this folder's project, or a range "
        "(default: this branch's item and its last review handoff)",
    )
    a = parser.parse_args(argv)
    store = store or Store()
    target = resolve_target(store, a.target, os.getcwd())
    print(launch(store, target))


# Bringing review.jsonl files over


def import_main(argv: list[str]) -> None:
    import argparse

    parser = argparse.ArgumentParser(
        prog="track import-reviews",
        description="Bring repositories' .git/review.jsonl records into track. "
        "A rerun adds nothing. The files stay as they are.",
    )
    parser.add_argument("repos", nargs="+", help="repositories (any worktree)")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="import into a copy of the database and say what would come over",
    )
    a = parser.parse_args(argv)
    if not a.dry_run:
        store = Store()
        try:
            import_all(store, a.repos)
        finally:
            store.close()
        return
    # A dry run imports into a copy, never touching (or making) the database.
    with tempfile.TemporaryDirectory(prefix="track-import-") as scratch:
        copy = Path(scratch) / "copy.sqlite"
        if paths.db().exists():
            source = sqlite3.connect(f"file:{paths.db()}?mode=ro", uri=True)
            target = sqlite3.connect(copy)
            source.backup(target)
            target.close()
            source.close()
        store = Store(copy)
        try:
            import_all(store, a.repos)
        finally:
            store.close()
    print("dry run: nothing was written")


def import_all(store: Store, repos: list[str]) -> None:
    for repo in repos:
        added, seen, bad = import_repo(store, repo)
        print(f"{repo}: {added} records imported, {seen} already there, {bad} bad")


def import_repo(store: Store, repo: str) -> tuple[int, int, int]:
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common is None:
        raise TrackError(f"{repo}: not a git repository")
    path = Path(common) / "review.jsonl"
    if not path.exists():
        return 0, 0, 0
    top = git(repo, "rev-parse", "--show-toplevel") or repo
    ctx = Context(repo_of(common), top, "")
    added = seen = bad = 0
    counts: dict[str, int] = {}
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        digest = hashlib.sha1(line.encode()).hexdigest()
        counts[digest] = counts.get(digest, 0) + 1
        try:
            rec = json.loads(line)
            key = f"review:{ctx.repo}:{digest}:{counts[digest]}"
            done = append(store, ctx, rec, key=key, guess=False)
        except (ValueError, TrackError):
            bad += 1
            continue
        added, seen = (added + 1, seen) if done else (added, seen + 1)
    return added, seen, bad
