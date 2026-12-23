"""Buried items over time (graves.py): progress leaves them out, a week-old
bury sinks out of every view but can be dug up, and a 45-day-old one is
deleted for good."""

from __future__ import annotations

import dataclasses
import io

from rich.console import Console
from test_derive import World, assert_current, world  # noqa: F401
from test_remote import CFG, GITLAB, board, mr
from test_tui import ticket

from support import Store, seed
from track import graves, live, text
from track import remote as rem
from track.store import days_ago
from track.tui.app import App
from track.tui.model import Snapshot

PLAN = """# demo
| id | parent | item  | size | status |
|----|--------|-------|------|--------|
| old |      | Old   | S    | done   |
| sub | old  | Sub   | S    | done   |
| live |     | Live  | S    | todo   |
"""


def age(store: Store, item: int, days: int) -> None:
    """Moves the item's newest bury `days` into the past."""
    with store.atomic():
        store.db.execute(
            "UPDATE events SET at = ? WHERE id = (SELECT max(id) FROM events"
            " WHERE item = ? AND kind = 'bury')",
            (days_ago(days), item),
        )
    graves.sink(store)


def ids(store: Store, buried: bool = False) -> list[str]:
    return [t.id for t in live.project_snapshot(store, CFG, "demo", buried).tickets]


def keys(store: Store, buried: bool = False) -> list[str]:
    return [n.ticket for n in board(store, CFG, buried=buried)]


def test_progress_leaves_buried_tickets_out(store: Store) -> None:
    seed(store, "demo", PLAN)
    found = live.project_snapshot(store, CFG, "demo")
    assert (found.done, found.total) == (1, 2)
    rem.bury(store, "demo/old")
    found = live.project_snapshot(store, CFG, "demo")
    assert (found.done, found.total) == (0, 1)
    assert "  0%" in text.summary(store.load("demo"), store=store)


def test_a_week_old_bury_sinks_out_of_every_view(store: Store) -> None:
    seed(store, "demo", PLAN)
    item, _ = rem.write(store, CFG, GITLAB, mr(reviewers=[]))
    rem.bury(store, "!12")
    rem.bury(store, "demo/old")
    assert "group/repo!12" in keys(store, buried=True)
    assert ids(store, buried=True) == ["old", "sub", "live"]
    age(store, item, 8)
    age(store, store.item_id("demo", "old"), 8)
    assert "group/repo!12" not in keys(store, buried=True)
    assert ids(store, buried=True) == ["live"]
    dug = graves.dig_list(store)
    assert "group/repo!12" in dug and "demo/old" in dug
    rem.unbury(store, "!12")
    rem.unbury(store, "demo/old")
    assert "group/repo!12" in keys(store)
    assert ids(store) == ["old", "sub", "live"]
    assert graves.dig_list(store) == "nothing has sunk"


def test_a_sunk_item_comes_back_when_it_changes(store: Store) -> None:
    item, _ = rem.write(store, CFG, GITLAB, mr(reviewers=[]))
    rem.bury(store, "!12")
    age(store, item, 8)
    assert "group/repo!12" not in keys(store, buried=True)
    _, what = rem.write(store, CFG, GITLAB, mr(reviewers=[], head_sha="def"))
    assert what == "resurfaced"
    assert "group/repo!12" in keys(store)


def test_sinking_keeps_the_derived_burial_current(world: World) -> None:  # noqa: F811
    rem.bury(world.store, "ENT-4391")
    age(world.store, world.ticket, 8)
    assert world.store.items.sunk() == {world.ticket}
    assert_current(world)


def test_purge_deletes_a_local_ticket_for_good(store: Store) -> None:
    seed(store, "demo", PLAN)
    rem.bury(store, "demo/old")
    old, sub = store.item_id("demo", "old"), store.item_id("demo", "sub")
    age(store, old, 30)
    assert graves.purge(store) == []
    age(store, old, 46)
    assert graves.purge(store) == ["demo/old", "demo/sub"]
    assert [r["id"] for r in store.load("demo").rows] == ["live"]
    assert store.events.of(old, ("bury",)) == []
    assert store.items.overdue(days_ago(0)) == []
    for gone in (old, sub):
        assert store.item(gone) is None


def test_a_purged_remote_item_stays_gone_until_it_changes(store: Store) -> None:
    item, _ = rem.write(store, CFG, GITLAB, mr(reviewers=[]))
    rem.bury(store, "!12")
    age(store, item, 46)
    assert graves.purge(store) == ["group/repo!12"]
    assert store.item(item) is None
    assert rem.write(store, CFG, GITLAB, mr(reviewers=[])) == (0, "forgotten")
    assert rem.by_key(store, GITLAB.name, "group/repo!12") is None
    _, what = rem.write(store, CFG, GITLAB, mr(reviewers=[], head_sha="def"))
    assert what == "new"
    assert "group/repo!12" in keys(store)


def test_a_refresh_brings_a_purged_item_back(store: Store) -> None:
    item, _ = rem.write(store, CFG, GITLAB, mr(reviewers=[]))
    rem.bury(store, "!12")
    age(store, item, 46)
    graves.purge(store)
    _, what = rem.write(store, CFG, GITLAB, mr(reviewers=[]), revive=True)
    assert what == "new"
    assert store.items.forgotten(GITLAB.name, "group/repo!12") is None


def app_with(tickets: list, act=None) -> tuple[App, list[tuple[str, str, bool]]]:
    calls: list[tuple[str, str, bool]] = []

    def bury(name: str, key: str, down: bool) -> str:
        calls.append((name, key, down))
        return "ok"

    app = App(
        Console(file=io.StringIO(), color_system=None),
        1,
        lambda: ["demo"],
        lambda name: Snapshot("demo", tickets, 0, len(tickets)),
        lambda name, key: "",
        None,
        None,
        bury=bury,
        act=act,
    )
    app.open("demo")
    return app, calls


def test_B_buries_every_finished_row_and_u_puts_them_back() -> None:
    remote = dataclasses.replace(
        ticket("@group/repo!12", "@repo", state="done"),
        home="@nh-gitlab",
        key="group/repo!12",
    )
    app, calls = app_with(
        [
            ticket("done", leaf=False, state="done"),
            ticket("under", "done", 1, state="done"),
            ticket("open"),
            dataclasses.replace(ticket("gone", state="done"), buried=True),
            ticket("@repo", leaf=False, state="done"),
            remote,
        ]
    )
    app.key("B")
    assert calls == [("demo", "done", True), ("@nh-gitlab", "group/repo!12", True)]
    assert app.message == "buried 2"
    app.key("u")
    assert calls[2:] == [
        ("demo", "done", False),
        ("@nh-gitlab", "group/repo!12", False),
    ]


def test_ctrl_b_shows_buried_rows() -> None:
    acted: list[str] = []

    def act(key: str, line: object) -> str:
        acted.append(key)
        return "buried items shown"

    app, _ = app_with([ticket("open")], act)
    app.key("C-b")
    assert acted == ["C-b"]
    assert app.message == "buried items shown"
