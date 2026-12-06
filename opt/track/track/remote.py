"""Remote items: tickets and change requests, a read-only cache of a remote.

Sync writes each one as an item whose source is its connector and whose
project is "@" and the connector's name, so plans never meet them. The
remote stays the source of truth: track never edits a remote field. What
happens around an item is events: discover and observe (what sync saw
change), bury, unbury and resurface, link and unlink, notes, nudges, tasks
and an agent addressing it.

Links join a change request to its ticket. Sync finds them by keys: the
tracker key regex of the identity's ticket connectors in the branch, the
title or the description; a local ticket's slug as the branch's last part;
and URLs the remote links itself (a Linear attachment). The user or an
agent adds or removes one by hand (track link, track_link); a removed
one stays removed whatever sync finds.

Burying hides an item until something about it changes remotely: the bury
event keeps its fingerprint, and the sync that sees another records which
fields changed in a resurface event.
"""

from __future__ import annotations

import datetime
import json
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .config import Config, Connector
from .connectors import RemoteItem
from .model import TrackError
from .store import Store, now

DEFAULT_KEYS = r"[A-Z][A-Z0-9]{1,9}-\d+"
FINGERPRINT = {
    "mr": (
        "state",
        "head_sha",
        "pipeline",
        "approvals",
        "approved",
        "threads_open",
        "threads_on_me",
        "notes",
        "conflicts",
        "merge_queued",
        "reviewers",
    ),
    "ticket": ("status", "status_type", "assignee"),
}
AUTO_VIA = ("key", "slug", "remote")
DEFAULT_BRANCHES = ("main", "master", "develop", "trunk")
DONE_TYPES = ("completed", "canceled", "cancelled", "duplicate")
ADDRESSING_TTL = datetime.timedelta(minutes=30)
HISTORY = (
    "nudged",
    "nudge_cleared",
    "addressing_started",
    "addressing_ended",
    "task_flagged",
    "task_resolved",
    "bury",
    "unbury",
    "resurface",
    "agent_working",
    "agent_idle",
)


def project_of(connector: str) -> str:
    return f"@{connector}"


def is_remote(row: sqlite3.Row) -> bool:
    return row["kind"] in ("ticket", "mr") and row["source"] != "local"


def remote_of(row: sqlite3.Row) -> dict[str, Any]:
    return json.loads(row["remote"] or "{}")


def fingerprint(kind: str, remote: dict[str, Any]) -> dict[str, Any]:
    return {f: remote.get(f) for f in FINGERPRINT.get(kind, ())}


def label(row: sqlite3.Row) -> str:
    return remote_of(row).get("ref") or row["ext_key"]


# Finding


def rows(store: Store, identity: str | None = None) -> list[sqlite3.Row]:
    query = (
        "SELECT * FROM items WHERE kind IN ('ticket', 'mr') AND source != 'local'"
        " AND deleted IS NULL"
    )
    args: tuple[str, ...] = ()
    if identity:
        query += " AND identity = ?"
        args = (identity,)
    return store.db.execute(query + " ORDER BY id", args).fetchall()


def by_key(store: Store, source: str, ext_key: str) -> sqlite3.Row | None:
    return store.db.execute(
        "SELECT * FROM items WHERE source = ? AND ext_key = ? AND deleted IS NULL"
        " AND kind IN ('ticket', 'mr')",
        (source, ext_key),
    ).fetchone()


def clean_url(url: str) -> str:
    return url.split("#", 1)[0].rstrip("/")


