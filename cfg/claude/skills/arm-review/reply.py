#!/usr/bin/env python3
"""Usage: reply.py REPO PARENT_ID TEXT

Appends a reply by claude to REPO/.git/review.jsonl, copying the anchor
(branch, commit_title, path, side, line_text, line) from the parent record.
"""

import datetime
import json
import sys
import uuid

repo, parent_id, text = sys.argv[1:4]
path = f"{repo}/.git/review.jsonl"
parent = None
with open(path) as f:
    for line in f:
        line = line.strip()
        if line:
            record = json.loads(line)
            if record.get("id") == parent_id:
                parent = record
if parent is None:
    sys.exit(f"no record {parent_id}")
reply = {
    "id": uuid.uuid4().hex[:6],
    "author": "claude",
    "text": text,
    "created": datetime.datetime.now(datetime.UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    ),
    "reply_to": parent_id,
    "status": "open",
}
for key in ("branch", "commit_title", "path", "side", "line_text", "line"):
    reply[key] = parent.get(key)
with open(path, "a") as f:
    f.write(json.dumps(reply, ensure_ascii=False) + "\n")
print(reply["id"])
