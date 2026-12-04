import importlib.util
import io
import json
import os
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "opt"
    / "claude-hooks"
    / "agent_cap.py"
)
LOADER = SourceFileLoader("agent_cap", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
agent_cap = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(agent_cap)


class AgentCapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runtime = tempfile.TemporaryDirectory()
        self.addCleanup(self.runtime.cleanup)
        self.env = mock.patch.dict(
            os.environ, {"XDG_RUNTIME_DIR": self.runtime.name}
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop("CLAUDE_AGENT_CAP", None)

    def hook(self, event: str, session: str = "s1", **fields) -> str:
        payload = {"hook_event_name": event, "session_id": session, **fields}
        stdin = io.StringIO(json.dumps(payload))
        stdout = io.StringIO()
        with mock.patch("sys.stdin", stdin), mock.patch("sys.stdout", stdout):
            agent_cap.main()
        if not stdout.getvalue():
            return ""
        return json.loads(stdout.getvalue())["hookSpecificOutput"][
            "permissionDecisionReason"
        ]

    def spawn(self, session: str = "s1") -> str:
        return self.hook(
            "PreToolUse",
            session,
            tool_name="Agent",
            tool_input={"prompt": "x", "subagent_type": "worker"},
        )

    def send(self, to: str) -> str:
        return self.hook(
            "PreToolUse",
            tool_name="SendMessage",
            tool_input={"to": to, "message": "next"},
        )

    def test_third_agent_is_denied(self) -> None:
        self.assertEqual(self.spawn(), "")
        self.hook("SubagentStart", agent_id="a1")
        self.assertEqual(self.spawn(), "")
        self.hook("SubagentStart", agent_id="a2")
        self.assertIn("limit is 2", self.spawn())
        self.hook("SubagentStop", agent_id="a1")
        self.assertEqual(self.spawn(), "")

    def test_parallel_calls_hold_slots_before_start(self) -> None:
        self.assertEqual(self.spawn(), "")
        self.assertEqual(self.spawn(), "")
        self.assertIn("limit is 2", self.spawn())

    def test_cap_from_environment(self) -> None:
        os.environ["CLAUDE_AGENT_CAP"] = "1"
        self.assertEqual(self.spawn(), "")
        self.assertIn("limit is 1", self.spawn())

    def test_sessions_count_apart(self) -> None:
        self.spawn("s1")
        self.spawn("s1")
        self.assertEqual(self.spawn("s2"), "")

    def test_resume_by_send_message_counts(self) -> None:
        self.spawn()
        self.hook("SubagentStart", agent_id="agent-a1")
        self.spawn()
        self.hook("SubagentStart", agent_id="agent-a2")
        # a message to a running agent starts nothing
        self.assertEqual(self.send("a1"), "")
        self.hook("SubagentStop", agent_id="agent-a1")
        self.spawn()
        self.hook("SubagentStart", agent_id="agent-a3")
        self.assertIn("limit is 2", self.send("a1"))
        self.hook("SubagentStop", agent_id="agent-a2")
        self.assertEqual(self.send("a1"), "")
        self.hook("SubagentStart", agent_id="agent-a1")
        self.assertIn("limit is 2", self.spawn())

    def test_send_to_others_is_free(self) -> None:
        self.spawn()
        self.spawn()
        self.assertEqual(self.send("main"), "")
        self.assertEqual(self.send("peer [3fa9c1]"), "")

    def test_internal_agent_stop_frees_nothing(self) -> None:
        self.spawn()
        self.hook("SubagentStart", agent_id="a1")
        self.spawn()
        self.hook("SubagentStart", agent_id="a2")
        self.hook("SubagentStop", agent_id="prompt-suggestion")
        self.assertIn("limit is 2", self.spawn())

    def test_unstarted_slot_expires(self) -> None:
        self.spawn()
        self.spawn()
        later = agent_cap.time.time() + agent_cap.PENDING_SECONDS + 1
        with mock.patch.object(agent_cap.time, "time", return_value=later):
            self.assertEqual(self.spawn(), "")

    def test_stale_sessions_are_deleted(self) -> None:
        self.spawn("old")
        past = agent_cap.time.time() - agent_cap.STALE_SECONDS - 1
        for path in agent_cap.state_dir().iterdir():
            os.utime(path, (past, past))
        self.spawn("new")
        names = {path.name for path in agent_cap.state_dir().iterdir()}
        self.assertEqual(names, {"new.json", "new.lock"})


if __name__ == "__main__":
    unittest.main()
