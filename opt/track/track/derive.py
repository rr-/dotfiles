"""Derived state, kept on each item's row and brought up to date by the
write that changes what it follows from (DESIGN.md section 2).

The store's TEMP triggers note what a transaction touched: items, the
projects they sit in, and the refs links name. Before the commit,
follow() works out again every touched item and every item linked to
one (a ticket's state follows its change requests', a change request's
place its tickets'), and every touched project whole (a roll-up follows
its leaves), and stores what changed. A write and its consequences
commit together, so a reader never sees one without the other.
"""

from __future__ import annotations

import json

from . import config, messages, tabs, tree
from . import remote as rem
from . import state as states
from .store import Store

# Writes that can move an item: rows (parents, projects, retiring), links,
# and placing by hand. Notes, handoffs and messages move nothing.
PLACING = {"item", "link", "place"}


def follow(
    store: Store, items: set[int], projects: set[str], refs: set[str], kinds: set[str]
) -> None:
    """Works out again what a transaction touched; everything when the
    config's rules changed since the states were stored."""
    cfg = config.load()
    if not states.derived_for(store, cfg, store.tx_from):
        refresh(store, cfg)
        return
    links = rem.find_graph(store)
    touched = set(items) | {links.index[r] for r in refs if r in links.index}
    near = touched | {o for i in touched for o in links.of(i)}
    rows = store.items.by_ids(near)
    remote = {r["id"] for r in rows if rem.is_remote(r) and r["deleted"] is None}
    projects = set(projects) | {r["project"] for r in rows if not rem.is_remote(r)}
    out: dict[int, tuple] = {}
    if remote:
        worked = states.work_out_remote(store, cfg, remote, links)
        out.update({id: states.encode(*found) for id, found in worked.items()})
    out.update(local(store, projects & set(store.projects()), links))
    store.items.set_states(out)
    store.items.set_buried(set(items))
    if kinds & PLACING:
        place(store, cfg, links)
    store.sync.set_meta(states.DERIVED_UPTO, str(store.events.last_id()))


def refresh(store: Store, cfg: config.Config) -> None:
    """Works out and stores every item's state, under cfg's rules."""
    links = rem.find_graph(store)
    worked = states.work_out_remote(store, cfg, None, links)
    out = {id: states.encode(*found) for id, found in worked.items()}
    out.update(local(store, set(store.projects()), links))
    store.items.set_states(out)
    store.items.set_buried()
    place(store, cfg, links)
    store.sync.set_meta(states.DERIVED_CONFIG, states.fingerprint(cfg))
    store.sync.set_meta(states.DERIVED_UPTO, str(store.events.last_id()))


def place(store: Store, cfg: config.Config, links: rem.Graph) -> None:
    """Works out where every live item sits and stores what moved. An
    item's place follows its ancestors', so one move can carry a whole
    branch: all of them, about as fast as one walk per look used to be."""
    parents = tree.Parents(store, cfg, links)
    router = tabs.Router(store, cfg, links, parents)
    out = {}
    for row in store.items.live():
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
    store.items.set_placements(out)


def local(store: Store, projects: set[str], links: rem.Graph) -> dict[int, tuple]:
    """Each named project's state and its tickets', encoded by item."""
    if not projects:
        return {}
    waits = messages.find_waiting(store)
    unread = messages.find_unread(store)
    out: dict[int, tuple] = {}
    for name in sorted(projects):
        own, leaves = states.work_out_project(store, name, links, waits, unread)
        out[store.item_id(name, "")] = states.encode(own)
        for leaf in leaves:
            if leaf.item:
                out[leaf.item] = states.encode(leaf.state)
    return out
