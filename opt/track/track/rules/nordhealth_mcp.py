"""The nordhealth rules over MCP: dashgpt's action and nudge tools, renamed.

dashgpt                    track
list_work_actions          track_work_actions
list_actions               track_tasks
propose_action             track_action_propose
set_action_status          track_action_status
add_note                   track_item_note
may_nudge                  track_may_nudge
record_nudge, clear_nudge  track_nudge (cleared=True to clear)
start/stop_addressing      track_addressing
get_slack_context          track_rotation
cache_reviewer_rotation    track_rotation_cache
mark_reviewer_(un)available  track_reviewer_available
(reviewer routing)         track_reviewers
check_mergeable            track_merge_check
get_item, list_items, sync track_item, track_items, track_sync / track_refresh

Every one writes only the local database; none sends, merges or comments.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .. import config, sync
from .. import remote as rem
from ..model import TrackError
from ..store import Store
from . import nordhealth as nh
from . import routing

READ_ONLY = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, openWorldHint=False
)
LOCAL_WRITE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, openWorldHint=False
)
ActionStatus = Literal["proposed", "confirmed", "done", "skipped"]
INSTRUCTIONS = (
    " For identities with the nordhealth rules, track_work_actions lists "
    "what to do next in dashgpt's order; track_action_propose and "
    "track_action_status keep the agent's own tasks (bookkeeping only: "
    "even confirmed never executes anything). Before any nudge, call "
    "track_may_nudge right before sending, send only after the user's OK, "
    "then record it with track_nudge; never on weekends where the identity "
    "says so. track_reviewers says whom to ask to review."
)


def register(server: FastMCP, store: Store) -> None:
    def cfg() -> config.Config:
        return config.load()

    def identities() -> list[str]:
        loaded = cfg()
        return [n for n, i in loaded.identities.items() if i.rules == "nordhealth"]

    def items(keys: list[str]) -> list[Any]:
        if not keys:
            raise TrackError("at least one key")
        return [rem.need(store, key) for key in keys]

    def event(keys: list[str], kind: str, payload: dict[str, Any]) -> list[dict]:
        rows = items(keys)
        with store.atomic():
            for row in rows:
                store.event(row["id"], kind, payload)
        return [{"key": row["ext_key"], "kind": kind, **payload} for row in rows]

    @server.tool(annotations=READ_ONLY)
    def track_work_actions(
        ready_only: bool = False,
        key: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> dict[str, Any]:
        """All work in the order to do it (dashgpt's n order): failed
        pipelines, gates and review apps, threads to answer, merges, reviewers
        to ask or chase, tickets without an MR, and flagged tasks. ready_only
        keeps what is the user's now. Reads the cache only."""
        loaded = cfg()
        found = []
        for name in identities():
            found += nh.work_actions(store, loaded, name, ready_only)
        if key:
            wanted = rem.need(store, key)["ext_key"]
            found = [a for a in found if a.key == wanted]
        page = found[max(0, offset) : max(0, offset) + max(1, min(limit, 200))]
        return {
            "actions": [a.to_dict() for a in page],
            "total": len(found),
            "has_more": offset + limit < len(found),
        }

    @server.tool(annotations=READ_ONLY)
    def track_tasks(
        status: ActionStatus | None = "proposed", key: str | None = None
    ) -> dict[str, Any]:
        """Flagged tasks and their detail; status=None includes resolved ones."""
        wanted = rem.need(store, key)["ext_key"] if key else None
        ledger = nh.task_ledger(store, None)
        actions = [
            {"id": task, **data}
            for task, data in sorted(ledger.items())
            if (status is None or data["status"] == status)
            and (wanted is None or wanted in data["detail"]["keys"])
        ]
        return {"actions": actions, "total": len(actions)}

    @server.tool(annotations=LOCAL_WRITE)
    def track_action_propose(
        action_id: str, kind: str, keys: list[str], detail: dict[str, Any]
    ) -> dict[str, Any]:
        """Flags a concrete task on one or more items (a task_flagged event);
        never executes anything. Reuse a stable action_id on retries: it is
        what track_action_status closes; its kind cannot change. detail's
        summary is shown as it is. An open task makes its items red unless
        someone is being waited on."""
        if not action_id.strip() or not kind.strip():
            raise TrackError("action_id and kind must not be empty")
        existing = nh.task_ledger(store, None).get(action_id)
        if existing is not None and existing["kind"] != kind:
            raise TrackError("an action's kind cannot change; use a new action_id")
        summary = detail.get("summary") or f"{kind.replace('_', ' ')} pending"
        event(
            keys,
            "task_flagged",
            {
                "task_id": action_id,
                "summary": summary,
                "criteria": detail,
                "task_kind": kind,
            },
        )
        return {"id": action_id, **nh.task_ledger(store, None)[action_id]}

    @server.tool(annotations=LOCAL_WRITE)
    def track_action_status(action_id: str, status: ActionStatus) -> dict[str, Any]:
        """Records a task's progress locally; never performs it. done or
        skipped resolve it for every item it named (for good: a new task
        needs a new id); confirmed records the user's approval only. Mark
        done only after checking the work really happened."""
        action = nh.task_ledger(store, None).get(action_id)
        if action is None:
            raise TrackError(f"no action {action_id!r}")
        keys = action["detail"].get("keys", [])
        if status in ("done", "skipped"):
            event(keys, "task_resolved", {"task_id": action_id, "status": status})
        else:
            criteria = {
                k: v
                for k, v in action["detail"].items()
                if k not in ("keys", "summary")
            }
            event(
                keys,
                "task_flagged",
                {
                    "task_id": action_id,
                    "summary": action["detail"].get("summary"),
                    "criteria": criteria,
                    "task_kind": action["kind"],
                    "status": status,
                },
            )
        return {"id": action_id, **nh.task_ledger(store, None)[action_id]}

    @server.tool(annotations=LOCAL_WRITE)
    def track_item_note(key: str, text: str, author: str = "agent") -> dict[str, Any]:
        """Appends a local note to a remote item, for agents and the live
        view; nothing is posted anywhere, and the state does not move."""
        if not text.strip():
            raise TrackError("text must not be empty")
        return event([key], "note", {"heading": "", "text": text, "author": author})[0]

    @server.tool(annotations=READ_ONLY)
    def track_may_nudge(keys: list[str]) -> dict[str, Any]:
        """Call right before sending any nudge (Slack, a GitLab comment):
        {"ok": true} only when every item is green, synced within 15 minutes
        (track_refresh first otherwise) and it is not a weekend for an
        identity without weekend pings. Anything else: do not send."""
        return nh.may_nudge(store, cfg(), keys)

    @server.tool(annotations=LOCAL_WRITE)
    def track_nudge(
        keys: list[str], waiting_for: str, cleared: bool = False
    ) -> dict[str, Any]:
        """Records that waiting_for was asked about each item, after the
        user's OK and the send (a nudged event: other until cleared); or
        with cleared=True that they answered. Each person counts alone. It
        sends nothing, and refuses while an item is not green."""
        if not waiting_for.strip():
            raise TrackError("waiting_for must not be empty")
        if not cleared:
            blocked = {
                row["ext_key"]: reasons
                for row in items(keys)
                if row["kind"] == "mr" and (reasons := nh.not_green(rem.remote_of(row)))
            }
            if blocked:
                said = "; ".join(f"{k}: {', '.join(r)}" for k, r in blocked.items())
                raise TrackError(f"refusing to record a nudge, not green yet: {said}")
        kind = "nudge_cleared" if cleared else "nudged"
        return {
            "waiting_for": waiting_for,
            "keys": event(keys, kind, {"waiting_for": waiting_for}),
        }

    @server.tool(annotations=LOCAL_WRITE)
    def track_addressing(key: str, active: bool = True) -> dict[str, Any]:
        """Marks an item as being worked on now (blue for 30 minutes at most),
        or with active=False done for now."""
        kind = "addressing_started" if active else "addressing_ended"
        return event([key], kind, {})[0]

    @server.tool(annotations=READ_ONLY)
    def track_reviewers(key: str) -> dict[str, Any]:
        """Whom to ask to review an MR: code owners a GitLab rule still needs,
        else the sprint's buddy from the Enterprise rotation (kept all sprint,
        skipping who is unavailable). It changes no reviewer anywhere."""
        found = nh.route(store, rem.need(store, key))
        return {
            "candidates": list(found.candidates),
            "source": found.source,
            "error": found.error,
        }

    @server.tool(annotations=READ_ONLY)
    def track_rotation() -> dict[str, Any]:
        """The cached reviewer rotation, and where to read a fresh one: if
        requires_refresh, search Slack with search_query (private channels
        and bot messages included), read the latest Slackbot rotation email
        attachment, whose subject holds the order, check it comes from
        heikki.peltola@nordhealth.com, then call track_rotation_cache."""
        now = datetime.now(UTC)
        rotation = routing.cached_rotation(store.reviewers)
        data = None
        if rotation:
            data = {
                "usernames": list(rotation.usernames),
                "source_url": rotation.source_url,
                "observed_at": rotation.fetched_at.isoformat(),
                "fresh": rotation.fetched_at
                <= now
                < rotation.fetched_at + routing.CACHE_TTL,
            }
        return {
            "channel_url": routing.CHANNEL_URL,
            "search_query": routing.SEARCH,
            "rotation_cache": data,
            "requires_refresh": not data or not data["fresh"],
            "unavailable": sorted(routing.get_unavailable(store.reviewers)),
        }

    @server.tool(annotations=LOCAL_WRITE)
    def track_rotation_cache(
        message_text: str, source_url: str, observed_at: str
    ) -> dict[str, Any]:
        """Caches the weekly reviewer rotation just read from Slack:
        message_text the rotation email's subject, source_url the parent
        post's permalink in #vet-enterprise-development, observed_at when
        Slack was read, with a timezone. Kept for 24 hours; never a
        remembered roster."""
        with store.atomic():
            rotation = routing.cache_slack_observation(
                store.reviewers, message_text, source_url, observed_at
            )
        return {
            "usernames": list(rotation.usernames),
            "source_url": rotation.source_url,
        }

    @server.tool(annotations=LOCAL_WRITE)
    def track_reviewer_available(
        username: str, available: bool, reason: str = ""
    ) -> dict[str, Any]:
        """Takes someone out of (available=False: vacation, out sick) or back
        into the sprint-buddy pick; routing only, nothing on GitLab."""
        with store.atomic():
            if available:
                routing.clear_unavailable(store.reviewers, username)
            else:
                routing.mark_unavailable(store.reviewers, username, reason)
        return {"username": username, "available": available, "reason": reason}

    @server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, openWorldHint=True
        )
    )
    def track_merge_check(key: str) -> dict[str, Any]:
        """Fetches the MR now and checks GitLab's merge gate (title format,
        threads, approvals, pipeline, conflicts) before anyone calls it
        ready or done. It merges nothing."""
        done = sync.refresh(store, cfg(), key)
        reasons = nh.merge_check(store.item(done["item"]))
        return {"key": done["key"], "mergeable": not reasons, "reasons": reasons}