def find(store: Store, key: str, source: str = "") -> sqlite3.Row | None:
    """The remote item a key names: its key (ENT-4391, group/repo!12), the
    ref a line shows (repo!12), a short !12 or #12 when only one has it,
    dashgpt's mr:PROJECT:IID, or its URL. source, a connector's name (a
    row's @project), picks among items two connectors both have."""
    key = key.strip()
    base = (
        "SELECT * FROM items WHERE kind IN ('ticket', 'mr') AND source != 'local'"
        " AND deleted IS NULL AND "
    )
    if source:
        found = store.db.execute(
            base + "source = ? AND ext_key = ?", (source.lstrip("@"), key)
        ).fetchone()
        if found is not None:
            return found
    for clause, value in (
        ("ext_key = ?", key),
        ("json_extract(remote, '$.ref') = ?", key),
        ("json_extract(remote, '$.legacy') = ?", key),
        ("rtrim(json_extract(remote, '$.url'), '/') = ?", clean_url(key)),
    ):
        found = store.db.execute(base + clause, (value,)).fetchall()
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise TrackError(f"{key} names {len(found)} items; give the full key")
    if key[:1] in "!#" and key[1:].isdigit():
        found = store.db.execute(base + "ext_key LIKE ?", (f"%{key}",)).fetchall()
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            names = ", ".join(r["ext_key"] for r in found[:4])
            raise TrackError(f"{key} is ambiguous: {names}")
    return None


def need(store: Store, key: str, source: str = "") -> sqlite3.Row:
    found = find(store, key, source)
    if found is None:
        raise TrackError(f"no remote item {key}; a sync may not have seen it yet")
    return found


def resolve_item(store: Store, key: str) -> sqlite3.Row:
    """A remote item by key, or a local ticket as project/ticket."""
    project, _, ticket = key.partition("/")
    if ticket and project in store.projects():
        return store.item(store.item_id(project, ticket))
    return need(store, key)


# Writing what sync saw


def write(
    store: Store, cfg: Config, connector: Connector, found: RemoteItem
) -> tuple[int, str]:
    """Keeps one remote item in its own transaction; says new, changed,
    resurfaced or same."""
    remote = found.remote
    with store.atomic():
        at = store.tx_at or now()
        row = by_key(store, connector.name, found.ext_key)
        what = "same"
        if row is None:
            cursor = store.db.execute(
                "INSERT INTO items (identity, kind, source, ext_key, project, slug,"
                " title, state, remote, synced_at, created, updated) VALUES"
                " (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    connector.identity,
                    found.kind,
                    connector.name,
                    found.ext_key,
                    project_of(connector.name),
                    found.ext_key,
                    found.title,
                    found.state,
                    json.dumps(remote, ensure_ascii=False),
                    at,
                    at,
                    at,
                ),
            )
            item = cursor.lastrowid or 0
            store.event(
                item, "discover", {"state": found.state, "title": found.title}, at=at
            )
            what = "new"
        else:
            item = row["id"]
            old = remote_of(row)
            changed = {
                f: [old.get(f), remote.get(f)]
                for f in FINGERPRINT[found.kind]
                if old.get(f) != remote.get(f)
            }
            if row["state"] != found.state:
                changed["state"] = [row["state"], found.state]
            if row["title"] != found.title:
                changed["title"] = [row["title"], found.title]
            store.db.execute(
                "UPDATE items SET title = ?, state = ?, remote = ?, synced_at = ?,"
                " identity = ?"
                + (", updated = ?" if changed else "")
                + " WHERE id = ?",
                (
                    found.title,
                    found.state,
                    json.dumps(remote, ensure_ascii=False),
                    at,
                    connector.identity,
                    *((at,) if changed else ()),
                    item,
                ),
            )
            if changed:
                store.event(item, "observe", {"changed": changed}, at=at)
                what = "changed"
            grave = burial(store, item)
            if grave is not None:
                now_print = fingerprint(found.kind, remote)
                then = grave.get("fingerprint", {})
                moved = sorted(f for f in now_print if then.get(f) != now_print[f])
                if moved:
                    store.event(
                        item,
                        "resurface",
                        {
                            "changed": {f: [then.get(f), now_print[f]] for f in moved},
                            "bury": grave.get("event"),
                        },
                        at=at,
                    )
                    what = "resurfaced"
        relink(store, cfg, item, connector, found)
    return item, what


