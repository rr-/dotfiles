"""The Stop hook that keeps status from drifting (DESIGN.md §15).

Claude Code runs it when the agent ends a turn, with the hook's JSON on
stdin. It finds the session's item (cwd → identity → project → branch) and
blocks the stop once when the item is the agent's, this turn made
commits on its branch or wrote a note, and no claim event (handoff,
status, ask, answer) came after them. The agent then has to say whose move it is. With
stop_hook_active set it already blocked this turn, so it lets go.

It also blocks once when the session's context has grown past
CONTEXT_NOTE_AT and no status, note or claim came since it did, so the
item's status is current before auto-compaction drops the detail; the
SessionStart hook prints it back after the compaction.

It only reads; anything unexpected lets the stop through.
"""

from __future__ import annotations

import datetime
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any, TextIO

from . import config, paths
from .changes import CLAIM_EVENTS
from .here import Here, resolve
from .model import Word
from .store import Store

TAIL = 4 << 20  # the transcript's last bytes, enough to find the turn's start
FALLBACK = datetime.timedelta(hours=2)
# Tokens of context; Claude Code compacts at about 180k with its
# autoCompactWindow at 200k, so this leaves a few turns to write status.
CONTEXT_NOTE_AT = 150_000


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


def tail(transcript: str | None) -> list[dict[str, Any]]:
    """The entries in the transcript's last TAIL bytes, oldest first."""
    if not transcript:
        return []
    try:
        with open(transcript, "rb") as file:
            file.seek(max(0, os.path.getsize(transcript) - TAIL))
            lines = file.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def turn_start(entries: list[dict[str, Any]]) -> datetime.datetime | None:
    """When the user last wrote to the session."""
    for entry in reversed(entries):
        if prompted(entry) and entry.get("timestamp"):
            return when(entry["timestamp"])
    return None


def context(entry: dict[str, Any]) -> int | None:
    """The tokens of context a model request read, from its usage."""
    if entry.get("type") != "assistant":
        return None
    usage = (entry.get("message") or {}).get("usage")
    if not isinstance(usage, dict):
        return None
    return sum(
        usage.get(key) or 0
        for key in (
            "input_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
        )
    )


def filled(entries: list[dict[str, Any]]) -> tuple[int, datetime.datetime | None]:
    """The context of the last request, and when it last rose past
    CONTEXT_NOTE_AT (None when it is below it)."""
    size, since = 0, None
    for entry in entries:
        tokens = context(entry)
        if tokens is None or not entry.get("timestamp"):
            continue
        if tokens < CONTEXT_NOTE_AT:
            since = None
        elif since is None:
            since = when(entry["timestamp"])
        size = tokens
    return size, since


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
    entries = tail(event.get("transcript_path"))
    return unclaimed(here, cwd, events, moves, entries) or crowded(
        here.ticket, events, entries
    )


def unclaimed(
    here: Here,
    cwd: str,
    events: list[sqlite3.Row],
    moves: list[datetime.datetime],
    entries: list[dict[str, Any]],
) -> str | None:
    """Why the turn needs a handoff: it worked on the item and did not say
    whose move it is."""
    last_move = max(moves, default=None)
    start = turn_start(entries)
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


def crowded(
    ticket: str, events: list[sqlite3.Row], entries: list[dict[str, Any]]
) -> str | None:
    """Why the item's status needs writing before compaction: the context
    grew past CONTEXT_NOTE_AT and nothing was written to the item since."""
    size, since = filled(entries)
    if since is None:
        return None
    written = [
        when(e["at"])
        for e in events
        if e["kind"] in ("status_line", "note") or moved(e)
    ]
    if any(moment >= since for moment in written):
        return None
    return (
        f"The context is at {size // 1000}k tokens and gets compacted soon, "
        f"which drops what is only in it. Write {ticket}'s status with "
        "track_note kind=status, and what a fresh session needs to go on "
        "(branch, files, the next step, open questions) as notes, then carry on."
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
