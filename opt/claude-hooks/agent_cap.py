"""Allow at most CLAUDE_AGENT_CAP (default 2) subagents running at once.

Wire it to PreToolUse on Agent and SendMessage, SubagentStart and
SubagentStop. PreToolUse holds a slot for each Agent call, and for each
SendMessage that resumes an agent of this session which has stopped,
and denies the call when no slot is free. SubagentStart turns the
oldest held slot into a running agent; SubagentStop frees it. Claude
Code's own internal agents never hold a slot.
"""

import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path

DEFAULT_CAP = 2
# a held slot whose agent never started (the call was refused) expires
PENDING_SECONDS = 60
# a running agent with no stop this long ago is taken as gone
RUNNING_SECONDS = 12 * 3600
# state of sessions untouched this long is deleted
STALE_SECONDS = 24 * 3600


def state_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or os.path.expanduser("~/.cache")
    return Path(base) / "claude-hooks" / "agent-cap"


def cap() -> int:
    try:
        return int(os.environ.get("CLAUDE_AGENT_CAP", DEFAULT_CAP))
    except ValueError:
        return DEFAULT_CAP


def agent_key(name: str) -> str:
    """An agent's address, as SendMessage takes it or SubagentStart
    names it: no " [ref]" suffix, no "agent-" prefix."""
    name = re.sub(r"\s*\[[^\]]*\]$", "", name.strip())
    return name.removeprefix("agent-")


def load(path: Path) -> dict:
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        state = {}
    state.setdefault("pending", [])  # [{since, name}]
    state.setdefault("running", {})  # id -> {since, name}
    state.setdefault("known", [])  # every id and name started here
    return state


def expire(state: dict, now: float) -> None:
    state["pending"] = [
        slot
        for slot in state["pending"]
        if now - slot["since"] < PENDING_SECONDS
    ]
    state["running"] = {
        agent: slot
        for agent, slot in state["running"].items()
        if now - slot["since"] < RUNNING_SECONDS
    }


def clean_stale(directory: Path, now: float) -> None:
    for path in directory.iterdir():
        try:
            if now - path.stat().st_mtime > STALE_SECONDS:
                path.unlink()
        except OSError:
            pass


def deny(reason: str) -> None:
    json.dump(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": f"agent-cap: {reason}",
            }
        },
        sys.stdout,
    )


def pre_tool_use(state: dict, payload: dict, now: float) -> None:
    tool_input = payload.get("tool_input") or {}
    if payload.get("tool_name") == "SendMessage":
        target = agent_key(str(tool_input.get("to", "")))
        running = set(state["running"]) | {
            slot["name"] for slot in state["running"].values()
        }
        if target not in state["known"] or target in running:
            return  # not a resume: main, a peer or a running agent
        name = target
    else:
        name = agent_key(str(tool_input.get("name") or ""))
    used = len(state["running"]) + len(state["pending"])
    limit = cap()
    if used >= limit:
        deny(
            f"{used} subagents already run in this session, and the "
            f"limit is {limit} at once. Wait for one to report before "
            "starting or resuming another."
        )
        return
    state["pending"].append({"since": now, "name": name})
    if name and name not in state["known"]:
        state["known"].append(name)


def subagent_start(state: dict, payload: dict, now: float) -> None:
    agent = agent_key(str(payload.get("agent_id", "")))
    if not agent:
        return
    if agent in state["running"]:
        state["running"][agent]["since"] = now
        return
    name = state["pending"].pop(0)["name"] if state["pending"] else ""
    state["running"][agent] = {"since": now, "name": name}
    if agent not in state["known"]:
        state["known"].append(agent)


def subagent_stop(state: dict, payload: dict, now: float) -> None:
    state["running"].pop(agent_key(str(payload.get("agent_id", ""))), None)


HANDLERS = {
    "PreToolUse": pre_tool_use,
    "SubagentStart": subagent_start,
    "SubagentStop": subagent_stop,
}


def main() -> None:
    payload = json.load(sys.stdin)
    handler = HANDLERS.get(payload.get("hook_event_name", ""))
    session = re.sub(r"[^A-Za-z0-9_-]", "", payload.get("session_id", ""))
    if not handler or not session:
        return
    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    now = time.time()
    path = directory / f"{session}.json"
    with open(directory / f"{session}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load(path)
        expire(state, now)
        handler(state, payload, now)
        path.write_text(json.dumps(state))
    clean_stale(directory, now)


if __name__ == "__main__":
    main()