def key_pattern(cfg: Config, identity: str) -> re.Pattern[str]:
    """The tracker keys of the identity's ticket connectors, as one regex."""
    patterns = [
        str(c.options.get("keys") or DEFAULT_KEYS)
        for c in cfg.connectors.values()
        if c.identity == identity and c.kind in ("linear", "jira")
    ] or [DEFAULT_KEYS]
    return re.compile("|".join(f"(?:{p})" for p in dict.fromkeys(patterns)))


def extract_keys(
    pattern: re.Pattern[str], branch: str, title: str, body: str
) -> list[str]:
    """The ticket keys an MR is about: its branch names its own ticket, so
    the branch's keys win; else the title's; else the first of the
    description, which often cites other tickets too."""
    if branch:
        found = [m.group(0).upper() for m in pattern.finditer(branch.upper())]
        if found:
            return list(dict.fromkeys(found))
    found = [m.group(0) for m in pattern.finditer(title)]
    if found:
        return list(dict.fromkeys(found))
    first = pattern.search(body or "")
    return [first.group(0)] if first else []


def local_slugs(store: Store, identity: str, branch: str, title: str) -> list[str]:
    """Local tickets of the identity an MR's branch or title names:
    project/slug in either, the slug as the branch's last part, or a title
    opening with "slug:"."""
    found: list[str] = []
    tail = branch.rsplit("/", 1)[-1] if branch else ""
    for project in store.projects(identity):
        for row in store.ticket_rows(project):
            slug = row["slug"]
            full = f"{project}/{slug}"
            if (
                full in branch
                or full in title
                or (tail and tail == slug)
                or title.startswith(f"{slug}:")
            ):
                found.append(full)
    return found


def by_branch(store: Store, identity: str, branch: str, found: RemoteItem) -> list[str]:
    """Local tickets of the identity whose branch an MR comes from: the
    branch track_handoff stored, or one here.ticket_for_branch finds. A
    branch the MR merges into, or a default one, names no ticket."""
    from .here import ticket_for_branch

    target = str(found.mr.get("target_branch") or "")
    if not branch or branch in (target, *DEFAULT_BRANCHES):
        return []
    out = []
    for project in store.projects(identity):
        if slug := ticket_for_branch(store, project, branch):
            out.append(f"{project}/{slug}")
    return out


def relink(
    store: Store, cfg: Config, item: int, connector: Connector, found: RemoteItem
) -> None:
    """Replaces what sync linked for an item; hand links stay."""
    store.db.execute(
        f"DELETE FROM links WHERE item = ? AND via IN ({','.join('?' * len(AUTO_VIA))})",
        (item, *AUTO_VIA),
    )
    targets: list[tuple[str, str]] = []
    for link in found.links:
        if link.startswith(("http://", "https://")):
            targets.append((f"url:{clean_url(link)}", "remote"))
        else:
            targets.append((f"key:{link}", "remote"))
    if found.kind == "mr":
        branch = str(found.mr.get("source_branch") or "")
        pattern = key_pattern(cfg, connector.identity)
        for key in extract_keys(pattern, branch, found.title, found.body):
            targets.append((f"key:{key}", "key"))
        named = local_slugs(store, connector.identity, branch, found.title)
        for full in named + by_branch(store, connector.identity, branch, found):
            targets.append((f"local:{full}", "slug"))
            if branch:
                project, _, slug = full.partition("/")
                # The local ticket then knows its branch: track review finds it.
                store.link(store.item_id(project, slug), branch, "branch")
    for other, via in targets:
        store.link(item, other, via)


# Links


def refs(row: sqlite3.Row) -> list[str]:
    """What a link may name this item by."""
    if is_remote(row):
        out = [f"key:{row['ext_key']}"]
        url = remote_of(row).get("url")
        if url:
            out.append(f"url:{clean_url(url)}")
        return out
    return [f"local:{row['project']}/{row['slug']}", f"item:{row['id']}"]


