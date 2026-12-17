"""Background sync: isolation, cursors, stale and dangling items, the lock."""

from __future__ import annotations

import datetime
import json
import time
from typing import Any
from unittest import mock

from test_remote import CFG, mr, ticket

from support import StoreCase, remote_now
from track import cli, sync
from track import remote as rem
from track.model import TrackError


class FakeAdapter:
    def __init__(self, items: list, refreshable: dict | None = None) -> None:
        self.items = items
        self.refreshable = refreshable or {}
        self.since: list[str | None] = []
        self.refreshed: list[str] = []

    def fetch(self, since: str | None):
        self.since.append(since)
        yield from self.items

    def cursor(self) -> str:
        return "cursor-1"

    def refresh(self, key: str):
        self.refreshed.append(key)
        return self.refreshable.get(key)

    def owns(self, key: str) -> bool:
        return key in self.refreshable or "merge_requests" in key


class Broken:
    def fetch(self, since: str | None):
        raise TrackError("connector nh-linear: token_cmd failed")


class SyncTests(StoreCase):
    def test_one_failing_connector_never_stops_the_rest(self) -> None:
        gitlab = FakeAdapter([mr()])
        adapters: dict[str, Any] = {"nh-gitlab": gitlab, "nh-linear": Broken()}
        results = sync.run(self.store, CFG, factory=lambda c: adapters[c.name])
        self.assertEqual(results["nh-gitlab"], "1 new")
        self.assertIn("token_cmd failed", results["nh-linear"])
        state = sync.states(self.store)
        self.assertEqual(state["nh-gitlab"]["cursor"], "cursor-1")
        self.assertIsNone(state["nh-gitlab"]["last_error"])
        self.assertIn("token_cmd failed", state["nh-linear"]["last_error"])
        status = sync.status(self.store, CFG)
        self.assertEqual(list(status["errors"]), ["nh-linear"])
        self.assertTrue(status["last_ok"])
        # The next run starts at the cursor, and a fixed token clears the error.
        adapters["nh-linear"] = FakeAdapter([ticket()])
        sync.run(self.store, CFG, factory=lambda c: adapters[c.name])
        self.assertEqual(gitlab.since, [None, "cursor-1"])
        self.assertEqual(sync.status(self.store, CFG)["errors"], {})

    def test_stale_open_items_are_fetched_again(self) -> None:
        rem.write(self.store, CFG, CFG.connectors["nh-gitlab"], mr())
        rem.write(self.store, CFG, CFG.connectors["nh-gitlab"], mr(13, state="merged"))
        old = (datetime.datetime.now() - datetime.timedelta(hours=1)).isoformat()
        self.store.db.execute("UPDATE items SET synced_at = ?", (old,))
        gitlab = FakeAdapter([], {"group/repo!12": mr(pipeline="failed")})
        sync.run(self.store, CFG, only="nh-gitlab", factory=lambda c: gitlab)
        self.assertEqual(gitlab.refreshed, ["group/repo!12"])
        self.assertEqual(
            rem.remote_of(rem.need(self.store, "!12"))["pipeline"], "failed"
        )

    def test_linked_items_no_sync_saw_are_fetched_by_key(self) -> None:
        url = "https://gitlab.com/group/repo/-/merge_requests/12"
        linked = ticket()
        linked = type(linked)(**{**linked.__dict__, "links": (url,)})
        gitlab = FakeAdapter([], {url: mr()})
        adapters = {"nh-gitlab": gitlab, "nh-linear": FakeAdapter([linked])}
        results = sync.run(self.store, CFG, factory=lambda c: adapters[c.name])
        self.assertIn("1 linked", results["nh-gitlab"])
        self.assertIsNotNone(rem.find(self.store, "!12"))
        # A key nothing answers to is not asked for again the same day.
        gone = FakeAdapter([], {})
        gone.owns = lambda key: True  # type: ignore[method-assign]
        self.store.links.add(rem.need(self.store, "!12")["id"], "key:NOPE-1", "key")
        sync.run(self.store, CFG, only="nh-linear", factory=lambda c: gone)
        sync.run(self.store, CFG, only="nh-linear", factory=lambda c: gone)
        self.assertEqual(gone.refreshed.count("NOPE-1"), 1)

    def test_kick_returns_at_once_and_runs_one_at_a_time(self) -> None:
        spawned: list[list[str]] = []
        said = sync.kick(self.store, CFG, "nordhealth", spawn=spawned.append)
        self.assertEqual(said["started"], True)
        self.assertEqual(spawned, [["--run", "-i", "nordhealth"]])
        with sync.held() as got:
            self.assertTrue(got)
            self.assertTrue(sync.running())
            self.assertEqual(
                sync.kick(self.store, CFG, spawn=spawned.append)["already_running"],
                True,
            )
            self.assertEqual(sync.run(self.store, CFG), {"sync": "already running"})
        self.assertFalse(sync.running())
        with self.store.atomic():
            self.store.sync.set_meta("sync_finished", sync.now())
        said = sync.kick(self.store, CFG, force=False, spawn=spawned.append)
        self.assertEqual(said["reason"], "synced recently")
        self.assertEqual(
            sync.kick(self.store, cli_config(), spawn=spawned.append)["reason"],
            "no connectors configured",
        )

    def test_startup_leaves_a_recent_sync_alone(self) -> None:
        spawned: list[list[str]] = []
        ten_ago = datetime.datetime.now() - datetime.timedelta(minutes=10)
        with self.store.atomic():
            self.store.sync.set_meta("sync_finished", ten_ago.isoformat())
        said = sync.kick(
            self.store, CFG, force=False, spawn=spawned.append, age=sync.STARTUP_AGE
        )
        self.assertEqual((said["started"], spawned), (False, []))
        said = sync.kick(self.store, CFG, force=False, spawn=spawned.append)
        self.assertEqual((said["started"], spawned), (True, [["--run"]]))

    def test_refresh_is_inline_and_capped(self) -> None:
        rem.write(self.store, CFG, CFG.connectors["nh-gitlab"], mr())
        fresh = FakeAdapter([], {"group/repo!12": mr(approved=True)})
        done = sync.refresh(self.store, CFG, "!12", factory=lambda c: fresh)
        self.assertEqual(done["what"], "changed")

        class Slow:
            def refresh(self, key: str):
                time.sleep(2)

        with self.assertRaisesRegex(TrackError, "no answer"):
            sync.refresh(self.store, CFG, "!12", timeout=0.1, factory=lambda c: Slow())
        with self.assertRaisesRegex(TrackError, "no connector"):
            sync.refresh(self.store, CFG, "what/ever")

    def test_refresh_lands_the_tickets_a_merge_finished(self) -> None:
        rem.write(self.store, CFG, CFG.connectors["nh-gitlab"], mr())
        fresh = FakeAdapter([], {"group/repo!12": mr(state="merged")})
        with mock.patch.object(rem, "landed", return_value=["oth/t"]) as landed:
            done = sync.refresh(self.store, CFG, "!12", factory=lambda c: fresh)
        landed.assert_called_once_with(self.store)
        self.assertEqual(done["landed"], ["oth/t"])

    def test_new_items_land_in_now(self) -> None:
        sync.run(
            self.store, CFG, only="nh-gitlab", factory=lambda c: FakeAdapter([mr()])
        )
        self.assertEqual(list(remote_now(self.store, CFG)), ["repo!12"])


