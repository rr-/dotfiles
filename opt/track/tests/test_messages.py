"""Messages the user lands on an item: its state, the inbox and the reply."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from rich.console import Console

from support import StoreCase, seed
from track import config, inbox, messages, reviews, tree
from track import remote as rem
from track import state as states
from track.connectors import RemoteItem
from track.tui.app import App
from track.tui.model import NowLine

CFG = config.parse(
    {
        "identity": {"private": {"short": "priv"}},
        "connector": {"priv-github": {"identity": "private", "kind": "github"}},
    }
)
GITHUB = CFG.connectors["priv-github"]
PLAN = """# demo

| id | parent | item | size | status |
|----|--------|------|------|--------|
| a  |        | A    | M    | todo   |
"""


def pr() -> RemoteItem:
    return RemoteItem(
        "mr",
        "Cirno-Labs/opentouhou-cases#2",
        "Add the cases",
        "https://github.com/Cirno-Labs/opentouhou-cases/pull/2",
        "open",
        "2026-12-01T10:00:00Z",
        ref="opentouhou-cases#2",
        mr={
            "state": "open",
            "pipeline": "success",
            "conflicts": True,
            "role": ["author"],
            "me": "dash",
            "author": "dash",
            "reviewers": [],
        },
    )


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class ForgeRepoTests(StoreCase):
    def test_urls_and_remotes_name_the_same_repository(self) -> None:
        want = "github.com/cirno-labs/opentouhou-cases"
        for url in (
            "https://github.com/Cirno-Labs/opentouhou-cases/pull/2",
            "git@github.com:Cirno-Labs/opentouhou-cases.git",
            "ssh://git@github.com:22/Cirno-Labs/opentouhou-cases",
            "https://github.com/Cirno-Labs/opentouhou-cases.git",
        ):
            self.assertEqual(messages.forge_repo(url), want, url)
        self.assertEqual(
            messages.forge_repo("https://gitlab.com/group/sub/repo/-/merge_requests/1"),
            "gitlab.com/group/sub/repo",
        )
        self.assertEqual(messages.forge_repo("https://linear.app"), "")
        alias = messages.forge_repo("gh-priv:Cirno-Labs/opentouhou-cases")
        self.assertTrue(messages.same_repo(alias, want))
        self.assertFalse(
            messages.same_repo("gitlab.com/cirno-labs/opentouhou-cases", want)
        )


class MessageCase(StoreCase):
    def setUp(self) -> None:
        super().setUp()
        self.item, _ = rem.write(self.store, CFG, GITHUB, pr())
        self.clone = self.root / "clone"
        self.clone.mkdir()
        git(self.clone, "init", "-q", "-b", "main")
        git(
            self.clone,
            "remote",
            "add",
            "origin",
            "git@github.com:Cirno-Labs/opentouhou-cases.git",
        )
        self.elsewhere = self.root / "elsewhere"
        self.elsewhere.mkdir()
        git(self.elsewhere, "init", "-q", "-b", "main")

    def state(self) -> states.State:
        for row, found, _, _ in states.remote_states(self.store, CFG):
            if row["id"] == self.item:
                return found
        raise AssertionError("no state")

    def hook(self, cwd: Path, session: str) -> str:
        payload = json.dumps({"session_id": session, "cwd": str(cwd)})
        with patch.dict("os.environ", {"TRACK_HOME": str(self.root / "home")}):
            out = inbox.hook(self.store, payload)
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


class BallTests(MessageCase):
    def test_a_message_hands_the_item_to_an_agent_until_answered(self) -> None:
        self.assertEqual(
            (self.state().word, self.state().why), ("user", "merge conflicts")
        )
        ref = messages.post(self.store, self.item, "rebase it onto main")
        self.assertEqual(self.state().word, "agent")
        self.assertIn("message waits", self.state().why)
        reviews.reply(self.store, ref, "rebased, conflicts gone")
        self.assertEqual(self.state().word, "user")
        (thread,) = messages.threads(self.store, self.item)
        self.assertEqual([m["author"] for m in thread["messages"]], ["user", "agent"])
        self.assertIn("rebased", messages.panel(self.store, self.item))

    def test_a_local_ticket_turns_blue_on_the_board(self) -> None:
        seed(self.store, "demo", PLAN)
        messages.post(self.store, self.store.item_id("demo", "a"), "start on it")
        nodes = [n for g in tree.groups(self.store, CFG) for n in g.nodes]
        (entry,) = [n for n in nodes if n.project == "demo"]
        self.assertEqual((entry.ticket, entry.state.word), ("a", "agent"))


class InboxTests(MessageCase):
    def test_the_next_session_in_the_repository_gets_it(self) -> None:
        ref = messages.post(self.store, self.item, "fix the merge conflicts")
        self.assertEqual(self.hook(self.elsewhere, "s0"), "")
        # Written before the session started: its first prompt still gets it.
        text = self.hook(self.clone, "s1")
        self.assertIn('message on opentouhou-cases#2: "fix the merge conflicts"', text)
        self.assertIn(f"ref={ref}", text)
        self.assertEqual(self.hook(self.clone, "s1"), "")
        self.assertEqual(self.hook(self.elsewhere, "s0"), "")
        reviews.reply(self.store, ref, "done")
        self.assertEqual(self.hook(self.clone, "s2"), "")  # answered: no longer news

    def test_a_worktree_of_the_clone_gets_it_too(self) -> None:
        (self.clone / "f").write_text("x")
        git(self.clone, "add", "f")
        git(
            self.clone,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "x",
        )
        tree = self.root / "tree"
        git(self.clone, "worktree", "add", "-q", str(tree))
        messages.post(self.store, self.item, "look")
        self.assertIn("message on", self.hook(tree, "s1"))

    def test_a_local_ticket_reaches_its_project(self) -> None:
        seed(self.store, "demo", PLAN, repos=[str(self.elsewhere)])
        messages.post(self.store, self.store.item_id("demo", "a"), "start on a")
        self.assertIn(
            'message on demo/a: "start on a"', self.hook(self.elsewhere, "s1")
        )
        self.assertEqual(self.hook(self.clone, "s2"), "")


class LiveViewTests(MessageCase):
    def test_c_lands_a_message_on_the_chosen_line(self) -> None:
        sent: list[tuple[str, str]] = []

        def send(project: str, ticket: str) -> str:
            sent.append((project, ticket))
            return "m1 sent"

        app = App(
            Console(file=io.StringIO(), width=100),
            1,
            lambda: [],
            lambda name: None,  # type: ignore[arg-type,return-value]
            lambda name, ticket: "",
            None,
            None,
            message=send,
        )
        app.now_lines = [
            NowLine(
                "🔴!",
                "priv",
                "@priv-github",
                "Cirno-Labs/opentouhou-cases#2",
                "merge conflicts",
                "1h",
                True,
            )
        ]
        app.next_refresh = 1e18
        app.key("c")
        self.assertEqual(sent, [("@priv-github", "Cirno-Labs/opentouhou-cases#2")])
        self.assertEqual(app.message, "m1 sent")
