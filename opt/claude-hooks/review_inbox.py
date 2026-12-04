"""Add the user's new review.jsonl records to each prompt as context.

Wire it to UserPromptSubmit. When the session works in a git repository
whose common dir holds review.jsonl, every record by the user (comments
by "me" and whole-commit approvals) that neither this hook nor a running
review-wait.sh waiter has seen goes in as context. Like the waiter, it
remembers records by content in a seen file, one per session; the first
prompt of a session only marks what is there as seen.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# seen files of sessions untouched this long are deleted
STALE_SECONDS = 7 * 24 * 3600
# Claude Code caps a hook's context at 10,000 characters
CONTEXT_LIMIT = 9500
RECORD_LIMIT = 500


def state_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or os.path.expanduser("~/.cache")
    return Path(base) / "claude-hooks" / "review-inbox"


def review_file(cwd: str) -> Path | None:
    try:
        common = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    path = Path(common) / "review.jsonl"
    return path if path.is_file() else None


def read_lines(path: Path) -> set[str]:
    try:
        return {line for line in path.read_text().splitlines() if line}
    except OSError:
        return set()


def waiter_seen(review: Path) -> set[str]:
    """Lines the seen files of running review-wait.sh waiters on review
    hold: those records reach the session through the waiter."""
    seen: set[str] = set()
    for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            args = cmdline.read_bytes().split(b"\0")
        except OSError:
            continue
        words = [arg.decode(errors="replace") for arg in args if arg]
        for index, word in enumerate(words):
            if not word.endswith("review-wait.sh"):
                continue
            if len(words) < index + 3:
                break
            repo, seen_file = words[index + 1 : index + 3]
            cwd = cmdline.parent / "cwd"
            try:
                base = os.readlink(cwd)
            except OSError:
                base = "/"
            target = Path(base, repo, ".git", "review.jsonl")
            if target.resolve() == review.resolve():
                seen |= read_lines(Path(base, seen_file))
            break
    return seen


def by_user(line: str) -> bool:
    try:
        record = json.loads(line)
    except ValueError:
        return False
    if record.get("author", "me") != "me":
        return False
    return "text" in record or (
        record.get("type") == "approval" and not record.get("path")
    )


def clean_stale(directory: Path, now: float) -> None:
    for path in directory.iterdir():
        try:
            if now - path.stat().st_mtime > STALE_SECONDS:
                path.unlink()
        except OSError:
            pass


def main() -> None:
    payload = json.load(sys.stdin)
    session = re.sub(r"[^A-Za-z0-9_-]", "", payload.get("session_id", ""))
    review = review_file(payload.get("cwd") or os.getcwd())
    if not session or not review:
        return
    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    seen_file = directory / f"{session}.seen"
    lines = read_lines(review)
    first = not seen_file.exists()
    seen = read_lines(seen_file)
    new = lines - seen
    seen_file.write_text("".join(f"{line}\n" for line in sorted(seen | lines)))
    clean_stale(directory, time.time())
    if first:
        return
    new -= waiter_seen(review)
    records = sorted(
        (line for line in new if by_user(line)),
        key=lambda line: json.loads(line).get("created", ""),
    )
    if not records:
        return
    context = f"New review records by the user in {review}:"
    for shown, line in enumerate(records):
        record = json.dumps(json.loads(line), ensure_ascii=False)
        entry = "\n" + record[:RECORD_LIMIT]
        if len(context) + len(entry) > CONTEXT_LIMIT:
            context += f"\n({len(records) - shown} more; read the file)"
            break
        context += entry
    json.dump(
        {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": context,
            }
        },
        sys.stdout,
    )


if __name__ == "__main__":
    main()