@dataclass
class Graph:
    """Every link, undirected, between items that exist."""

    pairs: dict[int, set[int]]
    manual: set[frozenset[int]] = field(default_factory=set)  # made by hand

    def of(self, item: int) -> set[int]:
        return self.pairs.get(item, set())

    def by_hand(self, a: int, b: int) -> bool:
        return frozenset((a, b)) in self.manual


def graph(store: Store) -> Graph:
    index: dict[str, int] = {}
    for row in store.db.execute(
        "SELECT * FROM items WHERE deleted IS NULL AND kind IN ('ticket', 'mr')"
    ):
        for ref in refs(row):
            index.setdefault(ref, row["id"])
    pairs: dict[int, set[int]] = {}
    unlinked: set[tuple[int, int]] = set()
    found: list[tuple[int, int]] = []
    manual: set[frozenset[int]] = set()
    for link in store.db.execute(
        "SELECT item, other, via FROM links WHERE via != 'branch'"
    ):
        other = index.get(link["other"])
        if other is None or other == link["item"]:
            continue
        pair = (link["item"], other)
        if link["via"] == "unlinked":
            unlinked |= {pair, pair[::-1]}
        else:
            found.append(pair)
            if link["via"] == "manual":
                manual.add(frozenset(pair))
    for a, b in found:
        if (a, b) in unlinked:
            continue
        pairs.setdefault(a, set()).add(b)
        pairs.setdefault(b, set()).add(a)
    return Graph(pairs, manual)


def link(store: Store, a: str, b: str) -> str:
    """Links two items by hand: remote keys, or local project/ticket; b
    may be any URL (links.attach)."""
    if b.startswith(("http://", "https://")) and find(store, b) is None:
        from . import links

        return links.attach(store, a, b)
    with store.atomic():
        one, two = resolve_item(store, a), resolve_item(store, b)
        if one["id"] == two["id"]:
            raise TrackError("an item links to others, not itself")
        mine, theirs = refs(one), refs(two)
        store.db.execute(
            "DELETE FROM links WHERE via = 'unlinked' AND ((item = ? AND other IN"
            f" ({','.join('?' * len(theirs))})) OR (item = ? AND other IN"
            f" ({','.join('?' * len(mine))})))",
            (one["id"], *theirs, two["id"], *mine),
        )
        store.link(one["id"], theirs[0], "manual")
        store.event(one["id"], "link", {"with": theirs[0]})
    return f"linked {a} and {b}"


def unlink(store: Store, a: str, b: str) -> str:
    """Removes a link, and keeps sync from finding it again."""
    if b.startswith(("http://", "https://")) and find(store, b) is None:
        from . import links

        return links.detach(store, a, b)
    with store.atomic():
        one, two = resolve_item(store, a), resolve_item(store, b)
        mine, theirs = refs(one), refs(two)
        store.db.execute(
            "DELETE FROM links WHERE via = 'manual' AND ((item = ? AND other IN"
            f" ({','.join('?' * len(theirs))})) OR (item = ? AND other IN"
            f" ({','.join('?' * len(mine))})))",
            (one["id"], *theirs, two["id"], *mine),
        )
        store.link(one["id"], theirs[0], "unlinked")
        store.event(one["id"], "unlink", {"with": theirs[0]})
    return f"unlinked {a} and {b}"


# Burying


def burial(store: Store, item: int) -> dict[str, Any] | None:
    """The bury event that hides the item, or None when it shows."""
    found = store.db.execute(
        "SELECT id, kind, payload FROM events WHERE item = ? AND kind IN"
        " ('bury', 'unbury', 'resurface') ORDER BY id DESC LIMIT 1",
        (item,),
    ).fetchone()
    if found is None or found["kind"] != "bury":
        return None
    return {**json.loads(found["payload"]), "event": found["id"]}


