#!/usr/bin/env python3
"""Usage: approvals.py REPO < records

Reads new review records (JSON lines) on stdin. For every pr/<id> branch
holding a commit that a new approval record names (commit-wide or one
file), checks whether every commit of origin/main..pr/<id> is approved and
moves track ticket <id> from review or wip to landing when it is.

A commit is approved when its last commit-wide approval record says
approved and not changes requested, and every file whose diff changed
since that approval carries a later per-file approval. "Changed" compares
the file's patch-id in the commit as it is now with the commit of the same
title on the branch at approval time (from the branch reflog), so a rebase
that keeps the hunks keeps the approval.

Prints one line per ticket it moves, and per commit that still waits
(on stderr), so the waiter can show why a branch is not landing.
"""

import json
import re
import subprocess
import sys
from datetime import datetime

repo = sys.argv[1]
TRK = f"{repo}/.claude/bin/trk.py"


def git(*args):
    return subprocess.run(
        ["git", "-C", repo, *args], capture_output=True, text=True
    ).stdout


def trk(calls):
    return subprocess.run(
        ["python3", TRK, json.dumps(calls)],
        capture_output=True,
        text=True,
        cwd=repo,
    ).stdout


def ts(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def records():
    out = []
    with open(f"{repo}/.git/review.jsonl") as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def patch_ids(commit):
    """Per file, the changed lines of commit (context and line numbers
    left out, so a rebase over nearby edits keeps the same id)."""
    ids = {}
    for path in git(
        "diff-tree", "--no-commit-id", "--name-only", "-r", commit
    ).split():
        diff = git("diff", "-U0", f"{commit}^", commit, "--", path)
        ids[path] = "\n".join(
            line
            for line in diff.splitlines()
            if line[:1] in "+-" and line[:3] not in ("+++", "---")
        )
    return ids


def commit_at(branch, when, subject):
    """The commit titled subject on branch as it stood at time when."""
    tip = None
    for line in git(
        "reflog", "show", "--date=unix", "--format=%H %gd", branch
    ).splitlines():
        m = re.match(r"(\S+) .*@\{(\d+)\}", line)
        if m and int(m.group(2)) <= when:
            tip = m.group(1)
            break
    if not tip:
        return None
    for line in git("log", "--format=%H %s", "-n", "400", tip).splitlines():
        h, _, s = line.partition(" ")
        if s == subject:
            return h
    return None


def waiting(branch, recs):
    """Lists why commits of branch are not approved; empty when all are."""
    reasons = []
    for line in git(
        "log", "--format=%H %ct %s", f"origin/main..{branch}"
    ).splitlines():
        h, ct, subject = line.split(" ", 2)
        mine = [
            r
            for r in recs
            if r.get("type") == "approval" and r.get("commit_title") == subject
        ]
        whole = [r for r in mine if not r.get("path")]
        if not whole:
            reasons.append(f"{h[:9]} {subject}: not approved")
            continue
        last = whole[-1]
        if not last.get("approved") or last.get("changes_requested"):
            reasons.append(f"{h[:9]} {subject}: not approved")
            continue
        when = ts(last["created"])
        if when >= int(ct):
            continue
        old = None
        for ref in [branch] + git(
            "for-each-ref",
            "--format=%(refname:short)",
            "refs/heads/pr/",
            "refs/heads/land/",
        ).split():
            old = commit_at(ref, when, subject)
            if old:
                break
        now = patch_ids(h)
        before = patch_ids(old) if old else {}
        for path, pid in now.items():
            if before.get(path) == pid:
                continue
            marks = [
                r
                for r in mine
                if r.get("path") == path and ts(r["created"]) >= when
            ]
            ok = marks and marks[-1].get("approved")
            if not ok:
                reasons.append(
                    f"{h[:9]} {subject}: {path} changed since approval"
                )
    return reasons


titles = set()
for line in sys.stdin:
    try:
        r = json.loads(line)
    except ValueError:
        continue
    if r.get("type") == "approval" and r.get("approved"):
        titles.add(r.get("commit_title"))
if not titles:
    sys.exit(0)

recs = records()
branches = {}
for b in git(
    "for-each-ref", "--format=%(refname:short)", "refs/heads/pr/"
).split():
    subjects = set(git("log", "--format=%s", f"origin/main..{b}").splitlines())
    if subjects & titles:
        branches[b[3:]] = b

projects = re.findall(
    r"^(?:track_projects -> )?(\S+)\s+\[", trk([["track_projects", {}]]), re.M
)
for tid, branch in branches.items():
    why = waiting(branch, recs)
    if why:
        for w in why:
            print(f"{branch}: {w}", file=sys.stderr)
        continue
    for project in projects:
        listing = trk([["track_list", {"project": project}]])
        m = re.search(rf"^ *(review|wip) +{re.escape(tid)} ", listing, re.M)
        if m:
            print("WOULD", tid) if __import__("os").environ.get(
                "DRY"
            ) else print(
                trk(
                    [
                        [
                            "track_set",
                            {
                                "project": project,
                                "id": tid,
                                "status": "landing",
                            },
                        ]
                    ]
                ).strip()
            )
