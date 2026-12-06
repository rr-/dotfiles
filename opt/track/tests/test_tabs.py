"""Tabs: nesting, routing, the catch-all's headings, the done fold."""

from __future__ import annotations

import unittest

from support import StoreCase
from track import config, tabs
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
