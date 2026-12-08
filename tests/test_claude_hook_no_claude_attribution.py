import importlib.util
import io
import json
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "opt"
    / "claude-hooks"
    / "no_claude_attribution.py"
)
LOADER = SourceFileLoader("no_claude_attribution", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
hook = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(hook)

HOME = str(Path.home())
REPO = f"{HOME}/work/oc/website"
TRAILER = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
PR_LINE = "🤖 Generated with [Claude Code](https://claude.com/claude-code)"


def run(command: str, cwd: str = REPO) -> str:
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": cwd,
    }
    stdin = io.StringIO(json.dumps(payload))
    stdout = io.StringIO()
    with mock.patch("sys.stdin", stdin), mock.patch("sys.stdout", stdout):
        hook.main()
    if not stdout.getvalue():
        return ""
    output = json.loads(stdout.getvalue())["hookSpecificOutput"]
    assert output["permissionDecision"] == "deny"
    return output["permissionDecisionReason"]


class NoClaudeAttributionTests(unittest.TestCase):
    def assert_denied(self, command: str, cwd: str = REPO) -> None:
        self.assertIn("Claude attribution", run(command, cwd), command)

    def assert_allowed(self, command: str, cwd: str = REPO) -> None:
        self.assertEqual(run(command, cwd), "", command)

    def test_denies_attribution_in_commits_and_prs(self) -> None:
        for command in (
            f"git commit -m \"$(cat <<'EOF'\nfix: x\n\n{TRAILER}\nEOF\n)\"",
            "git commit --amend -m 'x\n\nGenerated with Claude Code'",
            f'gh pr create --title t --body "x\n\n{PR_LINE}"',
            f"gh pr edit 12 --body 'text\n\n{PR_LINE}'",
            f"gh api repos/o/r/pulls/12 -X PATCH -f body='x {PR_LINE}'",
            "gh issue create --title t --body 'see https://claude.com/claude-code'",
        ):
            self.assert_denied(command)

    def test_reads_message_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp) / "body.md"
            body.write_text(f"Summary\n\n{PR_LINE}\n")
            self.assert_denied(f"gh pr create --body-file {body}")
            self.assert_denied("gh pr create --body-file body.md", cwd=tmp)
            self.assert_denied(f"gh api repos/o/r/pulls/1 -F body=@{body}")
            msg = Path(tmp) / "msg"
            msg.write_text(f"x\n\n{TRAILER}\n")
            self.assert_denied("git commit -F msg", cwd=tmp)
            body.write_text("Summary\n")
            self.assert_allowed(f"gh pr create --body-file {body}")

    def test_exempts_wpp_and_nordhealth(self) -> None:
        command = f"git commit -m 'x\n\n{TRAILER}'"
        self.assert_allowed(command, cwd=f"{HOME}/work/wpp/atlas")
        self.assert_allowed(command, cwd=f"{HOME}/work/nordhealth/vet")
        self.assert_allowed(f"cd ~/work/wpp/atlas && {command}")
        self.assert_allowed(
            f"git -C {HOME}/work/nordhealth/vet commit -m 'x {TRAILER}'"
        )

    def test_allows_everything_else(self) -> None:
        for command in (
            "git commit -m 'about: explain the new file names'",
            "git commit -m 'x\n\nCo-authored-by: Jan <jan@example.com>'",
            "gh pr create --title t --body 'Adds a thing.'",
            f"grep -r '{TRAILER}' .",
            "echo noreply@anthropic.com",
            "git log --grep claude",
        ):
            self.assert_allowed(command)


if __name__ == "__main__":
    unittest.main()
