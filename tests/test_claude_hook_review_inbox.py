import importlib.util
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "opt"
    / "claude-hooks"
    / "review_inbox.py"
)
LOADER = SourceFileLoader("review_inbox", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
review_inbox = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(review_inbox)

COMMENT = {"id": "c1", "author": "me", "text": "why?", "created": "1"}
REPLY = {"id": "c2", "author": "claude", "text": "because", "created": "2"}
APPROVAL = {"type": "approval", "commit_title": "Add x", "created": "3"}
FILE_APPROVAL = {**APPROVAL, "path": "x.c", "created": "4"}


class ReviewInboxTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = mock.patch.dict(
            os.environ, {"XDG_RUNTIME_DIR": str(self.root / "run")}
        )
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("GIT_REVIEW_STORE", None)
        self.repo = self.root / "repo"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.review = self.repo / ".git" / "review.jsonl"
        self.review.write_text("")

    def add(self, *records: dict) -> None:
        with self.review.open("a") as file:
            for record in records:
                file.write(json.dumps(record) + "\n")

    def prompt(self, session: str = "s1", cwd: Path | None = None) -> str:
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "session_id": session,
            "cwd": str(cwd or self.repo),
            "prompt": "go",
        }
        stdin = io.StringIO(json.dumps(payload))
        stdout = io.StringIO()
        with mock.patch("sys.stdin", stdin), mock.patch("sys.stdout", stdout):
            review_inbox.main()
        if not stdout.getvalue():
            return ""
        output = json.loads(stdout.getvalue())["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "UserPromptSubmit")
        return output["additionalContext"]

    def test_first_prompt_marks_all_seen(self) -> None:
        self.add(COMMENT)
        self.assertEqual(self.prompt(), "")
        self.assertEqual(self.prompt(), "")

    def test_reports_new_user_records_once(self) -> None:
        self.prompt()
        self.add(COMMENT, REPLY, APPROVAL, FILE_APPROVAL)
        context = self.prompt()
        self.assertIn('"why?"', context)
        self.assertIn('"Add x"', context)
        self.assertNotIn("because", context)
        self.assertNotIn("x.c", context)
        self.assertEqual(self.prompt(), "")

    def test_rewritten_file_reports_nothing_old(self) -> None:
        self.add(COMMENT)
        self.prompt()
        self.review.write_text(json.dumps(APPROVAL) + "\n")
        self.assertIn("Add x", self.prompt())
        self.add(COMMENT)
        self.assertEqual(self.prompt(), "")

    def test_a_configured_store_command_is_read(self) -> None:
        records = self.root / "elsewhere.jsonl"
        records.write_text("")
        command = f'f() {{ [ "$1" = load ] && cat {records}; }}; f'
        subprocess.run(
            ["git", "-C", str(self.repo), "config", "review.store", command],
            check=True,
        )
        self.add(COMMENT)  # the file is no longer the store
        self.prompt()
        self.add(APPROVAL)
        self.assertEqual(self.prompt(), "")
        records.write_text(json.dumps(COMMENT) + "\n")
        context = self.prompt()
        self.assertIn('"why?"', context)
        self.assertIn("review store", context)

    def test_sessions_have_their_own_seen_file(self) -> None:
        self.prompt("s1")
        self.add(COMMENT)
        self.prompt("s2")
        self.assertIn("why?", self.prompt("s1"))
        self.assertEqual(self.prompt("s2"), "")

    def test_worktree_finds_the_common_dir(self) -> None:
        subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "init",
            ],
            check=True,
            env={
                **os.environ,
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
                "GIT_CONFIG_GLOBAL": "/dev/null",
            },
        )
        tree = self.root / "tree"
        subprocess.run(
            ["git", "-C", str(self.repo), "worktree", "add", "-q", str(tree)],
            check=True,
        )
        self.prompt(cwd=tree)
        self.add(COMMENT)
        self.assertIn("why?", self.prompt(cwd=tree))

    def test_outside_a_review_repo_is_quiet(self) -> None:
        self.review.unlink()
        self.assertEqual(self.prompt(), "")
        self.assertEqual(self.prompt(cwd=self.root), "")

    def test_skips_records_a_running_waiter_has(self) -> None:
        self.prompt()
        self.add(COMMENT)
        seen = self.root / "waiter.seen"
        seen.write_text(self.review.read_text())
        self.add(APPROVAL)
        waiter = self.root / "review-wait.sh"
        waiter.write_text("sleep 30\n")
        process = subprocess.Popen(
            ["bash", str(waiter), "repo", "waiter.seen"], cwd=self.root
        )
        self.addCleanup(process.wait)
        self.addCleanup(process.terminate)
        time.sleep(0.2)
        context = self.prompt()
        self.assertIn("Add x", context)
        self.assertNotIn("why?", context)


if __name__ == "__main__":
    unittest.main()
