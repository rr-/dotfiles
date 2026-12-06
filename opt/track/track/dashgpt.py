"""Bring dashgpt's ledger over: its items, history log, actions and the
reviewer rotation cache. dashgpt's database is only read.

- tracked_items become remote items of the nordhealth GitLab and Linear
  connectors, unless a sync already holds them; they keep dashgpt's last
  observation (synced at its last_seen), so the next sync fetches the
  open ones again. dashgpt's mr:PROJECT:IID stays findable as a key.
- history_items become events of the same kinds (nudged, nudge_cleared,
  task_flagged, task_resolved, addressing_started, addressing_ended,
  note, item_updated), each once: their keys make a rerun add nothing.
  A key dashgpt logged but stopped tracking becomes a ticket the next
  sync fills in.
- actions dashgpt kept outside its history (the mechanical ledger) come
  over as dashgpt_action events: what was sent and merged, for the record;
  one with no task in the history and still open becomes a task.
- reviewer_rotation_cache, reviewer_buddy and reviewer_unavailable are
  copied for the nordhealth rules.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from . import config as configuration
from . import paths
from . import remote as rem
from .config import Config
from .model import TrackError
from .store import Store

DEFAULT = Path.home() / "work/nordhealth/dashgpt/dashgpt.sqlite3"
MR_URL = re.compile(r"https?://[^/]+/(.+?)/-/merge_requests/(\d+)")
KINDS = {
    "note": "note",
    "item_updated": "dashgpt_item_updated",
    "nudged": "nudged",
    "nudge_cleared": "nudge_cleared",
    "task_flagged": "task_flagged",
    "task_resolved": "task_resolved",
    "addressing_started": "addressing_started",
    "addressing_ended": "addressing_ended",
}
TABLES = ("reviewer_rotation_cache", "reviewer_buddy", "reviewer_unavailable")


def connector_names(cfg: Config, identity: str = "nordhealth") -> dict[str, str]:
    """The identity's GitLab and Linear connectors; the usual names without."""
    found = {"gitlab": "nh-gitlab", "linear": "nh-linear"}
    for c in cfg.connectors.values():
        if c.identity == identity and c.kind in found:
            found[c.kind] = c.name
    return found


