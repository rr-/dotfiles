"""Derived state on each item's row (derive.py): after every kind of write
the stored state, place and burial equal what a look works out from
scratch, and so does every view the live view reads from them."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_remote import CFG, GITLAB, LINEAR, mr, ticket

from support import Store, seed
from track import changes, config, live, messages, tabs, tree
from track import remote as rem
from track import state as states
from track.store import DERIVED_COLUMNS

PLAN = """# demo

| id | parent | item  | size | status | decomp |
|----|--------|-------|------|--------|--------|
| a  |        | Alpha | S    | user   |        |
| b  |        | Beta  | M    | todo   |        |
| c  | b      | Gamma | S    | agent  |        |
"""


@dataclasses.dataclass
class World:
    store: Store
    tmp: Path
    mr: int  # group/repo!12, on ENT-4391's branch
    ticket: int  # ENT-4391
    other: int  # ENT-7, no change request


@pytest.fixture
def world(store: Store, tmp_path: Path) -> Iterator[World]:
    seed(store, "demo", PLAN)
    mr_id, _ = rem.write(store, CFG, GITLAB, mr())
    ticket_id, _ = rem.write(store, CFG, LINEAR, ticket())
    other_id, _ = rem.write(store, CFG, LINEAR, ticket("ENT-7"))
    rem.write(store, CFG, GITLAB, mr(13, source_branch="other", role=["reviewer"]))
    yield World(store, tmp_path, mr_id, ticket_id, other_id)


def placed(store: Store) -> dict[int, tuple]:
    """Each live item's place, worked out from scratch as derive stores it."""
    cfg = config.load()
    links = rem.find_graph(store)
    parents = tree.Parents(store, cfg, links)
    router = tabs.Router(store, cfg, links, parents)
    out = {}
    for row in store.items.live():
        up = parents.of(row["id"])
        out[row["id"]] = (
            up if isinstance(up, int) else None,
            up if isinstance(up, str) else None,
            router.tab(row),
            router.project(row) if rem.is_remote(row) else None,
            int(up in links.of(row["id"])),
            json.dumps(sorted(links.of(row["id"]))),
        )
    return out


def scratch(store: Store, path: Path) -> Store:
    """A copy of the store with every derived column cleared: its readers
    work everything out."""
    path.unlink(missing_ok=True)
    store.copy_to(path)
    db = sqlite3.connect(path)
    db.execute(
        "UPDATE items SET " + ", ".join(f"{c} = NULL" for c, _ in DERIVED_COLUMNS)
    )
    db.execute("DELETE FROM meta WHERE key = ?", (states.DERIVED_CONFIG,))
    db.commit()
    db.close()
    return Store(path)


def views(store: Store) -> list:
    """What the live view shows: tabs, NOW plain and in focus mode, each
    project tab and each catch-all."""
    cfg = config.load()
    out: list = []
    for buried in (False, True):
        listed = tabs.tabs(store, cfg, buried)
        out.append(listed)
        for focus in (None, {"demo"}, {"nordhealth"}):
            out.append(live.now_lines(store, cfg, None, buried, focus))
        for tab in listed[1:]:
            if tab.kind == "project":
                out.append(live.tab_snapshot(store, cfg, tab, buried))
            else:
                found = tabs.catch_groups(store, cfg, tab.identity, buried)
                out.append(live.lines_of(cfg, found))
    return out


def assert_current(world: World) -> None:
    store, cfg = world.store, config.load()
    links = rem.find_graph(store)
    stored = store.items.states()
    for id, found in states.work_out_remote(store, cfg, None, links).items():
        assert states.decode_remote(stored[id]) == found, id
    for name in store.projects():
        own, leaves = states.work_out_project(store, name, links)
        assert states.decode(stored[store.item_id(name, "")]) == own
        for leaf in leaves:
            assert states.decode(stored[leaf.item]) == leaf.state, leaf.slug
    kept = {r["id"]: tuple(r[1:]) for r in store.items.placements()}
    assert kept == placed(store)
    graves = {r["item"] for r in store.events.last_burials() if r["kind"] == "bury"}
    assert store.items.buried() == graves
    assert states.stored(store, cfg)
    other = scratch(store, world.tmp / "scratch.sqlite")
    try:
        assert not states.stored(other, cfg)
        assert views(store) == views(other)
    finally:
        other.close()


