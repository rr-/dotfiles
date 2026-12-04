import importlib.util
import io
import json
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "opt"
    / "claude-hooks"
    / "no_verify.py"
)
LOADER = SourceFileLoader("no_verify", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
no_verify = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(no_verify)


def run(command: str) -> str:
    stdin = io.StringIO(json.dumps({"tool_input": {"command": command}}))
    stdout = io.StringIO()
    with mock.patch("sys.stdin", stdin), mock.patch("sys.stdout", stdout):
        no_verify.main()
    if not stdout.getvalue():
        return ""
    output = json.loads(stdout.getvalue())["hookSpecificOutput"]
    assert output["permissionDecision"] == "deny"
    return output["permissionDecisionReason"]


class NoVerifyTests(unittest.TestCase):
    def assert_denied(self, command: str) -> None:
        self.assertIn("--no-verify", run(command), command)

    def assert_allowed(self, command: str) -> None:
        self.assertEqual(run(command), "", command)

    def test_denies_skipped_hooks(self) -> None:
        for command in (
            "git commit --no-verify -m 'Add a thing'",
            "git commit -n -m 'Add a thing'",
            "git commit -anm 'Add a thing'",
            "cd /x && git -C /x commit -a --no-verify",
            "GIT_EDITOR=true git commit --amend --no-verify",
            "git merge --no-verify topic",
            "git cherry-pick --no-verify abc123",
            "git rebase --continue --no-verify",
            "git -c core.editor=true rebase --no-verify --continue",
            "git add x; git commit -n",
        ):
            self.assert_denied(command)

    def test_allows_hooked_commands(self) -> None:
        for command in (
            "git commit -m 'Add a thing'",
            "git commit -m 'Drop --no-verify from the docs'",
            "git commit -uno -m 'Add a thing'",
            "git commit -m -n",
            "git commit -C HEAD~1 --reset-author",
            "git cherry-pick -n abc123",
            "git merge -n topic",
            "git rebase --no-verify main",
            "git log --no-verify",
            "echo git commit --no-verify",
            "git commit -- -n",
        ):
            self.assert_allowed(command)

    def test_allows_autosquash_commits(self) -> None:
        for command in (
            "git commit --no-verify -m 'fixup! Add a thing'",
            "git commit -n --message='squash! Add a thing'",
            "git commit -nm 'amend! Add a thing'",
            "git commit --fixup=HEAD~2 --no-verify",
            "git commit -n --squash HEAD~2",
            "git commit -n -m \"$(cat <<'EOF'\nfixup! Add a thing\nEOF\n)\"",
        ):
            self.assert_allowed(command)

    def test_allows_rebase_exec(self) -> None:
        self.assert_allowed(
            "git rebase -i --exec 'git commit --amend --no-verify' main"
        )
        self.assert_allowed("git rebase -x 'make && git commit -n' main")

    def test_heredoc_message_must_be_a_fixup(self) -> None:
        self.assert_denied(
            "git commit -n -m \"$(cat <<'EOF'\nAdd a thing\nEOF\n)\""
        )


if __name__ == "__main__":
    unittest.main()
