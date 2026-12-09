"""A remote item in words: for the live view's panel, track show and MCP."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from . import messages
from . import remote as rem
from . import state as states
from .config import Config
from .live import age
from .store import Store


def mr_line(remote: dict[str, Any], state: str) -> str:
    given, required = [*(remote.get("approvals") or []), 0, 0][:2]
    parts = [state]
    if remote.get("pipeline"):
        parts.append(f"pipeline {remote['pipeline']}")
    parts.append(
        f"approvals {given}/{required}"
        + (" ✓" if remote.get("approved") and states.human_approvals(remote) else "")
    )
    parts.append(
        f"{remote.get('threads_on_me', 0)} threads on you"
        f" ({remote.get('threads_open', 0)} open)"
    )
    for flag, words in (
        ("conflicts", "conflicts"),
        ("merge_queued", "merge queued"),
        ("mergeable", "mergeable"),
    ):
        if remote.get(flag):
            parts.append(words)
    return " · ".join(parts)


def event_line(event: sqlite3.Row) -> str:
    payload = json.loads(event["payload"])
    kind = event["kind"]
    if kind == "observe":
        said = ", ".join(
            f"{k} {v[0]}→{v[1]}" for k, v in payload.get("changed", {}).items()
        )
    elif kind == "resurface":
        said = "back, changed: " + ", ".join(payload.get("changed", {}))
    elif kind == "bury":
        said = "buried" + (f": {payload['reason']}" if payload.get("reason") else "")
    elif kind in ("nudged", "nudge_cleared"):
        said = f"@{payload.get('waiting_for', '?')}"
    elif kind in ("task_flagged", "task_resolved"):
        said = f"{payload.get('task_id', '')} {payload.get('summary') or payload.get('status') or ''}"
    elif kind == "note":
        said = payload.get("text", "")
    else:
        said = ", ".join(f"{k}={v}" for k, v in payload.items() if k != "fingerprint")
    return f"- {event['at'][:16].replace('T', ' ')} {kind} {said}".rstrip()


def kind_of(row: sqlite3.Row) -> str:
    """What an item is and where it lives: a local ticket in its plan, or a
    forge's ticket or change request and the connector that syncs it."""
    if row["source"] == "local":
        return f"local ticket · plan {row['project']}"
    what = "merge request" if row["kind"] == "mr" else "ticket"
    if row["kind"] == "mr" and "github" in row["source"]:
        what = "pull request"
    return f"{what} · {row['source']}"


def facts(store: Store, cfg: Config, row: sqlite3.Row) -> list[tuple[str, str]]:
    """What the item is, as (name, value) rows for the live view's grid."""
    from .tree import due_label

    remote = rem.remote_of(row)
    out = [("title", row["title"]), ("kind", kind_of(row))]
    if row["kind"] == "mr":
        given, required = [*(remote.get("approvals") or []), 0, 0][:2]
        out += [
            ("state", row["state"]),
            ("pipeline", str(remote.get("pipeline") or "—")),
            ("approvals", f"{given}/{required or '—'}"),
            (
                "threads",
                f"{remote.get('threads_on_me', 0)} on you,"
                f" {remote.get('threads_open', 0)} open",
            ),
            (
                "branch",
                f"{remote.get('source_branch', '')} → {remote.get('target_branch', '')}",
            ),
            ("author", f"@{remote.get('author', '?')}"),
        ]
        if remote.get("reviewers"):
            out.append(("reviewers", states.handles(remote["reviewers"])))
        flags = [
            words
            for flag, words in (
                ("conflicts", "conflicts"),
                ("merge_queued", "merge queued"),
                ("mergeable", "mergeable"),
            )
            if remote.get(flag)
        ]
        if flags:
            out.append(("flags", ", ".join(flags)))
    else:
        out += [
            ("status", row["state"]),
            ("assignee", remote.get("assignee") or "unassigned"),
        ]
        if remote.get("project"):
            out.append(("project", remote["project"]))
        if remote.get("target"):
            out.append(("due", due_label(str(remote["target"]))))
        if remote.get("parent"):
            out.append(("parent", remote["parent"]))
        if remote.get("labels"):
            out.append(("labels", ", ".join(remote["labels"])))
    if rem.burial(store, row["id"]) is not None:
        out.append(("buried", "hidden until it changes remotely"))
    out.append(("url", str(remote.get("url") or "")))
    out.append(
        ("synced", f"{row['source']}, {age(row['synced_at'] or '') or 'never'} ago")
    )
    return out