def buried(store: Store) -> set[int]:
    """Every item a bury event hides, in one query."""
    return {
        r["item"]
        for r in store.db.execute(
            "SELECT e.item, e.kind FROM events e JOIN (SELECT item, max(id) AS id"
            " FROM events WHERE kind IN ('bury', 'unbury', 'resurface')"
            " GROUP BY item) last ON e.id = last.id"
        )
        if r["kind"] == "bury"
    }


def name_of(row: sqlite3.Row) -> str:
    return label(row) if is_remote(row) else f"{row['project']}/{row['slug']}"


def bury(store: Store, key: str, reason: str = "") -> str:
    """Hides an item and its finished children from every view: a remote
    one until it changes remotely, a finished local ticket until unburied.
    Nothing is deleted."""
    with store.atomic():
        row = resolve_item(store, key)
        if not is_remote(row):
            if row["state"] not in ("done", "none"):
                raise TrackError(f"{name_of(row)} is not finished; only those bury")
            store.event(row["id"], "bury", {"state": row["state"], "reason": reason})
            return f"buried {name_of(row)} and its finished children"
        remote = remote_of(row)
        store.event(
            row["id"],
            "bury",
            {
                "fingerprint": fingerprint(row["kind"], remote),
                "state": row["state"],
                "reason": reason,
            },
        )
    return f"buried {label(row)}: hidden until it changes remotely"


def unbury(store: Store, key: str) -> str:
    with store.atomic():
        row = resolve_item(store, key)
        if burial(store, row["id"]) is None:
            return f"{name_of(row)} is not buried"
        store.event(row["id"], "unbury")
    return f"unburied {name_of(row)}"


# History


def history(store: Store, items: Iterable[int] | None = None) -> dict[int, list[dict]]:
    """The events the ball reads, per item, oldest first."""
    query = (
        f"SELECT id, item, kind, at, actor, payload FROM events WHERE kind IN"
        f" ({','.join('?' * len(HISTORY))})"
    )
    args: list[Any] = list(HISTORY)
    if items is not None:
        wanted = list(items)
        if not wanted:
            return {}
        query += f" AND item IN ({','.join('?' * len(wanted))})"
        args += wanted
    out: dict[int, list[dict]] = {}
    for e in store.db.execute(query + " ORDER BY at, id", args):
        entry = {"id": e["id"], "kind": e["kind"], "at": e["at"], "actor": e["actor"]}
        entry.update(json.loads(e["payload"]))
        out.setdefault(e["item"], []).append(entry)
    return out


def open_nudges(events: Iterable[dict]) -> dict[str, str]:
    """Whom the user waits on, each with when they were asked."""
    waiting: dict[str, str] = {}
    for e in events:
        who = e.get("waiting_for")
        if e["kind"] == "nudged" and who:
            waiting[who] = e["at"]
        elif e["kind"] == "nudge_cleared" and who:
            waiting.pop(who, None)
    return waiting


def open_tasks(events: Iterable[dict]) -> dict[str, dict]:
    """Flagged tasks not yet resolved; a resolved task id stays resolved."""
    events = list(events)
    resolved = {e.get("task_id") for e in events if e["kind"] == "task_resolved"} - {
        None
    }
    tasks: dict[str, dict] = {}
    for e in events:
        task = e.get("task_id")
        if e["kind"] == "task_flagged" and task and task not in resolved:
            tasks[task] = e
    return tasks


def addressing(events: Iterable[dict], at: datetime.datetime | None = None) -> str:
    """When an agent started on it, if it still is (30 minutes at most)."""
    started = ""
    for e in events:
        if e["kind"] in ("addressing_started", "agent_working"):
            started = e["at"]
        elif e["kind"] in ("addressing_ended", "agent_idle"):
            started = ""
    if not started:
        return ""
    try:
        then = datetime.datetime.fromisoformat(started)
    except ValueError:
        return ""
    return started if (at or datetime.datetime.now()) - then <= ADDRESSING_TTL else ""


