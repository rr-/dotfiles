"""The Stop hook that keeps status from drifting (DESIGN.md §15).

Claude Code runs it when the agent ends a turn, with the hook's JSON on
stdin. It finds the session's item (cwd → identity → project → branch) and
blocks the stop once when the item is the agent's, this turn made
commits on its branch or wrote a note, and no claim event (handoff,
status, ask, answer) came after them. The agent then has to say whose move it is. With
stop_hook_active set it already blocked this turn, so it lets go.

It only reads; anything unexpected lets the stop through.
"""

from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, TextIO

from . import config, paths
from .changes import CLAIM_EVENTS
from .here import resolve
from .model import Word
from .store import Store

TAIL = 4 << 20  # the transcript's last bytes, enough to find the turn's start
FALLBACK = datetime.timedelta(hours=2)


def when(text: str) -> datetime.datetime:
    """An aware time from an event's local ISO time or a UTC one ending in Z."""
    moment = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.astimezone()


def prompted(entry: dict[str, Any]) -> bool:
    """Whether a transcript line is something the user typed, not a tool result."""
    if entry.get("type") != "user" or entry.get("isMeta"):
        return False
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return True
    return isinstance(content, list) and any(
        isinstance(part, dict) and part.get("type") == "text" for part in content
    )


def turn_start(transcript: str | None) -> datetime.datetime | None:
    """When the user last wrote to the session, from its transcript."""
    if not transcript:
        return None
    try:
        with open(transcript, "rb") as file:
            file.seek(max(0, os.path.getsize(transcript) - TAIL))
            lines = file.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and prompted(entry) and entry.get("timestamp"):
            return when(entry["timestamp"])
    return None


def commits_since(
    cwd: str, branch: str, since: datetime.datetime
) -> list[datetime.datetime]:
    try:
        result = subprocess.run(
            ["git", "-C", cwd, "log", "-n", "50", "--format=%cI", branch, "--"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    found = []
    for line in result.stdout.split():
        moment = when(line)
        if moment >= since:
            found.append(moment)
    return found


def moved(event: Any) -> bool:
    """Whether an event says whose move it is: a claim, or a new reason."""
    if event["kind"] in CLAIM_EVENTS:
        return True
    changed = json.loads(event["payload"]).get("changes", [])
    return event["kind"] == "edit" and bool({"reason", "why"} & set(changed))


def verdict(event: dict[str, Any], store: Store, cfg: config.Config) -> str | None:
    """Why the stop is blocked, or None to let it through."""
    if event.get("stop_hook_active"):
        return None
    cwd = event.get("cwd") or os.getcwd()
    here = resolve(store, cfg, cwd)
    if not (here.project and here.ticket):
        return None
    plan = store.load(here.project)
    if plan.row(here.ticket).get("status") != Word.AGENT:
        return None
    item = store.item_id(here.project, here.ticket)
    events = store.events.of(item)
    moves = [when(e["at"]) for e in events if moved(e)]
    last_move = max(moves, default=None)
    start = turn_start(event.get("transcript_path"))
    if start is None:
        # No transcript: what came after the last claim, but not long ago.
        start = datetime.datetime.now().astimezone() - FALLBACK
        if last_move and last_move > start:
            start = last_move
    notes = [
        when(e["at"]) for e in events if e["kind"] == "note" and when(e["at"]) >= start
    ]
    commits = commits_since(cwd, here.branch, start) if here.branch else []
    if not notes and not commits:
        return None
    # Notes written with the move (one call, one moment) belong to it.
    if last_move and last_move >= max(notes + commits):
        return None
    did = []
    if commits:
        did.append(
            f"made {len(commits)} commit{'s' if len(commits) != 1 else ''} on {here.branch}"
        )
    if notes:
        did.append("wrote a note")
    return (
        f"{here.ticket} is still wip; this turn you {' and '.join(did)}. Call "
        "track_handoff with next=review (with the range or branch), continue, "
        "blocked (with the reason) or ask (with the question), so the board says "
        "whose move it is."
    )


def main(stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> None:
    try:
        event = json.load(stdin)
        db = paths.database()
        if not isinstance(event, dict) or not Path(db).exists():
            return
        store = Store(db, actor="hook")
        try:
            reason = verdict(event, store, config.load())
        finally:
            store.close()
    except Exception as error:  # a broken hook must never trap the agent
        print(f"track-stop-hook: {error}", file=sys.stderr)
        return
    if reason:
        json.dump({"decision": "block", "reason": reason}, stdout)
        stdout.write("\n")
