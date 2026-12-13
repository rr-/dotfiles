#!/bin/bash
# Usage: review-wait.sh REPO SEEN_FILE [PROJECT]
# Waits until track has news from the user for REPO (git review comments,
# replies, approvals and review closes, decision answers, messages on
# items), prints it as JSON lines and exits. git review keeps its records
# in track since 2026-12-06; REPO/.git/review.jsonl is no longer written.
# SEEN_FILE is track's seen file: the first run only marks what is there
# as seen. PROJECT limits the news to one track project.
repo=$(cd "$1" && git rev-parse --show-toplevel) || exit 2
# Runs from the repo: a caller's directory (a worktree) may be removed while
# this waits, and track fails in a deleted directory.
cd "$repo" || exit 2
seen=$2
args=()
[ -n "${3:-}" ] && args=(--project "$3")
# An old line-count seen file from the review.jsonl waiter: start over.
[ -f "$seen" ] && ! grep -q '|' "$seen" && rm -f "$seen"
[ -f "$seen" ] || track inbox "${args[@]}" "$seen" > /dev/null || exit 2
while true; do
  # A failing track must end the wait loudly: polling on would wait blind.
  raw=$(track inbox "${args[@]}" "$seen") || {
    rc=$?
    echo "review-wait: track inbox failed (rc $rc); re-arm the waiter" >&2
    exit 3
  }
  out=$(printf '%s\n' "$raw" | REPO="$repo" python3 -c '
import json, os, sys
for line in sys.stdin:
    line = line.strip()
    if not line.startswith("{"):
        continue
    r = json.loads(line)
    if r.get("repo") in (None, os.environ["REPO"]):
        print(line[:800])
')
  [ -n "$out" ] && { echo "$out"; exit 0; }
  sleep 15
done
