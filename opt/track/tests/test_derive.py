"""Derived state on each item's row (derive.py): after every kind of write
the stored state, place and burial equal what a look works out from
scratch, and so does every view the live view reads from them."""

from __future__ import annotations

import ast
import dataclasses
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_remote import CFG, GITLAB, LINEAR, mr, ticket

from support import Store, seed
from track import changes, config, derive, live, messages, paths, tabs, tree
from track import remote as rem
from track import state as states
from track import store as track_store
from track.store import DERIVE_ERROR, DERIVED_COLUMNS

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


def broken(monkeypatch: pytest.MonkeyPatch, strict: bool) -> None:
    """Makes every follow fail, as a derive bug or a version mixed in under
    a running process would, until the test sets derive.follow back."""

    def follow(*args, **kwargs):
        raise AttributeError("module 'track.remote' has no attribute 'Near'")

    monkeypatch.setattr(derive, "follow", follow)
    monkeypatch.setattr(track_store, "STRICT", strict)


def test_a_failed_follow_keeps_the_write_and_marks_it_stale(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, cfg = world.store, config.load()
    mended = derive.follow
    broken(monkeypatch, strict=False)
    before = store.events.last_id()
    changes.note(store, store.load("demo"), "a", "kept", "Notes")
    assert store.events.last_id() > before
    assert not states.stored(store, cfg)
    assert "Near" in store.sync.meta(DERIVE_ERROR)
    assert "Near" in paths.derive_log().read_text()
    assert "derived state stale" in live.sync_line(store, cfg, None)
    # Fixed, the next write refreshes everything and clears the mark.
    monkeypatch.setattr(derive, "follow", mended)
    changes.note(store, store.load("demo"), "a", "next", "Notes")
    assert states.stored(store, cfg)
    assert not store.sync.meta(DERIVE_ERROR)
    assert "stale" not in live.sync_line(store, cfg, None)
    assert_current(world)


def test_a_failed_follow_fails_the_write_in_strict_mode(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = world.store
    broken(monkeypatch, strict=True)
    before = store.events.last_id()
    with pytest.raises(AttributeError, match="Near"):
        changes.note(store, store.load("demo"), "a", "lost", "Notes")
    assert store.events.last_id() == before
    assert not store.sync.meta(DERIVE_ERROR)


@pytest.mark.parametrize("entry", ["cli.py", "mcp.py"])
def test_long_running_entry_points_load_derive_at_start(entry: str) -> None:
    # Loaded later, a deploy under a running process mixes two versions.
    tree_ = ast.parse((Path(derive.__file__).parent / entry).read_text())
    assert any(
        isinstance(node, ast.ImportFrom)
        and node.level == 1
        and any(name.name == "derive" for name in node.names)
        for node in tree_.body
    )


# What a follow must reach besides the items a write touched


def test_a_ticket_arriving_takes_the_tickets_that_name_it_parent(world: World) -> None:
    store = world.store
    child, _ = rem.write(store, CFG, LINEAR, ticket("ENT-8", parent="ENT-9"))
    assert_current(world)
    parent, _ = rem.write(store, CFG, LINEAR, ticket("ENT-9"))
    assert store.item(child)["up_item"] == parent
    assert_current(world)


def test_a_deleted_parent_lets_what_was_under_it_climb(world: World) -> None:
    store = world.store
    rem.write(store, CFG, LINEAR, ticket("ENT-8", parent="ENT-9"))
    parent, _ = rem.write(store, CFG, LINEAR, ticket("ENT-9"))
    b = store.item_id("demo", "b")
    for item in (parent, b):
        with store.atomic():
            store.db.execute(
                "UPDATE items SET deleted = '2026-12-14T12:00:00' WHERE id = ?", (item,)
            )
        assert_current(world)
    with store.atomic():
        store.db.execute("UPDATE items SET deleted = NULL WHERE id = ?", (b,))
    assert_current(world)


def test_nesting_and_retiring_a_project_follow(world: World) -> None:
    store = world.store
    rem.link(store, "group/repo!12", "demo/a")
    changes.new_project(store, "outer", [])
    assert_current(world)
    with store.atomic():
        store.db.execute(
            "UPDATE items SET parent = ? WHERE kind = 'project' AND slug = 'demo'",
            (store.item_id("outer", ""),),
        )
    assert_current(world)
    changes.retire(store, "outer")
    assert_current(world)
    changes.revive(store, "outer")
    assert_current(world)


def test_an_unlinked_change_request_stays_unlinked_through_a_sync(world: World) -> None:
    store = world.store
    rem.unlink(store, "group/repo!12", "ENT-4391")
    assert_current(world)
    rem.write(store, CFG, GITLAB, mr(state="merged"))
    assert world.ticket not in rem.find_graph(store).of(world.mr)
    assert_current(world)


def test_a_move_carries_what_sits_below(world: World) -> None:
    store = world.store
    changes.move_under(store, "ENT-4391", "demo/c")
    assert_current(world)
    changes.new_project(store, "other", [])
    changes.move_under(store, "demo/b", "other")
    assert store.item(world.mr)["routed"] == "other"
    assert_current(world)


def test_a_group_follows_a_child_leaving_it(world: World) -> None:
    # Written to the row alone: the plan's save would touch the group too.
    store = world.store
    with store.atomic():
        store.db.execute(
            "UPDATE items SET parent = ? WHERE id = ?",
            (store.item_id("demo", "a"), store.item_id("demo", "c")),
        )
    assert_current(world)


def test_a_leaf_s_thread_rolls_up_to_its_group_and_project(world: World) -> None:
    store = world.store
    changes.set_status(store, store.load("demo"), "a", "todo", "", "")
    messages.post(store, store.item_id("demo", "c"), "over to you")
    assert_current(world)


def test_a_change_request_s_thread_reaches_its_ticket(world: World) -> None:
    messages.post(world.store, world.mr, "over to you")
    assert_current(world)
