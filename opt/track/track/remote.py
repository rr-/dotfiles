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
import functools
import json
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .config import Config, Connector
from .connectors import RemoteItem
from .forges import forge_repo, git_remotes, same_repo
from .model import TrackError
from .store import DEEP_DAYS, Store, days_ago, now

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
    # A shallow copy, so a caller's change never reaches the cached parse.
    return dict(parsed(row["remote"] or "{}"))


@functools.lru_cache(maxsize=8192)
def parsed(text: str) -> dict[str, Any]:
    """An item's remote JSON, parsed once: one look at the view reads the
    same rows tens of thousands of times."""
    return json.loads(text)


def fingerprint(kind: str, remote: dict[str, Any]) -> dict[str, Any]:
    return {f: remote.get(f) for f in FINGERPRINT.get(kind, ())}


def label(row: sqlite3.Row) -> str:
    return remote_of(row).get("ref") or row["ext_key"]


# Finding


def rows(store: Store, identity: str | None = None) -> list[sqlite3.Row]:
    return store.items.remote(identity)


def by_key(store: Store, source: str, ext_key: str) -> sqlite3.Row | None:
    return store.items.by_key(source, ext_key)


def clean_url(url: str) -> str:
    return url.split("#", 1)[0].rstrip("/")


def find(store: Store, key: str, source: str = "") -> sqlite3.Row | None:
    """The remote item a key names: its key (ENT-4391, group/repo!12), the
    ref a line shows (repo!12), a short !12 or #12 when only one has it,
    dashgpt's mr:PROJECT:IID, or its URL. source, a connector's name (a
    row's @project), picks among items two connectors both have."""
    key = key.strip()
    if source:
        found = store.items.remote_by_key(source.lstrip("@"), key)
        if found is not None:
            return found
    for match, value in (
        ("key", key),
        ("ref", key),
        ("legacy", key),
        ("url", clean_url(key)),
    ):
        found = store.items.remote_matching(match, value)
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise TrackError(f"{key} names {len(found)} items; give the full key")
    if key[:1] in "!#" and key[1:].isdigit():
        found = store.items.remote_matching("key_ending", key)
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
    store: Store,
    cfg: Config,
    connector: Connector,
    found: RemoteItem,
    revive: bool = False,
) -> tuple[int, str]:
    """Keeps one remote item in its own transaction; says new, changed,
    resurfaced, same, or forgotten (item 0) for one a purge deleted that
    has not changed since its bury; revive brings even that one back."""
    remote = found.remote
    with store.atomic():
        at = store.tx_at or now()
        row = by_key(store, connector.name, found.ext_key)
        what = "same"
        if row is None:
            then = store.items.forgotten(connector.name, found.ext_key)
            if then is not None:
                same = json.loads(then) == fingerprint(found.kind, remote)
                if same and not revive:
                    return 0, "forgotten"
                store.items.unforget(connector.name, found.ext_key)
            item = store.items.add_remote(
                connector.identity,
                found.kind,
                connector.name,
                found.ext_key,
                project_of(connector.name),
                found.title,
                found.state,
                json.dumps(remote, ensure_ascii=False),
                at,
                at,
            )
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
            store.items.set_remote(
                item,
                found.title,
                found.state,
                json.dumps(remote, ensure_ascii=False),
                at,
                connector.identity,
                bool(changed),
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
        if c.identity == identity and c.kind == "linear"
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


@functools.cache
def repo_forges(path: str) -> frozenset[str]:
    """The forge repositories a project repo's git remotes point at."""
    return frozenset(git_remotes(path))


def code_projects(store: Store, identity: str, url: str) -> list[str]:
    """Projects of the identity that may hold an MR's code: those with a
    repo whose git remotes point at the MR's forge repository. A project
    whose repos name no forge at all cannot be ruled out, so it stays."""
    theirs = forge_repo(url)
    out = []
    for project in store.projects(identity):
        forges = {f for repo in store.repos(project) for f in repo_forges(repo)}
        if not theirs or not forges or any(same_repo(f, theirs) for f in forges):
            out.append(project)
    return out


def local_slugs(
    store: Store, identity: str, branch: str, title: str, url: str = ""
) -> list[str]:
    """Local tickets an MR's branch or title names, in the projects that may
    hold its code (code_projects): project/slug in either, the slug as the
    branch's last part, or a title opening with "slug:"."""
    found: list[str] = []
    tail = branch.rsplit("/", 1)[-1] if branch else ""
    for project in code_projects(store, identity, url):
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
    for project in code_projects(store, identity, found.url):
        if slug := ticket_for_branch(store, project, branch):
            out.append(f"{project}/{slug}")
    return out


def relink(
    store: Store, cfg: Config, item: int, connector: Connector, found: RemoteItem
) -> None:
    """Replaces what sync linked for an item; hand links stay."""
    store.links.clear_via(item, AUTO_VIA)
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
        named = local_slugs(store, connector.identity, branch, found.title, found.url)
        for full in named + by_branch(store, connector.identity, branch, found):
            targets.append((f"local:{full}", "slug"))
            if branch:
                project, _, slug = full.partition("/")
                # The local ticket then knows its branch: track review finds it.
                store.links.add(store.item_id(project, slug), branch, "branch")
    for other, via in targets:
        store.links.add(item, other, via)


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
    # Which item each ref a link may name (refs()) is.
    index: dict[str, int] = field(default_factory=dict)

    def of(self, item: int) -> set[int]:
        return self.pairs.get(item, set())

    def by_hand(self, a: int, b: int) -> bool:
        return frozenset((a, b)) in self.manual


class Near(Graph):
    """The links of only the items asked about, each read when first asked
    and resolved as find_graph would: a write's follow (derive.py) reads
    what touches the items it touched, not every link."""

    def __init__(self, store: Store) -> None:
        super().__init__({})
        self.store = store
        self.loaded: set[int] = set()
        self.named: dict[str, int | None] = {}

    def of(self, item: int) -> set[int]:
        self.load(item)
        return self.pairs.get(item, set())

    def by_hand(self, a: int, b: int) -> bool:
        self.load(a)
        return super().by_hand(a, b)

    def item_of(self, ref: str) -> int | None:
        """The item a ref names, as find_graph's index has it."""
        if ref not in self.named:
            self.named[ref] = self.store.items.ref_id(ref)
        return self.named[ref]

    def load(self, item: int) -> None:
        if item in self.loaded:
            return
        self.loaded.add(item)
        row = self.store.item(item)
        mine = []
        if (
            row is not None
            and row["deleted"] is None
            and row["kind"] in ("ticket", "mr")
        ):
            mine = [r for r in refs(row) if self.item_of(r) == item]
        found: set[int] = set()
        unlinked: set[int] = set()
        for link in self.store.links.touching(item, mine):
            if link["item"] == item:
                other = self.item_of(link["other"])
            else:
                other = link["item"]
            if other is None or other == item:
                continue
            if link["via"] == "unlinked":
                unlinked.add(other)
            else:
                found.add(other)
                if link["via"] == "manual":
                    self.manual.add(frozenset((item, other)))
        if found - unlinked:
            self.pairs[item] = found - unlinked


def graph(store: Store) -> Graph:
    return store.memo("graph", lambda: find_graph(store))


def find_graph(store: Store) -> Graph:
    index: dict[str, int] = {}
    for row in store.items.remote_rows():
        for ref in refs(row):
            index.setdefault(ref, row["id"])
    pairs: dict[int, set[int]] = {}
    unlinked: set[tuple[int, int]] = set()
    found: list[tuple[int, int]] = []
    manual: set[frozenset[int]] = set()
    for link in store.links.between():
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
    return Graph(pairs, manual, index)


def linked(store: Store, item: int) -> list[int]:
    """The items linked to one, by id: as stored at the last write that
    could change them (derive.py), unless this transaction wrote since."""
    found = None if store.pending() else store.items.linked(item)
    return found if found is not None else sorted(graph(store).of(item))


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
        store.links.drop_between("unlinked", one["id"], theirs, two["id"], mine)
        store.links.add(one["id"], theirs[0], "manual")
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
        store.links.drop_between("manual", one["id"], theirs, two["id"], mine)
        store.links.add(one["id"], theirs[0], "unlinked")
        store.event(one["id"], "unlink", {"with": theirs[0]})
    return f"unlinked {a} and {b}"


# Burying


def burial(store: Store, item: int) -> dict[str, Any] | None:
    """The bury event that hides the item, or None when it shows."""
    found = store.events.last_burial(item)
    if found is None or found["kind"] != "bury":
        return None
    return {**json.loads(found["payload"]), "event": found["id"]}


def buried(store: Store) -> set[int]:
    """Every item a bury event hides, in one query."""
    return store.memo("buried", lambda: find_buried(store))


def find_buried(store: Store) -> set[int]:
    """As stored at each item's last write (derive.py), unless this
    transaction wrote since; else worked out from the events."""
    found = None if store.pending() else store.items.buried()
    if found is not None:
        return found
    return {r["item"] for r in store.events.last_burials() if r["kind"] == "bury"}


def sunk(store: Store) -> set[int]:
    """The buried items whose bury has sunk (store.DEEP_DAYS): hidden even
    where buried items are shown, until dug up or changed remotely."""
    return store.memo("sunk", lambda: find_sunk(store))


def find_sunk(store: Store) -> set[int]:
    if not store.pending() and store.items.buried() is not None:
        return store.items.sunk()
    cutoff = days_ago(DEEP_DAYS)
    return {
        r["item"]
        for r in store.events.last_burials()
        if r["kind"] == "bury" and r["at"] < cutoff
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
    wanted = None
    if items is not None:
        wanted = list(items)
        if not wanted:
            return {}
    out: dict[int, list[dict]] = {}
    for e in store.events.history(HISTORY, wanted):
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
    # Neither ref is there: a branch deleted once it merged (drip-chain
    # deletes its own, GitHub the remote) holds nothing the target lacks.
    # A repository or target git cannot find leaves it unsure.
    try:
        target_ok = subprocess.run(
            ["git", "-C", repo, "rev-parse", "--verify", "-q", f"origin/{target}"],
            capture_output=True,
            timeout=20,
        )
        refs = subprocess.run(
            [
                "git",
                "-C",
                repo,
                "for-each-ref",
                f"refs/heads/{branch}",
                f"refs/remotes/origin/{branch}",
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if target_ok.returncode == 0 and refs.returncode == 0 and not refs.stdout.strip():
        return 0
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
    tell, it stays for its agent to mark. One ticket that cannot be set
    never keeps the rest from landing: they land, then it raises."""
    from . import changes

    links = graph(store)
    moved: list[str] = []
    failed: list[str] = []
    for row in store.items.ongoing_local():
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
        branches = store.links.branches(row["id"])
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
        key = f"{row['project']}/{row['slug']}"
        actor = store.actor
        store.actor = "forge"
        try:
            with store.atomic():
                plan = store.load(row["project"])
                changes.set_status(
                    store, plan, row["slug"], "done", "", f"landed: {merged} merged"
                )
        except Exception as error:  # the next pass tries it again
            failed.append(f"{key}: {error}")
            continue
        finally:
            store.actor = actor
        moved.append(key)
    if failed:
        said = f"landed {', '.join(moved)}; " if moved else ""
        raise TrackError(f"{said}not landed: {'; '.join(failed)}")
    return moved