def cli_config():
    from track import config

    return config.DEFAULT


class CliTests(StoreCase):
    def test_bury_link_and_show(self) -> None:
        import contextlib
        import io
        from unittest.mock import patch

        rem.write(self.store, CFG, CFG.connectors["nh-gitlab"], mr())
        rem.write(self.store, CFG, CFG.connectors["nh-linear"], ticket("ENT-9"))
        out = io.StringIO()
        with (
            patch("track.cli.Store", lambda *a, **k: self.store),
            patch("track.config.load", lambda: CFG),
            contextlib.redirect_stdout(out),
        ):
            cli.main(["bury", "!12", "not now"])
            cli.main(["link", "!12", "ENT-9"])
            cli.main(["show", "!12"])
        text = out.getvalue()
        self.assertIn("buried repo!12", text)
        self.assertIn("linked !12 and ENT-9", text)
        self.assertIn("## Linked", text)
        self.assertIn("buried: hidden until it changes remotely", text)
        bury = self.store.events.of(rem.need(self.store, "!12")["id"], ("bury",))
        self.assertEqual(json.loads(bury[0]["payload"])["reason"], "not now")


class Owns:
    """An adapter that owns the keys starting with prefix."""

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix

    def owns(self, key: str) -> bool:
        return key.startswith(self.prefix)


def test_a_stray_goes_to_the_connector_that_owns_it(store) -> None:
    # An opentouhou pull request taken by nordhealth's connector before its
    # scope narrowed stayed in the nordhealth tab.
    from test_messages import GITHUB, pr

    nh = CFG.connectors["nh-gitlab"]
    rem.write(store, CFG, nh, pr())
    done = [(nh, Owns("group/")), (GITHUB, Owns("Cirno-Labs/"))]

    said = sync.strays(store, CFG, done)
    assert said == ["Cirno-Labs/opentouhou-cases#2 nh-gitlab → priv-github"]
    row = rem.find(store, "Cirno-Labs/opentouhou-cases#2")
    assert (row["source"], row["identity"]) == ("priv-github", GITHUB.identity)
    assert sync.strays(store, CFG, done) == []


def test_a_stray_with_a_twin_is_deleted(store) -> None:
    from test_messages import GITHUB, pr

    nh = CFG.connectors["nh-gitlab"]
    rem.write(store, CFG, nh, pr())
    rem.write(store, CFG, GITHUB, pr())
    done = [(nh, Owns("group/")), (GITHUB, Owns("Cirno-Labs/"))]
    both = store.db.execute(
        "SELECT source FROM items WHERE ext_key = ? ORDER BY id",
        ("Cirno-Labs/opentouhou-cases#2",),
    ).fetchall()
    assert [r["source"] for r in both] == ["nh-gitlab", "priv-github"]

    sync.strays(store, CFG, done)
    rows = store.db.execute(
        "SELECT source FROM items WHERE ext_key = ? AND deleted IS NULL",
        ("Cirno-Labs/opentouhou-cases#2",),
    ).fetchall()
    assert [r["source"] for r in rows] == ["priv-github"]