def local_facts(store: Store, row: sqlite3.Row) -> list[tuple[str, str]]:
    """A local ticket's grid: its claim and size, its branches, and each
    change request linked to it, as the forge last showed it."""
    claim = row["state"] + (f"·{row['reason']}" if row["reason"] else "")
    out = [("title", row["title"]), ("kind", kind_of(row)), ("state", claim)]
    if row["why"]:
        out.append(("why", row["why"]))
    if row["size"]:
        out.append(("size", row["size"]))
    if row["owner"]:
        out.append(("owner", row["owner"]))
    branches = [
        str(r["other"])
        for r in store.db.execute(
            "SELECT other FROM links WHERE item = ? AND via = 'branch' ORDER BY other",
            (row["id"],),
        )
    ]
    if branches:
        out.append(("branch", ", ".join(branches)))
    for other in sorted(rem.graph(store).of(row["id"])):
        mr = store.item(other)
        if mr is None or mr["deleted"] or mr["kind"] != "mr":
            continue
        remote = rem.remote_of(mr)
        given, required = [*(remote.get("approvals") or []), 0, 0][:2]
        bits = [mr["state"], str(remote.get("pipeline") or "no pipeline")]
        bits.append(f"{given}/{required or '—'} approvals")
        out.append((rem.label(mr), " · ".join(bits)))
        if remote.get("url"):
            out.append(("", str(remote["url"])))
    if row["updated"]:
        out.append(("changed", f"{age(row['updated']) or 'just now'} ago"))
    return out


def detail(
    store: Store, cfg: Config, row: sqlite3.Row, events: int = 12, head: bool = True
) -> str:
    """The item as Markdown: what it is, whose move, links, recent events;
    without head, only from the links on (the live view shows facts)."""
    remote = rem.remote_of(row)
    who = cfg.identity(row["identity"])
    b = states.of_row(store, cfg, row)
    lines = [f"# {rem.label(row)}  {row['title']}", ""]
    if row["kind"] == "mr":
        lines.append(f"- {mr_line(remote, row['state'])}")
        lines.append(
            f"- {remote.get('source_branch', '')} → {remote.get('target_branch', '')}"
            f" · by @{remote.get('author', '?')}"
            + (
                f" · reviewers {states.handles(remote['reviewers'])}"
                if remote.get("reviewers")
                else ""
            )
        )
    else:
        status = f"{row['state']} ({remote.get('status_type', '')})"
        lines.append(
            f"- {status} · {remote.get('assignee') or 'unassigned'}"
            + (f" · {remote['group']}" if remote.get("group") else "")
        )
    why = f" {b.why}" if b.why else ""
    lines.append(f"- {b.word}·{b.reason or '-'}: {b.glyph(who)}{why}")
    if rem.burial(store, row["id"]) is not None:
        lines.append("- buried: hidden until it changes remotely")
    lines.append(f"- {remote.get('url', '')}")
    lines.append(
        f"- {row['source']} · synced {age(row['synced_at'] or '') or 'never'} ago"
    )
    if not head:
        lines = []
    linked = [store.item(o) for o in sorted(rem.graph(store).of(row["id"]))]
    if linked:
        lines += ["", "## Linked", ""]
        for other in linked:
            if rem.is_remote(other):
                extra = (
                    mr_line(rem.remote_of(other), other["state"])
                    if other["kind"] == "mr"
                    else other["state"]
                )
                lines.append(f"- {rem.label(other)}  {other['title']} — {extra}")
            else:
                lines.append(
                    f"- {other['project']}/{other['slug']}  {other['title']} — {other['state']}"
                )
    threads = [t for t in remote.get("threads") or [] if not t.get("resolved")]
    if threads:
        lines += ["", "## Open threads", ""]
        for t in threads[:8]:
            where = f" ({t['path']})" if t.get("path") else ""
            lines.append(
                f"- @{t.get('last_author', '?')}{where}: {t.get('snippet', '')}"
            )
    said = messages.panel(store, row["id"])
    if said:
        lines += ["", said]
    found = store.db.execute(
        "SELECT * FROM events WHERE item = ? ORDER BY id DESC LIMIT ?",
        (row["id"], events),
    ).fetchall()
    if found:
        lines += ["", "## Events", ""] + [event_line(e) for e in found]
    return "\n".join(lines)


def as_dict(store: Store, cfg: Config, row: sqlite3.Row) -> dict[str, Any]:
    b = states.of_row(store, cfg, row)
    links = rem.graph(store).of(row["id"])
    return {
        "key": row["ext_key"],
        "ref": rem.label(row),
        "kind": row["kind"],
        "identity": row["identity"],
        "connector": row["source"],
        "title": row["title"],
        "state": row["state"],
        "whose": {
            "state": b.word,
            "reason": b.reason,
            "why": b.why,
            "since": b.since,
            "counted": b.counted,
        },
        "buried": rem.burial(store, row["id"]) is not None,
        "synced_at": row["synced_at"],
        "remote": rem.remote_of(row),
        "messages": messages.threads(store, row["id"]),
        "links": [
            rem.label(o) if rem.is_remote(o) else f"{o['project']}/{o['slug']}"
            for o in (store.item(i) for i in sorted(links))
        ],
    }
