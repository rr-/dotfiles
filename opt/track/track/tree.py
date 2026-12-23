"""NOW as a tree: projects, their tickets, the tickets' change requests.

A remote ticket sits under its Linear project (with the project's target
date), a local ticket under its track project. A ticket shows while its
state is live (the user's, an agent's or someone else's), or while one
of its open change requests' is; under it come every change request
linked to it but closed ones and those the user has no part in. Change
requests linked to no ticket gather under "No ticket". Groups holding
the most pressing state come first, and so do tickets within a group and
change requests under a ticket. Two bands lead: what is ready for the
user's review, then what is merging; their items sit there, not in their
groups, so every item shows once.
"""

from __future__ import annotations

import datetime
import json
import re
import sqlite3
from dataclasses import dataclass, field, replace
from typing import Any

from . import messages
from . import remote as rem
from . import state as states
from .config import Config
from .store import STATE_COLUMNS, Store, retired_among

NO_PROJECT = "No project"
NO_TICKET = "No ticket"
REVIEW_BAND = "👁 Ready for your review"
MERGING_BAND = "🔀 Merging"
STEPS = 32  # how far a walk up the tree goes before it gives up

Up = int | str  # an item's parent: another item's id, or a heading's name


def team(key: str) -> str:
    """ENT of ENT-4391: a Linear ticket's team, read from its key."""
    found = re.match(r"([A-Za-z][A-Za-z0-9]*)-\d+$", key or "")
    return found.group(1).upper() if found else ""


def heading(remote: dict, key: str) -> tuple[str, str]:
    """A remote ticket's heading and its due date: its Linear project, else
    its team, else No project."""
    project = str(remote.get("project") or "")
    if project:
        return project, str(remote.get("target") or "")
    found = team(key)
    return (f"{found} · no project" if found else NO_PROJECT), ""


class Parents:
    """parent_of for every item, worked out by the write that can move one
    (derive.py) and read back by stored(). The first rule that names a
    parent present in the DB wins:

    1. placed by hand (track_move under=), until moved again or cleared;
    2. a local ticket: its parent in the plan, else its project;
    3. a remote ticket: its synced remote parent, else its Linear
       project's heading, else its team's;
    4. a change request: its linked ticket, one made by hand first, then
       a local one, then the deepest, then the lowest id so it never flips;
    5. no ticket: the project whose match claims it, else No ticket.

    A missing parent is skipped: the item climbs to the next one that
    exists. Walks give up after STEPS, so a cycle never hangs a look.
    """

    def __init__(
        self, store: Store, cfg: Config, links: rem.Graph | None = None
    ) -> None:
        self.store, self.cfg = store, cfg
        self.given = links
        every = store.items.every()
        self.rows = {r["id"]: r for r in every if r["deleted"] is None}
        self.up_column = {r["id"]: r["parent"] for r in every}
        self.keys = {
            (r["source"], r["ext_key"]): r["id"]
            for r in self.rows.values()
            if r["ext_key"] and r["kind"] in ("ticket", "mr")
        }
        self.projects = {
            r["project"]: r["id"] for r in self.rows.values() if r["kind"] == "project"
        }
        self.placed: dict[int, int | None] = {}
        for event in store.events.placed():
            self.placed[event["item"]] = json.loads(event["payload"]).get("under")
        self.found: dict[int, Up] = {}
        # Each item's stored tab and routed project when read from the
        # store; empty when worked out here.
        self.placement: dict[int, tuple[str, str | None]] = {}

    @classmethod
    def stored(
        cls,
        store: Store,
        cfg: Config,
        links: rem.Graph | None,
        routed: list[str] | None = None,
    ) -> Parents | None:
        """The placements the store holds, as the last write that could move
        an item left them (derive.py); None when some are missing. With
        routed, only the remote items routed into those projects and what
        is above them."""
        if not states.stored(store, cfg):
            return None
        rows = store.items.places(routed)
        found = cls.__new__(cls)
        found.store, found.cfg = store, cfg
        found.given = links
        found.rows = {r["id"]: r for r in rows}
        found.up_column = {r["id"]: r["parent"] for r in rows}
        found.keys = {}
        found.projects = {r["project"]: r["id"] for r in rows if r["kind"] == "project"}
        found.placed = {}
        found.placement = {r["id"]: (r["tab"], r["routed"]) for r in rows}
        found.found = {
            r["id"]: r["up_item"] if r["up_item"] is not None else r["up_heading"]
            for r in rows
        }
        return found

    @property
    def links(self) -> rem.Graph:
        """The links, read only when a walk needs them: stored places don't."""
        if self.given is None:
            self.given = rem.graph(self.store)
        return self.given

    def of(self, item: int) -> Up:
        if item not in self.found:
            self.found[item] = self.work_out(item)
        return self.found[item]

    def work_out(self, item: int) -> Up:
        row = self.rows[item]
        placed = self.placed.get(item)
        if placed is not None and placed in self.rows and placed != item:
            return placed
        if row["kind"] == "project":
            return self.existing(row["parent"]) or ""
        if row["source"] == "local":
            return self.existing(row["parent"]) or self.projects.get(row["project"], "")
        remote = rem.remote_of(row)
        if row["kind"] == "ticket":
            key = str(remote.get("parent") or "")
            found = self.keys.get((row["source"], key))
            if found is not None and found != item:
                return found
            return heading(remote, row["ext_key"])[0]
        tickets = [
            o
            for o in self.links.of(item)
            if o in self.rows and self.rows[o]["kind"] == "ticket"
        ]
        if tickets:
            return self.choose(item, tickets)
        from . import tabs

        claimed = tabs.matched(self.cfg, row)
        return self.projects.get(claimed or "", NO_TICKET)

    def existing(self, at: int | None) -> int | None:
        """at, or the nearest ancestor of it the DB still has."""
        for _ in range(STEPS):
            if at is None or at in self.rows:
                return at
            at = self.up_column.get(at)
        return None

    def choose(self, item: int, tickets: list[int]) -> int:
        """A change request's ticket among those linked to it."""
        for rule in (
            lambda t: self.links.by_hand(item, t),
            lambda t: self.rows[t]["source"] == "local",
        ):
            picked = [t for t in tickets if rule(t)]
            if picked:
                return min(picked)
        deepest = [
            t
            for t in tickets
            if not any(t in self.ancestors(u) for u in tickets if u != t)
        ]
        return min(deepest or tickets)

    def ancestors(self, item: int) -> list[Up]:
        """The walk up from an item: its parent first, a heading last; it
        stops early at a cycle or after STEPS."""
        out: list[Up] = []
        at: Up = item
        for _ in range(STEPS):
            if not isinstance(at, int) or at not in self.rows:
                break
            at = self.of(at)
            if at == "" or at in out or at == item:
                break
            out.append(at)
        return out

    def depth(self, item: int) -> int:
        return sum(isinstance(a, int) for a in self.ancestors(item))


