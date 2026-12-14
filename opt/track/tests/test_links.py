"""An item's links: their order, the one `o` opens, URLs attached by hand."""

from __future__ import annotations

import dataclasses
import sqlite3
import tempfile
from pathlib import Path

from test_remote import CFG, GITLAB, LINEAR, mr, ticket

from support import StoreCase, seed
from track import links
from track import remote as rem
from track.model import TrackError
from track.store import SCHEMA_VERSION, SqliteStore

PLAN = (
    "# oth\n\n| id | parent | item | size | status |\n|---|---|---|---|---|\n"
    "| grp | | Group | M | todo |\n"
    "| stg-ecl | grp | E | M | wip |\n"
    "| solo | | S | S | todo |\n"
)
URL = "https://gitlab.com/group/repo/-/merge_requests/"


class LinksTests(StoreCase):
    def setUp(self) -> None:
        super().setUp()
        seed(self.store, "oth", PLAN)
        self.store.db.execute("UPDATE items SET identity = 'nordhealth'")

    def urls(self, item: int) -> list[tuple[str, str]]:
        return [(link.kind, link.url) for link in links.of(self.store, item)]

    def test_a_remote_ticket_lists_itself_then_its_mrs(self) -> None:
        tid, _ = rem.write(self.store, CFG, LINEAR, ticket())
        old = dataclasses.replace(mr(11, state="merged"), updated="2026-11-01")
        rem.write(self.store, CFG, GITLAB, old)
        rem.write(self.store, CFG, GITLAB, mr(12))
        got = links.of(self.store, tid)
        self.assertEqual(
            [(link.kind, link.url) for link in got],
            [
                ("own", "https://linear.app/x/issue/ENT-4391"),
                ("child", URL + "12"),
                ("child", URL + "11"),
            ],
        )
        self.assertEqual(links.main(got).url, "https://linear.app/x/issue/ENT-4391")
        mid = rem.find(self.store, "!12")["id"]
        # The MR's own URL first, its ticket after.
        self.assertEqual(
            self.urls(mid),
            [("own", URL + "12"), ("ticket", "https://linear.app/x/issue/ENT-4391")],
        )

    def test_o_on_a_local_group_opens_its_live_pr(self) -> None:
        rem.write(self.store, CFG, GITLAB, mr(5, source_branch="pr/stg-ecl"))
        merged = mr(4, source_branch="x/stg-ecl", state="merged")
        rem.write(self.store, CFG, GITLAB, merged)
        group = self.store.item_id("oth", "grp")
        got = links.of(self.store, group)
        self.assertEqual(links.main(got).url, URL + "5")
        self.assertEqual([link.live for link in got], [True, False])
        # With nothing live, an attached URL comes before a finished PR.
        rem.write(
            self.store, CFG, GITLAB, mr(5, source_branch="pr/stg-ecl", state="closed")
        )
        links.attach(self.store, "oth/grp", "https://example.com/doc", "the doc")
        got = links.of(self.store, group)
        self.assertEqual(links.main(got).line(), "the doc  https://example.com/doc")
        self.assertEqual(got[-1].kind, "attached")

    def test_a_handed_off_branch_links_its_pr(self) -> None:
        solo = self.store.item_id("oth", "solo")
        self.store.links.add(solo, "kuu/odd-name", "branch")
        rem.write(self.store, CFG, GITLAB, mr(7, source_branch="kuu/odd-name"))
        self.assertEqual(links.main(links.of(self.store, solo)).url, URL + "7")
        # A default branch names no ticket.
        self.store.links.add(solo, "main", "branch")
        rem.write(self.store, CFG, GITLAB, mr(8, source_branch="main"))
        self.assertNotIn(URL + "8", [u for _, u in self.urls(solo)])

    def test_attach_a_url_then_a_synced_one_links_the_item(self) -> None:
        rem.link(self.store, "oth/solo", "https://github.com/a/b/issues/3")
        solo = self.store.item_id("oth", "solo")
        links.attach(self.store, "oth/solo", "https://github.com/a/b/issues/3", "issue")
        self.assertEqual(
            [link.line() for link in links.of(self.store, solo)],
            ["issue  https://github.com/a/b/issues/3"],
        )
        tid, _ = rem.write(self.store, CFG, LINEAR, ticket("ENT-9"))
        rem.link(self.store, "oth/solo", "https://linear.app/x/issue/ENT-9")
        self.assertEqual(rem.graph(self.store).of(solo), {tid})
        self.assertEqual(
            self.urls(solo)[0], ("ticket", "https://linear.app/x/issue/ENT-9")
        )
        rem.unlink(self.store, "oth/solo", "https://github.com/a/b/issues/3")
        self.assertEqual(len(self.urls(solo)), 1)
        with self.assertRaises(TrackError):
            links.detach(self.store, "oth/solo", "https://github.com/a/b/issues/3")
        with self.assertRaises(TrackError):
            links.attach(self.store, "oth/solo", "not a url")

    def test_a_remote_url_no_sync_saw_is_attached(self) -> None:
        found = dataclasses.replace(ticket(), links=("https://github.com/a/b/pull/1",))
        tid, _ = rem.write(self.store, CFG, LINEAR, found)
        self.assertEqual(
            self.urls(tid)[-1], ("attached", "https://github.com/a/b/pull/1")
        )

    def test_the_live_view_ranks_live_prs_by_whose_move(self) -> None:
        from track import live

        tid, _ = rem.write(self.store, CFG, LINEAR, ticket())
        rem.write(self.store, CFG, GITLAB, mr(1, reviewers=[]))
        rem.write(self.store, CFG, GITLAB, mr(2, pipeline="failed"))
        got = live.item_links(self.store, CFG, "@nh-linear", "ENT-4391")
        self.assertEqual([link.url for link in got][1:], [URL + "2", URL + "1"])
        self.assertEqual(got[0].item, tid)

    def test_nothing_linked_opens_nothing(self) -> None:
        self.assertIsNone(
            links.main(links.of(self.store, self.store.item_id("oth", "solo")))
        )


