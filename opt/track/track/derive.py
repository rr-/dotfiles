"""Derived state, kept on each item's row and brought up to date by the
write that changes what it follows from (DESIGN.md section 2).

The store's TEMP triggers note what a transaction touched: items (and a
changed row's old parent), the projects they sit in, the refs links name,
and whether a project's name, nesting or retiring changed. Before the
commit, follow() works out again what those can change, reading only the
rows, links, events and threads they depend on, and stores what changed.
A write and its consequences commit together, so a reader never sees one
without the other. refresh() works everything out from the whole store,
when the config's rules changed or a writer skipped the follow.
"""

from __future__ import annotations

import json
import sqlite3

from . import config, messages, tabs, tree
from . import remote as rem
from . import state as states
from .model import Word
from .store import STATE_COLUMNS, Store

# Writes that can move an item: a row's columns a place follows from
# (parent, project, keys, payload, deletion), links, and placing by hand.
# States, notes, handoffs and messages move nothing.
PLACING = {"row", "link", "place"}


def follow(
    store: Store,
    items: dict[int, set[str]],
    projects: set[str],
    refs: set[str],
    kinds: set[str],
) -> None:
    """Works out again what a transaction touched (items with the kinds
    of write each took): everything when the config's rules changed, or
    a writer skipped this, since the states were stored."""
    cfg = config.load()
    if not states.derived_for(store, cfg, store.tx_from):
        refresh(store, cfg)
        return
    links = rem.Near(store)
    rows = tree.Rows(store)
    named = {i for r in refs if (i := links.item_of(r)) is not None}
    touched = {i for i, done in items.items() if done - {"child", "row"}} | named
    # A ticket's state follows its change requests', a change request's
    # where its tickets': linked before the write or after it.
    near = set(touched)
    for item in touched:
        near |= links.of(item) | was_linked(rows, item)
    remote = {i for i in near if i in rows and rem.is_remote(rows[i])}
    out: dict[int, tuple] = {}
    if remote:
        worked = states.work_out_remote(store, cfg, remote, links)
        out.update({id: states.encode(*found) for id, found in worked.items()})
    names = set(store.projects())
    plans: dict[str, set[int]] = {name: set() for name in projects & names}
    for item in near | {i for i, done in items.items() if "child" in done}:
        row = rows.any(item)
        if row is not None and row["kind"] in ("ticket", "project"):
            if row["project"] in names:
                plans.setdefault(row["project"], set()).add(item)
    out.update(local(store, plans, links))
    store.items.set_states(out)
    store.items.set_buried(set(items))
    if "project" in kinds:
        place(store, cfg, rem.find_graph(store))
    else:
        moved = {i for i, done in items.items() if done & PLACING}
        if moved | named:
            place_around(store, cfg, links, rows, moved | named)
    store.sync.set_meta(states.DERIVED_UPTO, str(store.events.last_id()))


def refresh(store: Store, cfg: config.Config) -> None:
    """Works out and stores every item's state, under cfg's rules."""
    links = rem.find_graph(store)
    worked = states.work_out_remote(store, cfg, None, links)
    out = {id: states.encode(*found) for id, found in worked.items()}
    waits = messages.find_waiting(store)
    unread = messages.find_unread(store)
    for name in store.projects():
        out.update(whole_project(store, name, links, waits, unread))
    store.items.set_states(out)
    store.items.set_buried()
    place(store, cfg, links)
    store.sync.set_meta(states.DERIVED_CONFIG, states.fingerprint(cfg))
    store.sync.set_meta(states.DERIVED_UPTO, str(store.events.last_id()))


def was_linked(rows: tree.Rows, item: int) -> set[int]:
    """The items linked to one as last stored."""
    row = rows.any(item)
    return (
        set(json.loads(row["linked"])) if row is not None and row["linked"] else set()
    )


# Placement


def place(store: Store, cfg: config.Config, links: rem.Graph) -> None:
    """Works out where every live item sits and stores what moved. An
    item's place follows its ancestors', so one move can carry a whole
    branch: all of them, about as fast as one walk per look used to be."""
    parents = tree.Parents(store, cfg, links)
    store.items.set_placements(
        placements(store, cfg, links, parents, store.items.live())
    )


def place_around(
    store: Store, cfg: config.Config, links: rem.Graph, rows: tree.Rows, moved: set[int]
) -> None:
    """Works out again where the items a write may have moved sit, and
    stores what moved; every other item's place is read as stored."""
    found = may_move(store, links, rows, moved)
    parents = tree.Around(store, cfg, links, found, rows)
    live_rows = [rows[i] for i in sorted(found) if i in rows]
    store.items.set_placements(placements(store, cfg, links, parents, live_rows))


