#!/usr/bin/env python3
"""Usage: changes-requested.py REPO < records

Reads review records (JSON lines) on stdin. For every comment the user
wrote on a branch pr/<id>, sets the track ticket <id> to wip (changes
requested): a leaf in review goes to wip; for a group, every leaf in
review goes to wip. Prints one line per change. Uses REPO/.claude/bin/trk.py.
"""

import json
import re
import subprocess
import sys

repo = sys.argv[1]
TRK = f"{repo}/.claude/bin/trk.py"


def trk(calls):
    out = subprocess.run(
        ["python3", TRK, json.dumps(calls)],
        capture_output=True,
        text=True,
        cwd=repo,
    ).stdout
    return out


ids = set()
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        r = json.loads(line)
    except ValueError:
        continue
    if r.get("author") == "claude" or "text" not in r:
        continue
    branch = r.get("branch") or ""
    if branch.startswith("pr/"):
        ids.add(branch[3:])
if not ids:
    sys.exit(0)

projects = re.findall(
    r"^(?:track_projects -> )?(\S+)\s+\[", trk([["track_projects", {}]]), re.M
)
for project in projects:
    listing = trk([["track_list", {"project": project}]])
    rows = [
        (m.start(2) - m.start(0), m.group(1), m.group(2))
        for m in re.finditer(
            r"^ *(done|landing|review|wip|todo|hold|none) +(\S+) ",
            listing.split("\n", 1)[-1],
            re.M,
        )
    ]
    for i, (indent, status, tid) in enumerate(rows):
        if tid not in ids:
            continue
        # The ticket and every row nested under it.
        family = [(status, tid)]
        for ind2, st2, id2 in rows[i + 1 :]:
            if ind2 <= indent:
                break
            family.append((st2, id2))
        leaves = family[1:] or family
        calls = [
            [
                "track_set",
                {
                    "project": project,
                    "id": t,
                    "status": "wip",
                    "reason": "changes requested in review",
                },
            ]
            for s, t in leaves
            if s == "review"
        ]
        if calls:
            print(trk(calls).strip())
        ids.discard(tid)
