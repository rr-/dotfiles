#!/usr/bin/env python3
"""PreToolUse guard: track's database changes only through track.

Denies Edit/Write/MultiEdit/NotebookEdit (and Codex's apply_patch) on
~/.config/track/inbox.sqlite and its -wal, -shm and -journal files, and
Bash commands that name them (or
run in their folder) and look like a write: sqlite3 without -readonly, rm,
mv, cp, redirects, tee, python and the like. `track` itself and
`sqlite3 -readonly` pass.

Also denies setting TRACK_ADMIN, in a command or in a file outside
track's own source: when the user starts a session with TRACK_ADMIN=1,
the guard lets everything through (one-off admin work such as
`track import-plans`), so only the user sets it.
"""

import json
import os
import re
import sys
from pathlib import Path
from typing import NoReturn


def database() -> Path:
    home = Path(os.environ.get("TRACK_HOME", Path.home() / ".config/track"))
    return Path(os.environ.get("TRACK_DB", home / "inbox.sqlite")).expanduser()


DB = database()
SOURCES = (Path.home() / "dotfiles/opt/track",)
REASON = (
    f"{DB} changes only through the track MCP tools (every call is recorded as "
    "events): track_set, track_handoff, track_note, track_add, track_update, "
    "track_move, track_delete, track_bulk. Reading with "
    "track_list/track_show, `track --plain` or `sqlite3 -readonly` is fine. "
    "Prose in a plan is the user's to edit in the live view; say what to change."
)
ADMIN = "TRACK_ADMIN"
ADMIN_REASON = (
    f"{ADMIN} lets any command past this guard; only the user sets it, when they "
    "start a session for admin work. Ask them instead."
)


def sets(name: str) -> re.Pattern[str]:
    """Setting NAME: NAME=1, "NAME": "1", environ["NAME"] = "1", -e/--env NAME."""
    return re.compile(name + r"""["'\\\]]*\s*[:=]|(?:-e|--env)[\s=]+["']?""" + name)


SETS_ADMIN = sets(ADMIN)
WRITES = re.compile(
    r"(\bsed\b[^|;&]*\s-i|\btee\b|\bmv\b|\bcp\b|\brm\b|\btouch\b|\bln\b|"
    r"\btruncate\b|\bdd\b|\bshred\b|\bperl\b[^|;&]*\s-i|\bpython3?\b|\buv\b)"
)
REDIRECT = re.compile(r">")
SQLITE = re.compile(r"\bsqlite3\b(?![^|;&]*\s-readonly\b)")
# Redirects that write nothing: to /dev/null, or one stream into another.
HARMLESS = re.compile(r"\d?>>?\s*/dev/null|\d?>&\d")
# Quoted text that still runs as shell: sh -c, eval, $(...) and backticks.
REPARSED = re.compile(r"\b(?:ba|z|da|k)?sh\s+(?:-\w+\s+)*-\w*c|\beval\b|\$\(|`")
# track itself, by name or path, alone on the line.
TRACK = re.compile(r"\s*(?:\S*/)?track(?:-mcp)?(?:\s[^;&|<>]*)?$")


def is_under(path: str, root: Path) -> bool:
    try:
        return Path(os.path.expanduser(path)).resolve().is_relative_to(root)
    except (OSError, ValueError):
        return False


def is_database(path: str) -> bool:
    try:
        resolved = Path(os.path.expanduser(path)).resolve()
    except (OSError, ValueError):
        return False
    target = DB.resolve()
    return resolved.parent == target.parent and resolved.name.startswith(target.name)


PATCHED = re.compile(
    r"^\*\*\* (?:Add|Update|Delete) File: (.+)$|^\*\*\* Move to: (.+)$", re.M
)


def patched(patch: str) -> list[str]:
    """The files a Codex apply_patch writes, deletes or moves to."""
    return [(a or b).strip() for a, b in PATCHED.findall(patch)]


def deny(reason: str = REASON) -> NoReturn:
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            }
        )
    )
    sys.exit(0)


def mentions(command: str, cwd: str) -> bool:
    home = str(Path.home())
    folder = str(DB.parent)
    names = {folder, folder.replace(home, "~", 1), folder.replace(home, "$HOME", 1)}
    if any(name in command for name in names):
        return True
    # A leading cd sets where the rest runs, so it, not the session's cwd, counts.
    lead = re.match(r"\s*cd\s+([^\s;&|]+)\s*&&", command)
    where = lead.group(1) if lead else cwd
    return bool(where) and is_under(where, DB.parent) and DB.name in command


def unquoted(command: str) -> str:
    """The command with quoted and escaped text blanked: a > there is no redirect."""
    out = []
    quote = ""
    escaped = False
    for char in command:
        if escaped:
            escaped = False
            out.append(" ")
        elif char == "\\" and quote != "'":
            escaped = True
            out.append(" ")
        elif quote:
            if char == quote:
                quote = ""
            out.append(char if not quote else " ")
        else:
            if char in "'\"":
                quote = char
            out.append(char)
    return "".join(out)


def main() -> None:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return
    tool = event.get("tool_name", "")
    data = event.get("tool_input", {})
    path = data.get("file_path") or data.get("notebook_path") or ""
    in_source = bool(path) and any(is_under(path, root) for root in SOURCES)
    if not in_source and SETS_ADMIN.search(json.dumps(data)):
        deny(ADMIN_REASON)
    if os.environ.get(ADMIN) == "1":
        return
    if tool == "apply_patch":
        patch = data.get("command") or data.get("patch") or data.get("input") or ""
        if isinstance(patch, list):
            patch = "\n".join(map(str, patch))
        if any(is_database(path) for path in patched(str(patch))):
            deny()
        return
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        if path and is_database(path):
            deny()
        return
    if tool != "Bash":
        return
    command = data.get("command", "")
    if TRACK.fullmatch(command):
        return
    if not mentions(command, event.get("cwd", "")):
        return
    cleaned = HARMLESS.sub(" ", command)
    if WRITES.search(cleaned) or SQLITE.search(cleaned):
        deny()
    shell = command if REPARSED.search(command) else unquoted(command)
    if REDIRECT.search(HARMLESS.sub(" ", shell)):
        deny()


if __name__ == "__main__":
    main()