class Rows:
    """Items read by id on first use, deleted ones too; in, [] and get
    see the live ones, as Parents.rows holds them."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.read: dict[int, sqlite3.Row | None] = {}

    def any(self, item: int) -> sqlite3.Row | None:
        if item not in self.read:
            self.read[item] = self.store.item(item)
        return self.read[item]

    def get(self, item: Any, default: Any = None) -> Any:
        row = self.any(item) if isinstance(item, int) else None
        return row if row is not None and row["deleted"] is None else default

    def __contains__(self, item: object) -> bool:
        return self.get(item) is not None

    def __getitem__(self, item: int) -> sqlite3.Row:
        row = self.get(item)
        if row is None:
            raise KeyError(item)
        return row


class Column:
    """One column of Rows, for any item, None for one never stored."""

    def __init__(self, rows: Rows, name: str) -> None:
        self.rows, self.name = rows, name

    def get(self, item: Any, default: Any = None) -> Any:
        row = self.rows.any(item) if isinstance(item, int) else None
        return row[self.name] if row is not None else default


class Keys:
    """Parents.keys, looked up when asked."""

    def __init__(self, store: Store) -> None:
        self.store = store

    def get(self, key: tuple[str, str], default: Any = None) -> Any:
        found = self.store.items.key_id(*key) if key[1] else None
        return default if found is None else found


class Placed:
    """Parents.placed, looked up when asked."""

    def __init__(self, store: Store) -> None:
        self.store = store

    def get(self, item: int, default: Any = None) -> Any:
        events = self.store.events.placed([item])
        if not events:
            return default
        return json.loads(events[-1]["payload"]).get("under")


class Around(Parents):
    """Parents for a write's follow (derive.py): works out only the items
    named, which hold every item whose place may have moved, and reads any
    other's as stored; reads rows, keys and placings only as a walk needs
    them."""

    def __init__(
        self,
        store: Store,
        cfg: Config,
        links: rem.Graph,
        items: set[int],
        rows: Rows | None = None,
    ) -> None:
        self.store, self.cfg = store, cfg
        self.given = links
        self.items = items
        self.rows = rows or Rows(store)  # type: ignore[assignment]
        self.up_column = Column(self.rows, "parent")  # type: ignore[assignment]
        self.keys = Keys(store)  # type: ignore[assignment]
        self.projects = {r["project"]: r["id"] for r in store.items.projects()}
        self.placed = Placed(store)  # type: ignore[assignment]
        self.found = {}
        self.placement = {}

    def of(self, item: int) -> Up:
        if item not in self.found:
            row = self.rows.get(item)
            if item in self.items or row is None or row["tab"] is None:
                self.found[item] = self.work_out(item)
            elif row["up_item"] is not None:
                self.found[item] = row["up_item"]
            else:
                self.found[item] = row["up_heading"]
        return self.found[item]


@dataclass(frozen=True)
class Node:
    """One row: a ticket or a change request, depth levels below its
    group's heading."""

    identity: str
    project: str  # the track project; @connector for a remote item
    ticket: str  # its key: a slug, a remote key, "" for the project itself
    label: str  # how the row names it: ENT-4391, repo!12, a slug
    title: str
    state: states.State
    cell: str = ""  # the State cell
    approvals: str = ""  # the Appr cell, change requests only
    depth: int = 0
    url: str = ""
    buried: bool = False
    up: str = ""  # its parent row's key in a tab's tree; "" under the heading
    kind: str = "ticket"  # ticket or mr: a change request draws apart


