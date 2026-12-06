"""The sessions strip at the end of NOW: what each agent session does,
where, since when, what it hears about, and what looks wrong."""

from __future__ import annotations

import json
import time
from pathlib import Path

from track import bus, inbox, sessions


def claude(cwd: Path, session: str, **more: object) -> dict:
    return {
        "session_id": session,
        "transcript_path": f"/home/x/.claude/projects/p/{session}.jsonl",
        "cwd": str(cwd),
        "hook_event_name": "PostToolUse",
        **more,
    }


def test_doing_names_the_tool_call_in_one_line(tmp_path: Path) -> None:
    def doing(**more: object) -> str:
        return sessions.doing_of(claude(tmp_path, "s", **more))

    assert doing(tool_name="Bash", tool_input={"command": "pytest -q"}) == (
        "Bash: pytest -q"
    )
    edited = {"file_path": str(tmp_path / "track/x.py")}
    assert doing(tool_name="Edit", tool_input=edited) == "Edit track/x.py"
    assert doing(tool_name="shell", tool_input={"command": ["git", "status"]}) == (
        "shell: git status"
    )
    assert doing(prompt="fix the strip\nand more") == "“fix the strip”"
    assert (
        doing(tool_name="mcp__track__track_set", tool_input={"id": "a"})
        == "track.track_set a"
    )
    assert len(doing(tool_name="Bash", tool_input={"command": "x" * 500})) == 100
    assert doing() == ""


def test_the_tool_hook_sets_doing_at_most_every_30_seconds(store, tmp_path) -> None:
    session = f"doing-{time.time_ns()}"
    first = claude(tmp_path, session, tool_name="Bash", tool_input={"command": "ls"})
    bus.news(first, store.path)
    assert sessions.get(store, session)["doing"] == "Bash: ls"
    second = claude(tmp_path, session, tool_name="Bash", tool_input={"command": "pwd"})
    bus.news(second, store.path)
    assert sessions.get(store, session)["doing"] == "Bash: ls"
    sessions.moved(session, time.time() - 31)
    bus.news(second, store.path)
    assert sessions.get(store, session)["doing"] == "Bash: pwd"


def test_a_prompt_sets_doing_at_once(store, tmp_path) -> None:
    session = f"prompt-{time.time_ns()}"
    payload = claude(tmp_path, session, hook_event_name="UserPromptSubmit")
    sessions.moved(session)  # a tool call just now does not hold a prompt back
    inbox.hook(store, json.dumps(payload | {"prompt": "retire th04"}))
    assert sessions.get(store, session)["doing"] == "“retire th04”"
