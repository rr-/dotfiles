from __future__ import annotations

import subprocess
import tomllib
import unittest

from support import ROOT, StoreCase, seed
from track import config
from track.here import resolve
from track.model import TrackError

PLAN = """# demo

| id | parent | item | size | status |
|----|--------|------|------|--------|
| scene-driver | | Drive scenes | M | wip |
| other | | pr/stg-ecl: ecl same shape | M | todo |
"""


class ConfigTests(StoreCase):
    def config(self) -> config.Config:
        return config.parse(
            {
                "identity": {
                    "private": {
                        "short": "priv",
                        "dirs": [str(self.root / "priv")],
                        "glyphs": {"review": "💋"},
                    },
                    "nordhealth": {
                        "short": "nh",
                        "dirs": [str(self.root / "priv" / "nh")],
                        "states": ["todo", "wip", "qa"],
                        "weekend_pings": False,
                    },
                }
            }
        )

    def test_the_example_parses(self) -> None:
        data = tomllib.loads((ROOT / "config.example.toml").read_text())
        parsed = config.parse(data)
        self.assertEqual(parsed.order(), ["private", "nordhealth"])
        self.assertEqual(parsed.identity("private").glyph("review"), "💋")
        self.assertEqual(parsed.identity("nordhealth").glyph("review"), "👁")
        self.assertFalse(parsed.identity("nordhealth").weekend_pings)

    def test_connectors_are_checked_and_never_hold_tokens(self) -> None:
        base = {"identity": {"nordhealth": {"dirs": []}}}
        good = {"identity": "nordhealth", "kind": "linear", "token_cmd": "pass x"}
        parsed = config.parse({**base, "connector": {"j": good}})
        self.assertEqual(parsed.connectors["j"].access, "read")
        for bad in (
            {**good, "token": "secret"},
            {**good, "access": "admin"},
            {**good, "kind": "trello"},
            {**good, "identity": "nobody"},
        ):
            with self.subTest(bad), self.assertRaises(TrackError):
                config.parse({**base, "connector": {"j": bad}})

    def test_no_file_means_private_only(self) -> None:
        self.assertEqual(config.load(self.root / "missing.toml").order(), ["private"])

    def test_the_closest_folder_wins(self) -> None:
        parsed = self.config()
        (self.root / "priv" / "nh" / "x").mkdir(parents=True)
        self.assertEqual(parsed.identity_for(self.root / "priv").name, "private")
        self.assertEqual(
            parsed.identity_for(self.root / "priv/nh/x").name, "nordhealth"
        )
        self.assertIsNone(parsed.identity_for(self.root))

    def test_here_goes_from_folder_to_branch_item(self) -> None:
        repo = self.root / "priv" / "repo"
        repo.mkdir(parents=True)
        seed(self.store, "demo", PLAN, repos=[str(repo)])
        git = ["git", "-C", str(repo)]
        subprocess.run([*git, "init", "-q", "-b", "pr/scene-driver"], check=True)
        found = resolve(self.store, self.config(), repo)
        self.assertEqual(found.identity.name if found.identity else "", "private")
        self.assertEqual((found.project, found.ticket), ("demo", "scene-driver"))
        subprocess.run([*git, "checkout", "-q", "-b", "pr/stg-ecl"], check=True)
        self.assertEqual(resolve(self.store, self.config(), repo).ticket, "other")
        self.assertIsNone(resolve(self.store, self.config(), self.root).project)


if __name__ == "__main__":
    unittest.main()