@dataclass
class Group:
    name: str
    due: str = ""  # the project's target date, ISO
    nodes: list[Node] = field(default_factory=list)

    def rank(self) -> tuple[int, int, str]:
        return min((n.state.rank() for n in self.nodes), default=(9, 9, ""))

    def heading(self, today: datetime.date | None = None) -> str:
        return self.name + (f" — {due_label(self.due, today)}" if self.due else "")

    def overdue(self, today: datetime.date | None = None) -> bool:
        days = days_left(self.due, today)
        return days is not None and days < 0


def days_left(due: str, today: datetime.date | None = None) -> int | None:
    try:
        then = datetime.date.fromisoformat(due[:10])
    except ValueError:
        return None
    return (then - (today or datetime.date.today())).days


def due_label(due: str, today: datetime.date | None = None) -> str:
    days = days_left(due, today)
    if days is None:
        return f"due {due}"
    if days < 0:
        return f"due {due[:10]} ({-days}d OVERDUE)"
    return f"due {due[:10]} ({days}d)"


PIPELINE = {
    "success": "✓",
    "failed": "✗ failed",
    "running": "● running",
    "pending": "○ pending",
    "created": "○ pending",
    "preparing": "○ pending",
    "waiting_for_resource": "○ pending",
    "scheduled": "○ pending",
    "manual": "▶ manual",
    "canceled": "⊘ canceled",
    "skipped": "– skipped",
}


def mr_cells(remote: dict[str, Any], state: str) -> tuple[str, str]:
    """A change request's State and Appr cells: draft ✗ failed, 1/2."""
    if state in ("merged", "closed"):
        cell = state
    else:
        pipeline = str(remote.get("pipeline") or "")
        cell = PIPELINE.get(pipeline, pipeline)
        if state == "draft":
            cell = f"draft {cell.split(' ')[0]}".strip()
    given, required = [*(remote.get("approvals") or []), None, None][:2]
    approvals = f"{given or 0}/{required or '—'}" if given is not None else "—"
    return cell, approvals


def mr_node(row: sqlite3.Row, found: states.State, buried: bool) -> Node:
    remote = rem.remote_of(row)
    cell, approvals = mr_cells(remote, row["state"])
    return Node(
        row["identity"],
        row["project"],
        row["ext_key"],
        rem.label(row),
        row["title"],
        found,
        cell,
        approvals,
        1,
        str(remote.get("url") or ""),
        buried,
        kind="mr",
    )


def by_rank(nodes: list[Node]) -> list[Node]:
    return sorted(nodes, key=lambda n: n.state.rank())


def parents_of(
    store: Store,
    cfg: Config,
    links: rem.Graph | None = None,
    routed: list[str] | None = None,
) -> Parents:
    """Where every item sits (as stored: with routed, only the remote items
    routed into those projects and what is above them), else worked out."""
    return Parents.stored(store, cfg, links, routed) or Parents(store, cfg, links)


