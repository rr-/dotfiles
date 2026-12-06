from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

from support import ROOT

GUARD = ROOT / "track-guard.py"
HOME = os.environ["TRACK_HOME"]
DB = f"{HOME}/inbox.sqlite"


def denied(
    tool: str, cwd: str = "/tmp", env: dict[str, str] | None = None, **data: str
) -> bool:
    event = {"tool_name": tool, "tool_input": data, "cwd": cwd}
    result = subprocess.run(
        [sys.executable, str(GUARD)],
        input=json.dumps(event),
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **(env or {})},
    )
    return '"deny"' in result.stdout


class GuardTests(unittest.TestCase):
    def test_file_tools_cannot_touch_the_database(self) -> None:
        for path in (DB, f"{DB}-wal", f"{DB}-shm"):
            self.assertTrue(denied("Write", file_path=path, content="x"), path)
        self.assertFalse(denied("Write", file_path=f"{HOME}/config.toml", content=""))

    def test_codex_patches_cannot_touch_the_database(self) -> None:
        def patch(*lines: str) -> str:
            return "\n".join(["*** Begin Patch", *lines, "*** End Patch"])

        for body in (
            patch(f"*** Add File: {DB}-wal", "+x"),
            patch(f"*** Delete File: {DB}"),
            patch("*** Update File: /tmp/a", f"*** Move to: {DB}", "@@", "-a", "+b"),
        ):
            self.assertTrue(denied("apply_patch", command=body), body)
        self.assertFalse(
            denied("apply_patch", command=patch("*** Add File: /tmp/x.txt", "+x"))
        )
        self.assertTrue(denied("Bash", command=f"rm {DB}"))

    def test_writes_are_denied_reads_pass(self) -> None:
        for command in (
            f"sqlite3 {DB} 'DELETE FROM items'",
            f"rm {DB}-wal",
            f"cp /tmp/x {DB}",
            f"echo hi > {DB}",
            f"cd {HOME} && sqlite3 inbox.sqlite 'UPDATE items SET state = 1'",
        ):
            self.assertTrue(denied("Bash", command=command), command)
        for command in (
            f"sqlite3 -readonly {DB} 'SELECT * FROM items'",
            "track --plain",
            "track now --all",
            f"ls {HOME} 2>/dev/null",
        ):
            self.assertFalse(denied("Bash", command=command), command)

    def test_a_quoted_greater_than_is_no_redirect(self) -> None:
        for command in (
            f'sqlite3 -readonly {DB} "SELECT * FROM items WHERE a > b"',
            f"sqlite3 -readonly {DB} 'SELECT 1 WHERE 2 >= 1' 2>&1",
            f'sqlite3 -readonly {DB} "SELECT \\"a > b\\""',
        ):
            self.assertFalse(denied("Bash", command=command), command)
        for command in (
            f'sqlite3 -readonly {DB} "SELECT 1" > {DB}',
            f'sqlite3 -readonly x "a > b" >> {DB}-wal',
            f'bash -c "echo hi > {DB}"',
            f'echo "$(cat x > {DB})"',
        ):
            self.assertTrue(denied("Bash", command=command), command)

    def test_the_user_can_run_admin_commands(self) -> None:
        admin = {"TRACK_ADMIN": "1"}
        for command in (
            f"track import-plans ~/plans && cp {DB} /tmp/x.sqlite",
            f"sqlite3 {DB} 'UPDATE items SET state = 1'",
        ):
            self.assertTrue(denied("Bash", command=command), command)
            self.assertFalse(denied("Bash", env=admin, command=command), command)
        self.assertFalse(denied("Write", env=admin, file_path=DB, content="x"))
        self.assertTrue(denied("Bash", env={"TRACK_ADMIN": "0"}, command=f"rm {DB}"))

    def test_only_the_user_turns_admin_on(self) -> None:
        for command in (
            "TRACK_ADMIN=1 track import-plans",
            "export TRACK_ADMIN=1",
            "env TRACK_ADMIN=1 claude",
            "docker run -e TRACK_ADMIN claude",
        ):
            self.assertTrue(denied("Bash", command=command), command)
            admin = {"TRACK_ADMIN": "1"}
            self.assertTrue(denied("Bash", env=admin, command=command), command)
        self.assertTrue(
            denied("Write", file_path="/tmp/run.sh", content="TRACK_ADMIN=1 claude")
        )
        self.assertFalse(
            denied(
                "Edit",
                file_path=str(ROOT / "track-guard.py"),
                old_string="x",
                new_string='environ["TRACK_ADMIN"] = "1"',
            )
        )
        self.assertFalse(denied("Bash", command="echo $TRACK_ADMIN"))


if __name__ == "__main__":
    unittest.main()
