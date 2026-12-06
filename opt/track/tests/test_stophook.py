from __future__ import annotations

import datetime
import io
import json
import os
import subprocess
import unittest
from unittest import mock

from support import StoreCase, seed
from track import changes, config, stophook

PLAN = """# demo

| id | parent | item | size | status |
|----|--------|------|------|--------|
| a  |        | A    | M    | wip    |
"""


def utc(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.UTC).isoformat().replace("+00:00", "Z")


class StopHookTests(StoreCase):
    def setUp(self) -> None:
        super().setUp()
        self.repo = self.root / "work" / "repo"
        self.repo.mkdir(parents=True)
        self.git("init", "-q", "-b", "pr/a")
        self.git(
            "commit", "-q", "--allow-empty", "-m", "earlier", date="2026-01-01T10:00"
        )
        seed(self.store, "demo", PLAN, repos=[str(self.repo)])
        self.cfg = config.parse({"identity": {"private": {"dirs": [str(self.root)]}}})
        self.transcript = self.root / "session.jsonl"
        self.prompt(datetime.datetime.now().astimezone())

    def git(self, *args: str, date: str = "") -> None:
        env = {
            **({"GIT_COMMITTER_DATE": date} if date else {}),
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        }
        subprocess.run(
            ["git", "-C", str(self.repo), "-c", "commit.gpgsign=false", *args],
            check=True,
            env=env,
        )

    def prompt(self, at: datetime.datetime) -> None:
        """The user writes to the session at that time."""
        lines = [
            {"type": "user", "timestamp": utc(at), "message": {"content": "go"}},
            {
                "type": "user",
                "timestamp": utc(at + datetime.timedelta(hours=1)),
                "message": {"content": [{"type": "tool_result", "content": "x"}]},
            },
        ]
        self.transcript.write_text("".join(json.dumps(line) + "\n" for line in lines))

    def verdict(self, **event: object) -> str | None:
        data = {"cwd": str(self.repo), "transcript_path": str(self.transcript)}
        return stophook.verdict({**data, **event}, self.store, self.cfg)

    def note(self) -> None:
        with self.store.atomic():
            changes.note(self.store, self.store.load("demo"), "a", "did x", "note")

    def handoff(self, next: str, **values: str) -> None:
        changes.handoff(
            self.store, self.store.load("demo"), "a", "done", next, **values
        )

    def test_a_note_without_a_handoff_blocks_once(self) -> None:
        self.assertIsNone(self.verdict())
        self.note()
        reason = self.verdict()
        self.assertIsNotNone(reason)
        self.assertIn("a is still wip; this turn you wrote a note", reason or "")
        self.assertIsNone(self.verdict(stop_hook_active=True))

    def test_a_handoff_after_the_work_lets_it_stop(self) -> None:
        self.note()
        self.handoff("continue")
        self.assertIsNone(self.verdict())
        self.note()
        self.assertIsNotNone(self.verdict())
        self.handoff("review", branch="pr/a")
        self.assertIsNone(self.verdict())  # no longer wip

    def test_commits_on_the_branch_this_turn_block(self) -> None:
        self.prompt(
            datetime.datetime.now().astimezone() - datetime.timedelta(seconds=5)
        )
        self.git("commit", "-q", "--allow-empty", "-m", "work")
        reason = self.verdict() or ""
        self.assertIn("made 1 commit on pr/a", reason)

    def test_work_before_this_turn_does_not_count(self) -> None:
        self.note()
        self.prompt(
            datetime.datetime.now().astimezone() + datetime.timedelta(seconds=1)
        )
        self.assertIsNone(self.verdict())

    def test_main_reads_stdin_and_prints_the_block(self) -> None:
        self.note()
        out = io.StringIO()
        event = {"cwd": str(self.repo), "transcript_path": str(self.transcript)}
        with (
            mock.patch.dict(os.environ, {"TRACK_DB": str(self.store.path)}),
            mock.patch.object(config, "load", return_value=self.cfg),
        ):
            stophook.main(io.StringIO(json.dumps(event)), out)
        self.assertEqual(json.loads(out.getvalue())["decision"], "block")
        out = io.StringIO()
        stophook.main(io.StringIO("not json"), out)
        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