def groups(
    store: Store,
    cfg: Config,
    identity: str | None = None,
    buried: bool = False,
    focus: frozenset[str] = frozenset(),
) -> list[Group]:
    """NOW's groups, most pressing first; buried items, and change requests
    the user approved as a reviewer, only on asking. With a focus (tab
    names) only the groups holding an item in those tabs are whole: the
    caller keeps only those items. Kept while the database stays as it
    was: callers must not change them."""
    return states.with_config(
        store,
        cfg,
        ("groups", identity, buried, focus),
        lambda: find_groups(store, cfg, identity, buried, focus),
    )


@dataclass
class Scope:
    """What NOW is arranged from."""

    # Each local project shown: name, identity, own state, tickets.
    projects: list[tuple[str, str, states.State, list[states.Leaf]]]
    # Remote items and their states, tickets first, each by id.
    balls: list[tuple[sqlite3.Row, states.State]]
    hidden: set[int]  # buried, or approved by the user as a reviewer
    # The items linked to an item that sit under it, by id.
    under: dict[int, list[int]]


def find_groups(
    store: Store,
    cfg: Config,
    identity: str | None,
    buried: bool,
    focus: frozenset[str] = frozenset(),
) -> list[Group]:
    if states.stored(store, cfg):
        return arrange(stored_scope(store, identity, buried, focus), buried)
    return arrange(work_out_scope(store, cfg, identity), buried)


def work_out_scope(store: Store, cfg: Config, identity: str | None) -> Scope:
    """Every item NOW may show, its state and place worked out."""
    links = rem.graph(store)
    parents = parents_of(store, cfg, links)
    waits = messages.waiting(store)
    sunk = rem.sunk(store)  # gone from every view, as stored rows leave them
    balls = [
        b
        for b in states.remote_states(store, cfg, identity, links)
        if b[0]["id"] not in sunk
    ]
    grave = rem.buried(store)
    hidden = {
        row["id"] for row, found, _, _ in balls if found.reviewed or row["id"] in grave
    }
    retired = store.retired()
    projects = []
    for name in store.projects(identity):
        if name in retired:
            continue
        own, leaves = states.project_states(store, name, links, waits)
        projects.append((name, store.identity(name), own, leaves))
    under: dict[int, list[int]] = {}
    for item in parents.rows:
        for other in sorted(links.of(item)):
            if other in parents.rows and parents.of(other) == item:
                under.setdefault(item, []).append(other)
    return Scope(projects, [(r, b) for r, b, _, _ in balls], hidden, under)


def stored_scope(
    store: Store, identity: str | None, buried: bool, focus: frozenset[str]
) -> Scope:
    """The items NOW may show, as stored (derive.py). With a focus, only
    what the groups of the focused tabs' items take: the remote tickets
    of their headings, every change request, and each one's ticket."""
    if focus:
        first = store.items.shown(identity, buried, tabs=sorted(focus), mrs=True)
        mrs = [r for r in first if r["kind"] == "mr"]
        ups = store.items.shown(
            identity, buried, ids=sorted({r["up_item"] for r in mrs} - {None})
        )
        # A focused change request's group is its ticket's.
        held = {r["up_item"] for r in mrs if r["tab"] in focus}
        named = [
            r
            for r in [*first, *ups]
            if r["kind"] == "ticket" and (r["tab"] in focus or r["id"] in held)
        ]
        names = {rem.remote_of(r).get("project") or NO_PROJECT for r in named}
        if NO_PROJECT in names:
            names.add("")
        rows = {r["id"]: r for r in [*first, *ups]}
        more = store.items.shown(identity, buried, headings=sorted(names))
        rows.update((r["id"], r) for r in more)
        found = sorted(rows.values(), key=lambda r: (r["kind"] != "ticket", r["id"]))
    else:
        found = store.items.shown(identity, buried)
    balls = [(r, states.decode(state_of(r))) for r in found]
    hidden = {r["id"] for r, b in balls if r["buried"] or b.reviewed}
    under: dict[int, list[int]] = {}
    for row in sorted(found, key=lambda r: r["id"]):
        if row["up_linked"]:
            under.setdefault(row["up_item"], []).append(row["id"])
    return Scope(local_scope(store, identity), balls, hidden, under)


def state_of(row: sqlite3.Row) -> tuple:
    return tuple(row[c] for c in STATE_COLUMNS)


def local_scope(
    store: Store, identity: str | None
) -> list[tuple[str, str, states.State, list[states.Leaf]]]:
    """The identity's live projects but retired ones, with their tickets,
    as stored."""
    rows = store.items.projects()
    retired = retired_among(rows)
    plans = states.stored_plans(store.items.plan_leaves()) or {}
    return [
        (r["slug"], r["identity"], *plans[r["slug"]])
        for r in rows
        if (not identity or r["identity"] == identity) and r["slug"] not in retired
    ]