def test_the_first_write_stores_everything(world: World) -> None:
    assert_current(world)


def test_a_status_change_follows(world: World) -> None:
    store = world.store
    changes.set_status(store, store.load("demo"), "c", "user", "review", "look")
    assert_current(world)


def test_a_link_and_an_unlink_follow_many_to_many(world: World) -> None:
    store = world.store
    rem.link(store, "group/repo!12", "ENT-7")
    assert_current(world)
    rem.unlink(store, "group/repo!12", "ENT-4391")
    assert_current(world)
    rem.unlink(store, "group/repo!12", "ENT-7")
    assert_current(world)


def test_a_change_request_and_a_local_ticket_link(world: World) -> None:
    rem.link(world.store, "group/repo!12", "demo/a")
    assert_current(world)


def test_a_sync_update_follows(world: World) -> None:
    rem.write(world.store, CFG, GITLAB, mr(state="merged"))
    assert_current(world)
    rem.write(world.store, CFG, LINEAR, ticket(status="Done", status_type="completed"))
    assert_current(world)


def test_a_message_follows(world: World) -> None:
    messages.post(world.store, world.ticket, "over to you")
    assert_current(world)


def test_a_bury_and_an_unbury_follow(world: World) -> None:
    rem.bury(world.store, "ENT-4391")
    assert world.ticket in (world.store.items.buried() or set())
    assert_current(world)
    rem.unbury(world.store, "ENT-4391")
    assert_current(world)


def test_placing_by_hand_follows(world: World) -> None:
    changes.move_under(world.store, "ENT-7", "demo/a")
    assert_current(world)


def test_a_delete_follows(world: World) -> None:
    store = world.store
    changes.delete(store, store.load("demo"), ["a"])
    assert_current(world)


def test_a_sessions_write_records_nothing(world: World) -> None:
    store = world.store
    before = store.db.execute("SELECT * FROM items ORDER BY id").fetchall()
    with store.atomic():
        store.sessions.save(
            "s1",
            "claude",
            "kuu",
            "",
            "",
            "",
            None,
            "/tmp",
            "",
            None,
            "",
            "working",
            "",
            "2026-12-14T12:00:00",
        )
        assert not store.touched_any()
        store.sessions.touch("s1", "working", "2026-12-14T12:01:00", "tool")
        assert not store.touched_any()
    after = store.db.execute("SELECT * FROM items ORDER BY id").fetchall()
    assert [tuple(r) for r in before] == [tuple(r) for r in after]


def test_a_reader_inside_a_write_works_out_what_it_changed(world: World) -> None:
    # Until the commit follows, the stored burial is the old one.
    store = world.store
    with store.atomic():
        rem.bury(store, "ENT-4391")
        assert store.pending()
        assert world.ticket in rem.find_buried(store)
        assert not states.stored(store, config.load())


def test_a_write_that_did_not_follow_is_caught_and_mended(world: World) -> None:
    # An older track still running during an upgrade writes without the hook.
    store, cfg = world.store, config.load()
    assert states.stored(store, cfg)
    item = store.item_id("demo", "b")
    old = sqlite3.connect(store.path)
    old.execute("UPDATE items SET state = 'hold' WHERE id = ?", (item,))
    old.execute(
        "INSERT INTO events (item, kind, payload, at, actor)"
        " VALUES (?, 'status', '{}', '2026-12-14T13:00:00', 'agent')",
        (item,),
    )
    old.commit()
    old.close()
    assert not states.stored(store, cfg)
    changes.note(store, store.load("demo"), "a", "next", "Notes")
    assert states.stored(store, cfg)
    assert_current(world)