class MigrationTests(StoreCase):
    def test_version_9_adds_link_titles_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "inbox.sqlite"
            SqliteStore(path).close()
            db = sqlite3.connect(path)
            db.execute("ALTER TABLE links DROP COLUMN title")
            db.execute("PRAGMA user_version=7")
            db.commit()
            db.close()
            for _ in range(2):
                store = SqliteStore(path)
                columns = {r[1] for r in store.db.execute("PRAGMA table_info(links)")}
                version = store.db.execute("PRAGMA user_version").fetchone()[0]
                store.db.execute("PRAGMA user_version=7")  # the column stays
                store.close()
                self.assertIn("title", columns)
            self.assertEqual(version, SCHEMA_VERSION)


def test_a_local_ticket_shows_its_merge_request(store) -> None:
    # A local ticket's panel had status and notes only, no MR.
    from track import show
    from track.tui.render import facts_markdown

    seed(store, "oth", PLAN)
    store.db.execute("UPDATE items SET identity = 'nordhealth'")
    rem.write(store, CFG, GITLAB, mr(12))
    rem.link(store, "oth/solo", "group/repo!12")
    row = store.item(store.item_id("oth", "solo"))
    facts = dict(show.local_facts(store, row))
    assert facts["kind"] == "local ticket · plan oth"
    assert facts["state"] == "todo"
    assert facts["size"] == "S"
    assert "approvals" in facts["repo!12"]
    assert facts[""].startswith(URL)
    drawn = facts_markdown(show.local_facts(store, row))
    assert "**repo!12**" in drawn
    assert f"`{URL}12" in drawn


def test_a_forge_item_says_what_it_is_and_who_syncs_it(store) -> None:
    from track import show

    mr_id, _ = rem.write(store, CFG, GITLAB, mr(12))
    ticket_id, _ = rem.write(store, CFG, LINEAR, ticket())
    assert show.kind_of(store.item(mr_id)) == "merge request · nh-gitlab"
    assert show.kind_of(store.item(ticket_id)) == "ticket · nh-linear"
    assert ("kind", "merge request · nh-gitlab") in show.facts(
        store, CFG, store.item(mr_id)
    )