def arrange(scope: Scope, buried: bool) -> list[Group]:
    """NOW's groups out of a scope: each project's tickets, each remote
    ticket under its Linear project, the change requests under them, and
    those under no ticket shown."""
    by_id = {row["id"]: (row, found) for row, found in scope.balls}
    hidden = scope.hidden
    out: dict[str, Group] = {}

    def group(name: str, due: str = "") -> Group:
        found = out.setdefault(name, Group(name))
        found.due = found.due or due
        return found

    def changes(item: int) -> list[Node]:
        """The change requests linked to an item and under it (5.4), closed
        ones left out."""
        found = []
        for other in scope.under.get(item, []):
            if other not in by_id or (other in hidden and not buried):
                continue
            row, mr_ball = by_id[other]
            # Closed ones and those the user has no part in stay out.
            if (
                row["kind"] == "mr"
                and row["state"] != "closed"
                and mr_ball.word != "none"
            ):
                found.append(mr_node(row, mr_ball, other in hidden))
        return by_rank(found)

    def live(nodes: list[Node]) -> bool:
        return any(n.state.live for n in nodes)

    placed: set[str] = set()
    for name, who, project_ball, leaves in scope.projects:
        if project_ball.own:
            group(name).nodes.append(
                Node(who, name, "", "plan", project_ball.why, project_ball)
            )
        tickets = []
        for leaf in leaves:
            if not leaf.leaf:
                continue
            under = changes(leaf.item) if leaf.item else []
            if not leaf.state.live and not live(under):
                continue
            node = Node(
                who, name, leaf.slug, leaf.slug, leaf.title, leaf.state, leaf.claim
            )
            tickets.append((node, under))
        for node, under in sorted(tickets, key=lambda t: t[0].state.rank()):
            group(name).nodes += [node, *under]
            placed |= {n.ticket for n in under}

    for row, found in scope.balls:
        if row["kind"] != "ticket":
            continue
        if row["id"] in hidden and not buried:
            continue
        under = [n for n in changes(row["id"]) if n.ticket not in placed]
        if not found.live and not live(under):
            continue
        remote = rem.remote_of(row)
        node = Node(
            row["identity"],
            row["project"],
            row["ext_key"],
            rem.label(row),
            row["title"],
            found,
            row["state"],
            depth=0,
            url=str(remote.get("url") or ""),
            buried=row["id"] in hidden,
        )
        name = remote.get("project") or NO_PROJECT
        group(name, str(remote.get("target") or "")).nodes.append(node)
        group(name).nodes += under
        placed |= {n.ticket for n in under}

    # Reorder each group's tickets by rank, keeping their change requests.
    for found in out.values():
        blocks: list[list[Node]] = []
        for node in found.nodes:
            if node.depth == 0 or not blocks:
                blocks.append([node])
            else:
                blocks[-1].append(node)
        blocks.sort(key=lambda b: b[0].state.rank())
        found.nodes = [n for b in blocks for n in b]

    loose = [
        mr_node(row, found, row["id"] in hidden)
        for row, found in scope.balls
        if row["kind"] == "mr"
        and row["ext_key"] not in placed
        and found.live
        and (buried or row["id"] not in hidden)
    ]
    if loose:
        out[NO_TICKET] = Group(NO_TICKET, nodes=by_rank(loose))
    found = sorted(
        (g for g in out.values() if g.nodes),
        key=lambda g: (g.rank(), g.name in (NO_PROJECT, NO_TICKET), g.name),
    )
    return bands(found)


def bands(found: list[Group]) -> list[Group]:
    """Reviews ready for the user, then merges in flight, lifted out of their
    groups into two bands ahead of them."""
    review, merging = Group(REVIEW_BAND), Group(MERGING_BAND)
    for group in found:
        kept = []
        for node in group.nodes:
            band = (
                review if node.state.review else merging if node.state.merging else None
            )
            if band is None:
                kept.append(node)
                continue
            local = not node.project.startswith("@") and node.ticket
            label = f"{node.project}/{node.label}" if local else node.label
            band.nodes.append(replace(node, depth=0, label=label))
        group.nodes = kept
    lifted = [b for b in (review, merging) if b.nodes]
    for band in lifted:
        band.nodes = by_rank(band.nodes)
    return lifted + [g for g in found if g.nodes]