def placements(
    store: Store,
    cfg: config.Config,
    links: rem.Graph,
    parents: tree.Parents,
    rows: list[sqlite3.Row],
) -> dict[int, tuple]:
    """Each row's place as store.PLACE_COLUMNS holds it."""
    router = tabs.Router(store, cfg, links, parents)
    out = {}
    for row in rows:
        up = parents.of(row["id"])
        routed = router.project(row) if rem.is_remote(row) else None
        out[row["id"]] = (
            up if isinstance(up, int) else None,
            up if isinstance(up, str) else None,
            router.tab(row),
            routed,
            int(up in links.of(row["id"])),
            json.dumps(sorted(links.of(row["id"]))),
        )
    return out


def may_move(
    store: Store, links: rem.Graph, rows: tree.Rows, moved: set[int]
) -> set[int]:
    """The items whose place can follow from those a write touched: them,
    the items linked to them (before or after), what names one as its
    parent (by row, by remote key, by placing), and then every item
    below any of those as stored, and every change request linked to one
    (its ticket is the deepest of its linked ones)."""
    found = set(moved)
    for item in moved:
        found |= links.of(item) | was_linked(rows, item)
    found |= store.items.by_parent(moved) | store.events.placed_under(sorted(moved))
    keys: dict[str, list[str]] = {}
    for item in moved:
        row = rows.any(item)
        if row is not None and rem.is_remote(row) and row["ext_key"]:
            keys.setdefault(row["source"], []).append(row["ext_key"])
    for source, named in keys.items():
        found |= store.items.remote_children(source, named)
    frontier = set(found)
    while frontier:
        more = store.items.below(frontier)
        for item in frontier:
            more |= {o for o in links.of(item) if is_mr(rows, o)}
        frontier = more - found
        found |= frontier
    return found


def is_mr(rows: tree.Rows, item: int) -> bool:
    row = rows.get(item)
    return row is not None and row["kind"] == "mr"


# Local plans


def whole_project(
    store: Store,
    name: str,
    links: rem.Graph,
    waits: dict[int, dict] | None = None,
    unread: dict[int, tuple[int, str]] | None = None,
) -> dict[int, tuple]:
    """A project's state and every ticket's, encoded by item."""
    own, leaves = states.work_out_project(store, name, links, waits, unread)
    out = {store.item_id(name, ""): states.encode(own)}
    for leaf in leaves:
        if leaf.item:
            out[leaf.item] = states.encode(leaf.state)
    return out


def local(
    store: Store, plans: dict[str, set[int]], links: rem.Graph
) -> dict[int, tuple]:
    """Each named project's state and those of the named tickets and every
    ticket above one, encoded by item: worked out from their own rows,
    events, threads and change requests, and the stored states of the
    tickets beside them."""
    out: dict[int, tuple] = {}
    for name in sorted(plans):
        out.update(around_project(store, name, plans[name], links))
    return out


def around_project(
    store: Store, name: str, dirty: set[int], links: rem.Graph
) -> dict[int, tuple]:
    """As states.work_out_project, for the project's own state and its
    dirty tickets' and their ancestors' only."""
    rows = store.items.plan_rows(name)
    if any(r["st_word"] is None for r in rows):
        return whole_project(store, name, links)
    by_id = {r["id"]: r for r in rows}
    up = {r["id"]: r["parent"] if r["parent"] in by_id else 0 for r in rows}
    below: dict[int, list[int]] = {}
    for r in rows:
        below.setdefault(up[r["id"]], []).append(r["id"])
    todo: set[int] = set()
    for item in dirty:
        while item in by_id and item not in todo:
            todo.add(item)
            item = up[item]
    project = store.item_id(name, "")
    groups = [i for i in todo if below.get(i)]
    leaves = sorted(todo - set(groups))
    asked: dict[str, list] = {}
    slugs = [by_id[i]["slug"] for i in todo]
    for d in store.decisions(name, slugs):
        if d.status == "open":
            asked.setdefault(d.ticket, []).append(d)
    waits = messages.find_waiting(store, [*todo, project])
    unread = messages.find_unread(store, leaves)
    times = store.events.moved_at(name, leaves)
    found: dict[int, states.State] = {}

    def state_of(item: int) -> states.State:
        if item in found:
            return found[item]
        row = by_id[item]
        decided = tuple(asked.get(row["slug"], ()))
        if item not in todo:
            state = states.decode(tuple(row[c] for c in STATE_COLUMNS))
        elif below.get(item):
            own = states.resolve("", decisions=decided, thread=waits.get(item))
            state = (
                own if own.own else states.rollup([state_of(c) for c in below[item]])
            )
        else:
            state = states.resolve(
                Word.parse(row["state"]),
                row["reason"] or "",
                row["why"] or "",
                times.get(item, ""),
                decided,
                waits.get(item),
                states.linked_mrs(store, links, item),
                unread.get(item),
            )
        found[item] = state
        return state

    out = {item: states.encode(state_of(item)) for item in sorted(todo)}
    own = states.resolve(
        "", decisions=tuple(asked.get("", ())), thread=waits.get(project)
    )
    if not own.own:
        own = states.rollup([state_of(c) for c in below.get(0, [])])
    out[project] = states.encode(own)
    return out
