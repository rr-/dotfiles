"""The agent → track hook: what a tool call touched, and react refetching it.

The payloads are shaped as Claude Code and Codex send them (recorded from
Codex 0.174.0 on 6 Dec 2026: tool_response is a plain string there)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

import pytest
from test_remote import CFG, mr
from test_sync import FakeAdapter

from support import ROOT, StoreCase
from track import bus
from track import remote as rem

MR_URL = "https://gitlab.com/group/repo/-/merge_requests/12"


def claude(command: str, response: object = "", cwd: str = "/tmp") -> dict:
    return {
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command, "description": "x"},
        "tool_response": response or {"stdout": "", "stderr": ""},
        "cwd": cwd,
    }


def codex(command: str, response: str = "", cwd: str = "/tmp") -> dict:
    return {
        "session_id": "01a24aa9-b4eb-7eb3-8e98-1d450163922a",
        "turn_id": "01a24aaa-6f7a-7c01-bcb7-0cc9dea5c4f4",
        "cwd": cwd,
        "hook_event_name": "PostToolUse",
        "permission_mode": "bypassPermissions",
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "tool_response": response,
        "tool_use_id": "exec-7581c8ac",
    }


def mcp(tool: str, **given: object) -> dict:
    return {"tool_name": tool, "tool_input": given, "tool_response": {}, "cwd": "/"}


class TouchedTests(StoreCase):
    def test_forge_commands_name_what_they_touched(self) -> None:
        cases = {
            "gh pr close https://github.com/o/r/pull/3": [
                "https://github.com/o/r/pull/3"
            ],
            "gh pr merge 5 -R o/r --squash": ["https://github.com/o/r/pull/5"],
            f"glab mr merge {MR_URL}": [MR_URL],
            f"cd /x && glab mr note {MR_URL} -m hi": [MR_URL],
        }
        for command, keys in cases.items():
            for payload in (claude(command), codex(command)):
                self.assertEqual(bus.touched(payload)[0], keys, command)

    def test_reads_touch_nothing(self) -> None:
        for command in ("gh pr view 3", "glab mr list", "git log", "ls"):
            self.assertEqual(bus.touched(codex(command))[:2], ([], []), command)
        self.assertEqual(
            bus.touched(mcp("mcp__gitlab__get_merge_request", url=MR_URL))[0], []
        )

    def test_a_created_pull_request_is_read_from_the_answer(self) -> None:
        said = "Creating pull request\nhttps://github.com/o/r/pull/9\n"
        for payload in (
            claude("gh pr create --fill -R o/r", {"stdout": said}),
            codex("gh pr create --fill -R o/r", said),
        ):
            self.assertIn("https://github.com/o/r/pull/9", bus.touched(payload)[0])

    def test_forge_mcp_writes(self) -> None:
        self.assertEqual(
            bus.touched(mcp("mcp__linear__save_issue", id="ENT-4391", state="Done"))[0],
            ["ENT-4391"],
        )
        self.assertEqual(
            bus.touched(mcp("mcp__gitlab__merge_merge_request", url=MR_URL))[0],
            [MR_URL],
        )
        self.assertEqual(
            bus.touched(mcp("mcp__github__createPullRequestReview", url=MR_URL))[0],
            [MR_URL],
        )

    def test_a_push_names_the_branch(self) -> None:
        repo = self.git_repo()
        keys, branches, where = bus.touched(codex("git push -u origin HEAD", cwd=repo))
        self.assertEqual((keys, branches, where), ([], ["ent-4391-fix"], repo))

    def git_repo(self) -> str:
        repo = tempfile.mkdtemp(dir=self.root)
        for args in (
            ["init", "-q", "-b", "ent-4391-fix"],
            ["remote", "add", "origin", "git@gitlab.com:group/repo.git"],
        ):
            subprocess.run(["git", *args], cwd=repo, check=True)
        return repo

    def test_the_hook_never_fails_the_call(self) -> None:
        for stdin in ("", "not json", "[1]", json.dumps(codex("ls"))):
            result = subprocess.run(
                [sys.executable, str(ROOT / "bin" / "track-bus-hook")],
                input=stdin,
                capture_output=True,
                text=True,
                env={**os.environ, "TRACK_HOME": str(self.root)},
            )
            self.assertEqual((result.returncode, result.stdout), (0, ""), stdin)


class ReactTests(StoreCase):
    def setUp(self) -> None:
        super().setUp()
        rem.write(self.store, CFG, CFG.connectors["nh-gitlab"], mr())
        self.fresh = FakeAdapter([], {"group/repo!12": mr(state="merged")})
        self.spawned: list[list[str]] = []
        home = mock.patch.dict(os.environ, {"TRACK_HOME": str(self.root)})
        home.start()
        self.addCleanup(home.stop)

    def react(self, keys: list[str], **kwargs: object) -> list[str]:
        return bus.react(
            keys,
            store=self.store,
            cfg=CFG,
            factory=lambda c: self.fresh,
            spawn=self.spawned.append,
            delay=0,
            **kwargs,
        )

    def test_a_known_key_is_fetched_again(self) -> None:
        self.assertEqual(self.react([MR_URL]), ["react: group/repo!12 changed"])
        self.assertEqual(self.fresh.refreshed, ["group/repo!12"])
        self.assertEqual(self.spawned, [])

    def test_a_key_no_connector_owns_starts_a_sync_once_due(self) -> None:
        said = self.react(["https://github.com/o/r/pull/3"])
        self.assertEqual(len(self.spawned), 1)
        self.assertIn("unknown keys", said[-1])

    def test_a_pushed_branch_finds_its_merge_request(self) -> None:
        repo = TouchedTests.git_repo(self)  # type: ignore[arg-type]
        self.react([], repo=repo, branches=["ent-4391-fix"])
        self.assertEqual(self.fresh.refreshed, ["group/repo!12"])

    def test_a_branch_without_a_merge_request_says_so(self) -> None:
        said = self.react([], repo=str(Path(self.root)), branches=["nope"])
        self.assertEqual(said, ["react: no open change request from nope"])

    def test_a_merging_request_is_watched_until_it_merges(self) -> None:
        rem.write(self.store, CFG, CFG.connectors["nh-gitlab"], mr(merge_queued=True))
        steps = [mr(merge_queued=True), mr(merge_queued=True), mr(state="merged")]
        ticks = iter(range(100))

        def sleep(_: float) -> None:
            self.fresh = FakeAdapter([], {"group/repo!12": steps.pop(0)})

        said = bus.watch_merges(
            self.store,
            CFG,
            ["group/repo!12"],
            factory=lambda c: self.fresh,
            sleep=sleep,
            clock=lambda: next(ticks),
        )
        self.assertEqual(said, ["react: watch group/repo!12 changed"])
        self.assertEqual(steps, [])
        # Settled: nothing left to watch, and the state says so.
        self.assertEqual(bus.watch_merges(self.store, CFG, ["group/repo!12"]), [])

    def test_watching_stops_at_the_limit(self) -> None:
        rem.write(self.store, CFG, CFG.connectors["nh-gitlab"], mr(pipeline="running"))
        self.fresh = FakeAdapter([], {"group/repo!12": mr(pipeline="running")})
        ticks = iter(range(0, 10000, 600))
        said = bus.watch_merges(
            self.store,
            CFG,
            ["group/repo!12"],
            factory=lambda c: self.fresh,
            sleep=lambda _: None,
            clock=lambda: next(ticks),
        )
        self.assertEqual(said, [])


def test_a_refetched_merge_lands_its_ticket_at_once(
    store, tmp_path, monkeypatch
) -> None:
    # Only the full sync ran the landed sweep, so a merge an agent made
    # left its ticket claimed until the next sync.
    monkeypatch.setenv("TRACK_HOME", str(tmp_path))
    rem.write(store, CFG, CFG.connectors["nh-gitlab"], mr())
    swept: list[object] = []
    monkeypatch.setattr(rem, "landed", lambda s: swept.append(s) or ["oth/t"])
    fresh = FakeAdapter([], {"group/repo!12": mr(state="merged")})
    said = bus.react(
        ["group/repo!12"], store=store, cfg=CFG, factory=lambda c: fresh, delay=0
    )
    assert "react: landed oth/t" in said
    assert swept == [store]


def test_nothing_refetched_sweeps_nothing(store, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TRACK_HOME", str(tmp_path))
    monkeypatch.setattr(rem, "landed", lambda s: ["oth/t"])
    said = bus.react(
        [], repo=str(tmp_path), branches=["nope"], store=store, cfg=CFG, delay=0
    )
    assert said == ["react: no open change request from nope"]


@pytest.fixture
def github_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "screeninfo"
    repo.mkdir()
    for args in (
        ["init", "-q", "-b", "main"],
        ["remote", "add", "origin", "git@github.com:o/r.git"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)
    return repo


def test_a_stack_merge_names_the_merged_pull_requests(github_repo: Path) -> None:
    # gh stack merge names only the top PR; its answer lists them all.
    said = (
        "Merging #96, #97, #98, #99 into main via rebase...\n"
        "✓ Merged #96, #97, #98, #99 into main (2512628)\n"
    )
    command = f"cd {github_repo} && gh stack merge 99 --rebase --yes 2>&1 | tail"
    keys = bus.touched(claude(command, {"stdout": said}, cwd="/"))[0]
    assert keys == [f"https://github.com/o/r/pull/{n}" for n in (99, 96, 97, 98)]


def test_a_stack_link_names_its_pull_requests_not_the_stack(
    github_repo: Path,
) -> None:
    said = (
        "✓ Created stack with 4 PRs (stack #100 (https://github.com/o/r/stack/100))\n"
    )
    payload = codex("gh stack link 96 97", said, cwd=str(github_repo))
    assert bus.touched(payload)[0] == [
        "https://github.com/o/r/pull/96",
        "https://github.com/o/r/pull/97",
    ]


def test_a_stack_submit_reads_the_urls_it_printed(github_repo: Path) -> None:
    said = "PR #95 (https://github.com/o/r/pull/95) for pr/a is up to date\n"
    payload = claude("gh stack submit --auto", {"stdout": said}, cwd=str(github_repo))
    assert bus.touched(payload)[0] == ["https://github.com/o/r/pull/95"]


def test_stack_reads_touch_nothing(github_repo: Path) -> None:
    for command in ("gh stack view", "gh stack init --base main a b"):
        assert bus.touched(claude(command, cwd=str(github_repo)))[:2] == ([], [])


def test_a_pr_command_after_cd_uses_that_repository(github_repo: Path) -> None:
    command = f"cd {github_repo} && gh pr merge 95 --rebase"
    assert bus.touched(claude(command, cwd="/"))[0] == [
        "https://github.com/o/r/pull/95"
    ]
