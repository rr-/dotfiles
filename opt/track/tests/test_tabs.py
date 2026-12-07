"""Tabs: nesting, routing, the catch-all's headings, the done fold."""

from __future__ import annotations

import unittest

import pytest

from support import StoreCase, seed
from track import cli, config, tabs
from track.model import TrackError
from track.tui.model import NowLine, fold

CFG = config.parse(
    {
        "identity": {"private": {}, "nordhealth": {}},
        "connector": {
            "priv-github": {"identity": "private", "kind": "github"},
        },
        "project": {
            "trx": {
                "identity": "private",
                "match": [{"connector": "priv-github", "repo": "LostArtefacts/TRX*"}],
            },
            "tr05": {"under": "trx"},
        },
    }
)


class ConfigTests(unittest.TestCase):
    def test_projects_parse_and_are_checked(self) -> None:
        self.assertEqual(CFG.projects["tr05"].under, "trx")
        self.assertTrue(CFG.projects["trx"].claims("priv-github", "LostArtefacts/TRX"))
        self.assertFalse(CFG.projects["trx"].claims("priv-github", "o/other"))
        with self.assertRaisesRegex(TrackError, "no connector"):
            config.parse({"project": {"x": {"match": {"connector": "gone"}}}})
        with self.assertRaisesRegex(TrackError, "cycle"):
            config.parse({"project": {"a": {"under": "b"}, "b": {"under": "a"}}})


class TabTests(StoreCase):
    def test_top_level_projects_and_catch_alls_are_tabs(self) -> None:
        self.store.create("tr05", [], owner="kuu")
        self.store.create("th04", [], owner="koko")
        self.store.create("th05", [], under="th04")
        found = [(t.name, t.kind, t.owner) for t in tabs.tabs(self.store, CFG)]
        self.assertEqual(
            found,
            [
                ("NOW", "now", ""),
                ("th04", "project", "koko"),
                ("trx", "project", ""),
                ("misc", "catch", ""),
                ("nordhealth", "catch", ""),
            ],
        )
        self.assertEqual(tabs.top_of(self.store, CFG, "th05"), "th04")
        self.assertEqual(tabs.top_of(self.store, CFG, "tr05"), "trx")

    def test_a_match_routes_a_pull_request_into_its_tab(self) -> None:
        row = {"source": "priv-github", "ext_key": "LostArtefacts/TRX#12"}
        self.assertEqual(tabs.matched(CFG, row), "trx")  # type: ignore[arg-type]
        row["ext_key"] = "o/other#3"
        self.assertIsNone(tabs.matched(CFG, row))  # type: ignore[arg-type]


class HeadingTests(unittest.TestCase):
    def test_a_ticket_with_no_linear_project_goes_under_its_team(self) -> None:
        self.assertEqual(tabs.heading({}, "ENT-4391"), ("ENT · no project", ""))
        self.assertEqual(
            tabs.heading({"project": "[CVS] Legal", "target": "2027-03-31"}, "QA-1"),
            ("[CVS] Legal", "2027-03-31"),
        )

    def test_finished_tickets_all_show(self) -> None:
        # The user buries finished rows by hand: none fold into … N done.
        lines = [
            NowLine("🔴", "nh", "@l", "A-1", "live", "", group="g"),
            NowLine("🟢", "nh", "@l", "A-2", "done", "", group="g", settled=True),
            NowLine(
                "🟢", "nh", "@g", "r!1", "mr", "", group="g", depth=1, settled=True
            ),
            NowLine("🟢", "nh", "@l", "A-3", "done", "", group="g", settled=True),
        ]
        shown = fold(lines, set())
        self.assertEqual([ln.text for ln in shown], ["live", "done", "mr", "done"])
        self.assertFalse(any("…" in ln.text for ln in shown))


def test_a_project_named_like_the_catch_all_is_one_tab_holding_both(store) -> None:
    # The user asked to move a ticket "to misc": the catch-all tab, which
    # had no plan. A misc project now is that tab, plan and stray items.
    from test_remote import CFG, GITLAB, mr

    from support import seed
    from track import live
    from track import remote as rem
    from track import tabs as tabs_

    seed(
        store,
        "nordhealth",
        "# nordhealth\n\n| id | parent | item | size | status |\n"
        "|---|---|---|---|---|\n| odd-job | | Odd | S | todo |\n",
    )
    store.db.execute("UPDATE items SET identity = 'nordhealth'")
    rem.write(store, CFG, GITLAB, mr(12))  # claimed by no project
    found = [t for t in tabs_.tabs(store, CFG) if t.name == "nordhealth"]
    assert [t.kind for t in found] == ["project"]
    ids = [t.id for t in live.tab_snapshot(store, CFG, found[0]).tickets]
    assert "odd-job" in ids
    assert "@group/repo!12" in ids


def test_a_catch_alls_name_focuses_its_tab() -> None:
    # track nordhealth said "no project nordhealth", though the tab bar
    # shows a nordhealth tab: only projects could be focused.
    from test_remote import CFG

    from track import live
    from track.tabs import Tab

    assert live.catch_identity(CFG, "nordhealth") == "nordhealth"
    assert live.catch_identity(CFG, "misc") == "private"
    assert live.catch_identity(CFG, "nope") is None
    found = [
        Tab("NOW", "now", count=4),
        Tab("demo", "project", "private", "kuu", ("demo",), 1),
        Tab("nordhealth", "catch", "nordhealth", count=3),
    ]
    focused = live.focused_tabs(found, "nordhealth")
    assert [t.name for t in focused] == ["NOW", "nordhealth"]
    assert focused[0].count == 3


def test_several_names_focus_their_tabs_together() -> None:
    # track oth-refactors th04: two projects of one repository, side by side.
    from track import live
    from track.tabs import Tab

    found = [
        Tab("NOW", "now", count=6),
        Tab("one", "project", "private", "kuu", ("one",), 2),
        Tab("two", "project", "private", "koko", ("two",), 3),
        Tab("three", "project", "private", "", ("three",), 1),
    ]
    focused = live.focused_tabs(found, {"one", "two"})
    assert [t.name for t in focused] == ["NOW", "one", "two"]
    assert focused[0].count == 5


def test_track_prints_several_projects(store, capsys) -> None:
    table = "| id | parent | item | size | status |\n|---|---|---|---|---|\n"
    seed(store, "one", f"# one\n\n{table}| a | | A | M | todo |\n")
    seed(store, "two", f"# two\n\n{table}| b | | B | M | todo |\n")
    cli.main(["one", "two", "--plain"], store)
    out = capsys.readouterr().out
    assert "⚪ a M" in out and "⚪ b M" in out
    # An unknown name fails before anything prints.
    with pytest.raises((TrackError, SystemExit)):
        cli.main(["one", "nope", "--plain"], store)
    assert "⚪ a M" not in capsys.readouterr().out