def open_source(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise TrackError(f"{path}: no dashgpt database")
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def tables(db: sqlite3.Connection) -> set[str]:
    return {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }


def mr_remote(key: str, extra: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """An MR's key, state and remote JSON from dashgpt's observation."""
    url = extra.get("web_url") or ""
    match = MR_URL.match(url)
    _, project, iid = key.split(":")
    full = f"{match.group(1)}!{match.group(2)}" if match else f"{project}!{iid}"
    state = {"opened": "open", "merged": "merged", "closed": "closed"}.get(
        extra.get("mr_state") or "", "open"
    )
    if state == "open" and extra.get("draft"):
        state = "draft"
    required = extra.get("approvals_required") or 0
    left = extra.get("approvals_left")
    observer = extra.get("observer_username") or ""
    threads = [
        {
            "id": d.get("id"),
            "resolved": d.get("status") == "resolved",
            "last_author": d.get("author", ""),
            "snippet": d.get("snippet", ""),
            "path": d.get("path"),
            "status": d.get("status"),
        }
        for d in extra.get("open_discussions") or []
    ]
    remote = {
        "url": url,
        "updated": extra.get("updated_at") or "",
        "ref": f"{full.rsplit('/', 1)[-1]}",
        "state": state,
        "pipeline": extra.get("pipeline_status") or "",
        "pipeline_id": extra.get("pipeline_id"),
        "approvals": [max(0, required - (left or 0)), required],
        "approved": left == 0,
        "approvals_left": left,
        "approved_by": extra.get("approved_by") or [],
        "threads_open": extra.get("unresolved_threads") or 0,
        "threads_on_me": sum(
            1 for t in threads if t["status"] in ("needs_response", "addressed_in_code")
        ),
        "threads": threads,
        "conflicts": bool(extra.get("has_conflicts")),
        "head_sha": extra.get("head_sha"),
        "reviewers": extra.get("reviewer_usernames") or [],
        "role": ["author"],
        "me": observer,
        "author": extra.get("author_username") or observer,
        "draft": bool(extra.get("draft")),
        "created": extra.get("created_at"),
        "manual_jobs": extra.get("manual_jobs"),
        "project_id": int(project) if project.isdigit() else project,
        "iid": int(iid) if iid.isdigit() else iid,
        "legacy": key,
        "imported": "dashgpt",
    }
    return full, state, remote


def ticket_remote(extra: dict[str, Any], done: bool) -> tuple[str, dict[str, Any]]:
    status = extra.get("status_name") or ("Done" if done else "")
    status_type = extra.get("status_type") or ("completed" if done else "unsynced")
    return status, {
        "url": extra.get("url") or "",
        "updated": extra.get("updated_at") or "",
        "status": status,
        "status_type": status_type,
        "assignee": extra.get("assignee_name") or "",
        "mine": True,
        "group": extra.get("project_name") or "",
        "parent": extra.get("parent_ticket") or "",
        "imported": "dashgpt",
    }


class Import:
    def __init__(self, store: Store, cfg: Config) -> None:
        self.store, self.cfg = store, cfg
        self.names = connector_names(cfg)
        self.ids: dict[str, int] = {}
        self.counts: dict[str, int] = {}

    def count(self, what: str, n: int = 1) -> None:
        self.counts[what] = self.counts.get(what, 0) + n

    def item(
        self,
        key: str,
        kind: str,
        ext_key: str,
        title: str,
        state: str,
        remote: dict[str, Any],
        seen: str,
    ) -> int:
        found = rem.find(self.store, key) or rem.find(self.store, ext_key)
        if found is not None:
            self.count("items already there")
            return found["id"]
        source = self.names["gitlab" if kind == "mr" else "linear"]
        at = rem.local_time(seen) or None
        cursor = self.store.db.execute(
            "INSERT INTO items (identity, kind, source, ext_key, project, slug, title,"
            " state, remote, synced_at, created, updated) VALUES"
            " ('nordhealth', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                kind,
                source,
                ext_key,
                rem.project_of(source),
                ext_key,
                title,
                state,
                json.dumps(remote, ensure_ascii=False),
                at,
                at or self.store.tx_at,
                at or self.store.tx_at,
            ),
        )
        item = cursor.lastrowid or 0
        self.store.event(
            item, "discover", {"imported": "dashgpt"}, at=at, key=f"dashgpt:item:{key}"
        )
        self.count("items imported")
        return item

    def tracked(self, rows: Iterable[sqlite3.Row]) -> None:
        for row in rows:
            data = json.loads(row["data"])
            key, extra = data["key"], data.get("extra") or {}
            if data.get("kind") == "mr":
                full, state, remote = mr_remote(key, extra)
                if data.get("done") and state in ("open", "draft"):
                    state = remote["state"] = "closed"
                item = self.item(
                    key,
                    "mr",
                    full,
                    extra.get("title") or "",
                    state,
                    remote,
                    data.get("last_seen", ""),
                )
                if extra.get("ticket_ref"):
                    self.store.link(item, f"key:{extra['ticket_ref']}", "key")
            else:
                status, remote = ticket_remote(extra, bool(data.get("done")))
                item = self.item(
                    key,
                    "ticket",
                    key,
                    extra.get("title") or "",
                    status,
                    remote,
                    data.get("last_seen", ""),
                )
            self.ids[key] = item

    def item_for(self, key: str) -> int:
        if key in self.ids:
            return self.ids[key]
        found = rem.find(self.store, key)
        if found is not None:
            self.ids[key] = found["id"]
            return found["id"]
        if key.startswith("mr:"):
            raise TrackError(f"{key}: an MR dashgpt never tracked")
        # A ticket dashgpt logged but no longer tracks: the next sync fills it in.
        status, remote = ticket_remote({}, False)
        self.ids[key] = self.item(key, "ticket", key, "", status, remote, "")
        self.count("tickets only the history named")
        return self.ids[key]

    def history(self, rows: Iterable[sqlite3.Row]) -> set[str]:
        tasks: set[str] = set()
        for row in rows:
            payload = json.loads(row["payload"])
            if payload.get("task_id"):
                tasks.add(payload["task_id"])
            kind = KINDS.get(row["kind"], f"dashgpt_{row['kind']}")
            if kind == "note":
                payload = {
                    "heading": "dashgpt",
                    "text": payload.get("text", ""),
                    "author": payload.get("author", ""),
                }
            try:
                item = self.item_for(row["key"])
            except TrackError:
                self.count("history rows skipped")
                continue
            added = self.store.event(
                item,
                kind,
                payload,
                at=rem.local_time(row["created_at"]) or None,
                key=f"dashgpt:{row['id']}",
                actor=str(payload.get("author") or "dashgpt"),
            )
            self.count("events imported" if added else "events already there")
        return tasks

    def actions(self, rows: Iterable[sqlite3.Row], tasks: set[str]) -> None:
        for row in rows:
            action = json.loads(row["data"])
            detail = action.get("detail") or {}
            for key in detail.get("keys") or []:
                try:
                    item = self.item_for(key)
                except TrackError:
                    self.count("action keys skipped")
                    continue
                created = rem.local_time(action.get("created_at") or "") or None
                payload = {"id": row["id"], **action}
                added = self.store.event(
                    item,
                    "dashgpt_action",
                    payload,
                    at=created,
                    key=f"dashgpt:action:{row['id']}:{key}",
                    actor="dashgpt",
                )
                self.count("actions imported" if added else "actions already there")
                if (
                    row["id"] not in tasks
                    and action.get("status") in ("proposed", "confirmed")
                    and action.get("kind") != "send_slack_nudge"
                ):
                    self.store.event(
                        item,
                        "task_flagged",
                        {
                            "task_id": row["id"],
                            "summary": detail.get("summary") or action.get("kind"),
                            "criteria": detail,
                            "task_kind": action.get("kind"),
                            "status": action.get("status"),
                        },
                        at=created,
                        key=f"dashgpt:action-task:{row['id']}:{key}",
                        actor="dashgpt",
                    )

    def caches(self, source: sqlite3.Connection) -> None:
        present = tables(source)
        for table in TABLES:
            if table not in present:
                continue
            columns = [r[1] for r in source.execute(f"PRAGMA table_info({table})")]
            self.store.db.execute(
                f"CREATE TABLE IF NOT EXISTS {table} ("
                + ", ".join(
                    f"{c} TEXT PRIMARY KEY" if i == 0 else f"{c} TEXT"
                    for i, c in enumerate(columns)
                )
                + ")"
            )
            for r in source.execute(f"SELECT * FROM {table}"):
                cursor = self.store.db.execute(
                    f"INSERT OR IGNORE INTO {table} ({', '.join(columns)}) VALUES"
                    f" ({', '.join('?' * len(columns))})",
                    tuple(r),
                )
                self.count(f"{table} rows", cursor.rowcount)


def run(store: Store, cfg: Config, path: Path) -> dict[str, int]:
    source = open_source(path)
    try:
        present = tables(source)
        job = Import(store, cfg)
        with store.atomic():
            if "tracked_items" in present:
                job.tracked(source.execute("SELECT * FROM tracked_items ORDER BY key"))
            tasks: set[str] = set()
            if "history_items" in present:
                tasks = job.history(
                    source.execute(
                        "SELECT * FROM history_items ORDER BY created_at, id"
                    )
                )
            if "actions" in present:
                job.actions(source.execute("SELECT * FROM actions ORDER BY id"), tasks)
            job.caches(source)
        return job.counts
    finally:
        source.close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="track import-dashgpt",
        description="Bring dashgpt's items, history, actions and reviewer rotation "
        "into track. dashgpt's database is only read; a rerun adds nothing.",
    )
    parser.add_argument("path", nargs="?", type=Path, default=DEFAULT)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="import into a copy of track's database and say what would come over",
    )
    a = parser.parse_args(argv)
    cfg = configuration.load()
    if not a.dry_run:
        store = Store(actor="dashgpt")
        try:
            counts = run(store, cfg, a.path)
        finally:
            store.close()
    else:
        with tempfile.TemporaryDirectory(prefix="track-dashgpt-") as scratch:
            copy = Path(scratch) / "copy.sqlite"
            if paths.db().exists():
                source = sqlite3.connect(f"file:{paths.db()}?mode=ro", uri=True)
                target = sqlite3.connect(copy)
                source.backup(target)
                target.close()
                source.close()
            store = Store(copy, actor="dashgpt")
            try:
                counts = run(store, cfg, a.path)
            finally:
                store.close()
    for what, n in sorted(counts.items()):
        print(f"{n:5} {what}")
    if a.dry_run:
        print("dry run: nothing was written")