def local_time(value: str) -> str:
    """An ISO time from a remote, as the local naive time events use."""
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return ""
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed.isoformat(timespec="microseconds")


def unmerged(repo: str, branch: str, target: str) -> int | None:
    """How many of branch's commits target lacks, by patch (git cherry, so
    a rebase merge counts as merged); None when git cannot tell."""
    import subprocess

    for ref in (branch, f"origin/{branch}"):
        try:
            proc = subprocess.run(
                ["git", "-C", repo, "cherry", f"origin/{target}", ref],
                capture_output=True,
                text=True,
                timeout=20,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode == 0:
            return sum(line.startswith("+") for line in proc.stdout.splitlines())
    return None


def within(repo: str, branch: str, sha: str) -> bool:
    """Whether branch's tip is sha or behind it: nothing on the branch
    beyond what a change request with that head brought in."""
    import subprocess

    if not sha:
        return False
    for ref in (branch, f"origin/{branch}"):
        try:
            proc = subprocess.run(
                ["git", "-C", repo, "merge-base", "--is-ancestor", ref, sha],
                capture_output=True,
                timeout=20,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        if proc.returncode == 0:
            return True
    return False


def branch_in(  # type: ignore[no-untyped-def]
    repo: str, branch: str, heads: list[str], targets: set[str], cherry, inside
) -> bool:
    """Whether a ticket's branch is all in: merged whole with one of the
    heads, or else no commit its one target lacks."""
    if any(inside(repo, branch, head) for head in heads):
        return True
    if len(targets) != 1:
        return False
    left = cherry(repo, branch, next(iter(targets)))
    return left is not None and left == 0


def landed(  # type: ignore[no-untyped-def]
    store: Store, cherry=unmerged, inside=within
) -> list[str]:
    """Local tickets in a live state (user, agent, other) whose work has
    all landed, set done; says which moved. Landed means every linked
    change request merged or closed, at least one merged, and each of the
    ticket's branches either merged whole (its tip is, or is behind, a
    merged change request's head: right for a stacked one, which merges
    into another branch, and whatever the local origin/main knows) or
    holding no commit its target lacks (git cherry, for one merged by
    rebase or squash). A ticket landing as a chain of pull requests,
    opened one by one, stays until the last one is in. When git cannot
    tell, it stays for its agent to mark."""
    from . import changes

    links = graph(store)
    moved = []
    for row in store.db.execute(
        "SELECT * FROM items WHERE source = 'local' AND kind = 'ticket'"
        " AND state IN ('user', 'agent', 'other') AND deleted IS NULL"
    ).fetchall():
        mrs = [
            found
            for other in links.of(row["id"])
            if (found := store.item(other)) is not None
            and found["kind"] == "mr"
            and not found["deleted"]
        ]
        states = {mr["state"] for mr in mrs}
        if "merged" not in states or {"open", "draft"} & states:
            continue
        branches = [
            r["other"]
            for r in store.db.execute(
                "SELECT other FROM links WHERE item = ? AND via = 'branch'",
                (row["id"],),
            )
        ]
        targets = {
            str(remote_of(mr).get("target_branch") or "main")
            for mr in mrs
            if mr["state"] == "merged"
        }
        repos = store.repos(row["project"])
        if not branches or not repos:
            continue
        heads = [
            str(remote_of(mr).get("head_sha") or "")
            for mr in mrs
            if mr["state"] == "merged"
        ]
        if not all(
            branch_in(repos[0], branch, heads, targets, cherry, inside)
            for branch in branches
        ):
            continue
        merged = ", ".join(sorted(label(mr) for mr in mrs if mr["state"] == "merged"))
        actor = store.actor
        store.actor = "forge"
        try:
            with store.atomic():
                plan = store.load(row["project"])
                changes.set_status(
                    store, plan, row["slug"], "done", "", f"landed: {merged} merged"
                )
        finally:
            store.actor = actor
        moved.append(f"{row['project']}/{row['slug']}")
    return moved
