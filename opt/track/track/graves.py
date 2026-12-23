"""What becomes of buried items over time.

A bury hides an item (remote.bury). After DEEP_DAYS its bury sinks: no
view shows the item any more, buried items shown or not, but it is kept
and `track dig` finds it; unburying digs it up. After PURGE_DAYS it is
deleted for good, with its events. A purged remote item leaves its key and
what it looked like when buried, so a sync that sees it unchanged leaves it
out; once it changes remotely it comes back as a new item.
"""

from __future__ import annotations

import datetime
import json
import sqlite3

from . import changes
from . import remote as rem
from .store import PURGE_DAYS, Store, days_ago, now


def sink(store: Store) -> int:
    """Stores the burial of the items whose bury has grown old enough to
    sink since it was last worked out; how many sank."""
    found = store.items.sinking()
    if found:
        with store.atomic():
            store.items.set_buried(found)
    return len(found)


def sunk_rows(store: Store) -> list[sqlite3.Row]:
    """The sunk items, still there for digging up, oldest bury first."""
    sunk = rem.sunk(store)
    found = [r for r in store.items.overdue(now()) if r["id"] in sunk]
    return sorted(found, key=lambda r: r["buried_at"])


def dig_list(store: Store) -> str:
    """The sunk items, one line each: when it was buried and its name."""
    lines = []
    for row in sunk_rows(store):
        name = (
            row["ext_key"]
            if row["source"] != "local"
            else f"{row['project']}/{row['slug']}"
        )
        lines.append(f"{row['buried_at'][:10]}  {name}  {row['title'] or ''}".rstrip())
    if not lines:
        return "nothing has sunk"
    return "\n".join(lines)


def purge(store: Store, at: datetime.datetime | None = None) -> list[str]:
    """Deletes for good what was buried PURGE_DAYS before `at` (now): a
    local ticket with everything under it, a remote item leaving only its
    tombstone. Names what went."""
    gone: list[str] = []
    overdue = store.items.overdue(days_ago(PURGE_DAYS, at))
    by_project: dict[str, list[str]] = {}
    remote: list[sqlite3.Row] = []
    for row in overdue:
        if row["kind"] in ("ticket", "mr") and row["source"] != "local":
            remote.append(row)
        elif row["kind"] == "ticket":
            by_project.setdefault(row["project"], []).append(row["slug"])
    for name, slugs in by_project.items():
        if name not in store.projects():
            continue
        plan = store.load(name)
        present = {r["id"] for r in plan.rows}
        slugs = [s for s in slugs if s in present]
        if not slugs:
            continue
        taken = changes.deletion(plan, slugs)
        ids = [store.item_id(name, slug) for slug in taken]
        with store.atomic():
            changes.delete(store, plan, slugs)
            store.items.erase(ids)
        gone += [f"{name}/{slug}" for slug in taken]
    for row in remote:
        burial = json.loads(row["payload"])
        with store.atomic():
            store.items.forget(
                row["source"],
                row["ext_key"],
                json.dumps(burial.get("fingerprint", {}), sort_keys=True),
                now(),
            )
            store.items.erase([row["id"]])
        gone.append(row["ext_key"])
    return gone


def tidy(store: Store) -> tuple[int, list[str]]:
    """Sinks what is due and purges what is overdue: how many sank, and
    what went for good."""
    gone = purge(store)
    return sink(store), gone
