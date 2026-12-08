"""Deny commits and pull request texts that carry Claude attribution.

Looks at Bash commands that write a commit message (git commit, git
commit-tree, git merge/tag messages, git rebase with a reworded message) or a
pull request / issue text (gh pr create/edit/comment/review/merge, gh issue,
gh api), and at the files they read the text from (-F/--file/--body-file,
gh api's @file fields). Anything matching Claude attribution -- a
Co-Authored-By trailer naming Claude or anthropic.com, "Generated with
Claude Code", the claude.com/claude-code link -- gets the command denied.

Repositories under ~/work/wpp and ~/work/nordhealth are exempt.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

EXEMPT = [Path.home() / "work" / "wpp", Path.home() / "work" / "nordhealth"]

LITTER = re.compile(
    r"co-authored-by:[^\n]*(claude|anthropic)"
    r"|noreply@anthropic\.com"
    r"|generated (with|by) \[?claude"
    r"|claude\.com/claude-code"
    r"|claude\.ai/code"
    r"|\U0001f916[^\n]*claude",
    re.IGNORECASE,
)

# commands whose text ends up in a commit message or on GitHub
WRITES_TEXT = re.compile(
    r"\bgit\b[^\n|;&]*\b(commit|commit-tree|merge|tag|notes|rebase|cherry-pick|revert)\b"
    r"|\bgh\s+(pr|issue|api|release)\b",
)

# options that name a file the text is read from
FILE_OPTION = re.compile(
    r"(?:^|\s)(?:-F|--file|--body-file|--notes-file)(?:=|\s+)(\"[^\"]+\"|'[^']+'|\S+)"
)
# gh api -F field=@file / --input file
API_FILE = re.compile(
    r"=@(\"[^\"]+\"|'[^']+'|\S+)|--input(?:=|\s+)(\"[^\"]+\"|'[^']+'|\S+)"
)
CD = re.compile(r"(?:^|[;&|]\s*)cd\s+(\"[^\"]+\"|'[^']+'|\S+)")
GIT_C = re.compile(r"\bgit\s+-C\s+(\"[^\"]+\"|'[^']+'|\S+)")

REASON = (
    "Claude attribution in a commit message or pull request text: {what}. "
    "The user wants none of it (no Co-Authored-By trailer, no "
    "'Generated with Claude Code' line). Remove it and run the command again."
)


def _unquote(word: str) -> str:
    if len(word) >= 2 and word[0] == word[-1] and word[0] in "\"'":
        return word[1:-1]
    return word


def _resolve(word: str, cwd: Path) -> Path:
    path = Path(os.path.expanduser(os.path.expandvars(_unquote(word))))
    return path if path.is_absolute() else cwd / path


def _exempt(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    return any(resolved == root or root in resolved.parents for root in EXEMPT)


def check(command: str, cwd: str) -> str | None:
    """The reason to deny `command` run in `cwd`, or None."""
    if not WRITES_TEXT.search(command):
        return None
    base = Path(cwd or os.getcwd())
    places = [base]
    places += [_resolve(m.group(1), base) for m in CD.finditer(command)]
    places += [_resolve(m.group(1), base) for m in GIT_C.finditer(command)]
    if any(_exempt(p) for p in places):
        return None

    texts = [("the command", command)]
    for match in FILE_OPTION.finditer(command):
        texts.append((match.group(1), match.group(1)))
    for match in API_FILE.finditer(command):
        word = match.group(1) or match.group(2)
        texts.append((word, word))
    for label, text in texts:
        if text is command:
            found = LITTER.search(text)
        else:
            path = _resolve(text, base)
            try:
                found = LITTER.search(path.read_text(errors="replace"))
            except OSError:
                continue
            label = str(path)
        if found:
            return REASON.format(what=f"{found.group(0)!r} in {label}")
    return None


def main() -> None:
    payload = json.load(sys.stdin)
    if payload.get("tool_name", "Bash") != "Bash":
        return
    command = payload.get("tool_input", {}).get("command", "")
    reason = check(command, payload.get("cwd", ""))
    if reason is None:
        return
    json.dump(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        },
        sys.stdout,
    )


if __name__ == "__main__":
    main()
