"""The nordhealth rules: dashgpt's action engine and reviewer routing.

Selected by `rules = "nordhealth"` on an identity. It only proposes:
actions are worked out from the cache on every read (work_actions, after
dashgpt's work_queue and classify_mr_actions), and the agent's own tasks
are task_flagged and task_resolved events. Nothing here sends, merges or
comments; outward steps stay with the agent, after the user's OK, and
may_nudge refuses on weekends for an identity with weekend_pings off.
"""

from __future__ import annotations

import datetime
import re
import sqlite3
from dataclasses import asdict, dataclass, replace
from typing import Any

from .. import remote as rem
from .. import state as states
from ..config import Config
from ..store import Store
from . import routing

CHASE_AFTER_DAYS = 1
NUDGE_FRESHNESS = datetime.timedelta(minutes=15)
GATE_KINDS = ("run_gate", "start_review_app")
NOT_GREEN = {
    "failed",
    "running",
    "pending",
    "canceled",
    "cancelled",
    "manual",
    "created",
    "waiting_for_resource",
    "preparing",
}
KIND_RANK = {
    "check_pipeline": 0,
    "run_gate": 1,
    "start_review_app": 1,
    "address_review": 2,
    "verify_review": 2,
    "reply": 2,
    "merge_mr": 2,
    "review_mr": 2,
}
CONVENTIONAL = re.compile(
    r"^(feat|fix|docs|style|refactor|test|chore|perf|ci|build|revert)"
    r"(\([\w./-]+\))?: [a-z].{0,69}$"
)


# The state


def adjust(
    row: sqlite3.Row, remote: dict[str, Any], state: states.State
) -> states.State:
    """A ticket QA holds is QA's move, as dashgpt had it (QA-* keys, or a
    status naming QA), unless something specific is the user's."""
    if row["kind"] != "ticket" or state.word != "user" or state.reason != "work":
        return state
    status = str(remote.get("status") or "")
    if row["ext_key"].startswith("QA-") or re.search(r"\bQA\b", status):
        return states.State("other", "qa", f"{status}: QA's move", state.since)
    return state


# Reviewer routing


def route(store: Store, row: sqlite3.Row) -> routing.Route:
    """Whom to ask to review an MR (resolve_reviewer_route): code owners
    a GitLab rule still needs, else the sprint buddy, kept for the sprint."""
    remote = rem.remote_of(row)
    owners = remote.get("codeowners")
    me = remote.get("me") or ""
    author = remote.get("author") or me
    approved = list(remote.get("approved_by") or [])
    assigned = list(remote.get("reviewers") or [])
    found = routing.select_route(owners, author, approved, assigned)
    if owners is None or found.candidates:
        return found
    try:
        rotation = routing.get_rotation(store.db)
    except ValueError as error:
        return routing.Route(error=str(error))
    buddy = routing.get_buddy(store.db, rotation.source_url)
    found = routing.select_route(
        owners,
        author,
        approved,
        assigned,
        rotation,
        buddy=buddy,
        unavailable=routing.get_unavailable(store.db),
        backend_only=routing.is_backend_only(remote.get("paths") or []),
    )
    if not buddy and found.candidates:
        with store.atomic():
            routing.set_buddy(store.db, rotation.source_url, found.candidates[0])
    return found


def suggest_reviewers(store: Store, row: sqlite3.Row) -> list[str]:
    return list(route(store, row).candidates)


# Actions


def review_app(remote: dict[str, Any]) -> str:
    """The manual job that starts the MR's review app, "" when none waits."""
    jobs = remote.get("manual_jobs") or []
    if "start-review-app" in jobs:
        return "start-review-app"
    return next((j for j in jobs if j.startswith("start-review-app")), "")


def actions(row: sqlite3.Row, state: states.State) -> list[states.Action]:
    """Beyond the core table: start the review app QA verifies on, when
    the user's own MR waits on its manual job."""
    if row["kind"] != "mr" or not rem.is_remote(row):
        return []
    remote = rem.remote_of(row)
    job = review_app(remote)
    if not job or not mine(remote) or row["state"] not in ("open", "draft"):
        return []
    return [states.Action("review app", "run", "start the review app", f"play:{job}")]


@dataclass(frozen=True)
class WorkAction:
    id: str
    key: str
    kind: str
    summary: str
    last_seen: str
    state: str = ""  # its item's word
    source: str = "observation"

    @property
    def ready(self) -> bool:
        return True

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "ready": self.ready}


def mine(remote: dict[str, Any]) -> bool:
    roles = remote.get("role") or []
    return bool({"author", "assignee"} & set(roles))


def pinged(remote: dict[str, Any], reviewer: str) -> bool:
    """The user @-mentioned them on the MR, or they spoke on it."""
    return reviewer in (remote.get("mentioned") or []) or reviewer in (
        remote.get("speakers") or []
    )


def created_days(remote: dict[str, Any]) -> int | None:
    then = rem.local_time(str(remote.get("created") or ""))
    return states.age_days(then) if then else None


def mr_actions(store: Store, row: sqlite3.Row) -> list[WorkAction]:
    key, remote = row["ext_key"], rem.remote_of(row)
    seen = row["synced_at"] or ""
    out: list[WorkAction] = []

    def add(suffix: str, kind: str, summary: str) -> None:
        out.append(WorkAction(f"{key}:{suffix}", key, kind, summary, seen))

    if not mine(remote):
        if remote.get("threads_on_me"):
            add("reply", "address_review", "Answer the author on your review")
        elif (remote.get("me") or "") not in (remote.get("approved_by") or []):
            add("review", "review_mr", f"Review @{remote.get('author', '?')}'s MR")
        return out
    pipeline = remote.get("pipeline") or ""
    run = remote.get("pipeline_id") or "current"
    if pipeline == "failed":
        add(f"pipeline:{run}", "check_pipeline", "Check failed pipeline")
    jobs = remote.get("manual_jobs")
    if jobs is not None:
        app = review_app(remote)
        for name in jobs:
            if name.startswith("stop-") or (
                name.startswith("start-review-app") and name != app
            ):
                continue
            kind = "start_review_app" if name == app else "run_gate"
            add(f"job:{run}:{name}", kind, f"Run {name}")
    elif pipeline == "manual":
        add(f"pipeline:{run}", "run_gate", "Run gated pipeline / review app")
    if remote.get("conflicts"):
        add("conflicts", "resolve_conflicts", "Resolve merge conflicts")
    me = remote.get("me") or ""
    threads = remote.get("threads") or []
    for index, t in enumerate(threads):
        state = t.get("status")
        if t.get("resolved") or state in ("waiting_on_other", "resolved"):
            continue
        if state != "addressed_in_code" and t.get("last_author") == me:
            continue
        kind = "verify_review" if state == "addressed_in_code" else "address_review"
        path = f" ({t['path']})" if t.get("path") else ""
        words = kind.replace("_", " ").capitalize()
        add(
            f"thread:{t.get('id') or index}",
            kind,
            f"{words}{path}: {t.get('snippet') or ''}",
        )
    if not threads and remote.get("threads_on_me"):
        add("review", "address_review", "Inspect unresolved review threads")
    left = remote.get("approvals_left")
    if left is None:
        given, required = [*(remote.get("approvals") or []), 0, 0][:2]
        left = max(0, required - given)
    draft = remote.get("draft") or row["state"] == "draft"
    humans = states.human_approvals(remote)
    if not draft and pipeline == "success" and (left > 0 or not humans):
        found = route(store, row)
        reviewers = remote.get("reviewers") or []
        if found.error:
            add("reviewer", "assign_reviewer", found.error)
        elif found.candidates[0] not in reviewers:
            first = found.candidates[0]
            add(
                "reviewer",
                "assign_reviewer",
                f"Request review from @{first} ({found.source})",
            )
        else:
            first = found.candidates[0]
            days = created_days(remote)
            if (
                days is not None
                and days >= CHASE_AFTER_DAYS
                and not pinged(remote, first)
            ):
                add(
                    f"chase:{first}",
                    "chase_reviewer",
                    f"Chase @{first}, never pinged, {days}d",
                )
    if (
        not out
        and row["state"] == "open"
        and left == 0
        and humans
        and pipeline == "success"
    ):
        add("merge", "merge_mr", "Ready to merge")
    return out


def work_actions(
    store: Store, cfg: Config, identity: str = "nordhealth", ready_only: bool = False
) -> list[WorkAction]:
    """Every action, in dashgpt's n order: pipelines, gates, replies and
    merges first. ready_only keeps those that are the user's now: on the user's
    items, and gates on others' too (actionable_by_us)."""
    links = rem.graph(store)
    found = states.remote_states(store, cfg, identity, links)
    words = {row["id"]: s.word for row, s, _, _ in found}
    events = rem.history(store, [row["id"] for row, _, _, _ in found])
    actions: list[WorkAction] = []
    for row, b, _, _ in found:
        if row["kind"] == "mr" and (not b.live or b.reviewed):
            continue
        own: list[WorkAction] = []
        if row["kind"] == "mr":
            own = mr_actions(store, row)
        elif b.word != "done":
            open_mrs = [
                o
                for o in links.of(row["id"])
                if (other := store.item(o))["kind"] == "mr"
                and other["state"] in ("open", "draft")
            ]
            remote = rem.remote_of(row)
            if (
                not open_mrs
                and remote.get("mine", True)
                and remote.get("status_type") not in states.UNSTARTED
            ):
                own = [
                    WorkAction(
                        f"{row['ext_key']}:work",
                        row["ext_key"],
                        "work_ticket",
                        "Address ticket",
                        row["synced_at"] or "",
                    )
                ]
        for task_id, flagged in rem.open_tasks(events.get(row["id"], [])).items():
            own.append(
                WorkAction(
                    f"task:{row['ext_key']}:{task_id}",
                    row["ext_key"],
                    "task_flagged",
                    flagged.get("summary") or "Flagged task",
                    row["synced_at"] or "",
                    source="history",
                )
            )
        if len(own) > 1:
            own = [a for a in own if a.kind != "work_ticket"]
        actions += [replace(a, state=words[row["id"]]) for a in own]
    if ready_only:
        actions = [
            a
            for a in actions
            if a.state == "user" or (a.kind in GATE_KINDS and a.state == "other")
        ]
    actions.sort(key=lambda a: (KIND_RANK.get(a.kind, 3), a.key, a.id))
    return actions


# The task ledger (dashgpt's propose_action and set_action_status)


def task_ledger(store: Store, identity: str | None = "nordhealth") -> dict[str, dict]:
    """id → {kind, detail (with keys and summary), status, created_at,
    updated_at}, rebuilt from task events; resolved stays resolved."""
    query = (
        "SELECT e.at, e.kind, e.payload, i.ext_key FROM events e JOIN items i ON"
        " i.id = e.item WHERE e.kind IN ('task_flagged', 'task_resolved')"
    )
    args: tuple[str, ...] = ()
    if identity:
        query += " AND i.identity = ?"
        args = (identity,)
    flagged: dict[str, list[dict]] = {}
    resolved: dict[str, dict] = {}
    keys: dict[str, set[str]] = {}
    import json

    for e in store.db.execute(query + " ORDER BY e.at, e.id", args):
        payload = {**json.loads(e["payload"]), "at": e["at"], "key": e["ext_key"]}
        task = payload.get("task_id")
        if not task:
            continue
        keys.setdefault(task, set()).add(e["ext_key"])
        if e["kind"] == "task_flagged":
            flagged.setdefault(task, []).append(payload)
        else:
            resolved[task] = payload
    out = {}
    for task, rows in flagged.items():
        latest, done = rows[-1], resolved.get(task)
        out[task] = {
            "kind": latest.get("task_kind", "task"),
            "detail": {
                **(latest.get("criteria") or {}),
                "keys": sorted(keys[task]),
                "summary": latest.get("summary"),
            },
            "status": done["status"] if done else latest.get("status", "proposed"),
            "created_at": rows[0]["at"],
            "updated_at": (done or latest)["at"],
        }
    return out


def not_green(remote: dict[str, Any]) -> list[str]:
    """Why an item is not ready for a reviewer nudge (_not_green_reasons)."""
    reasons = []
    if remote.get("pipeline") in NOT_GREEN:
        reasons.append(f"pipeline is {remote['pipeline']!r}")
    if remote.get("threads_open"):
        reasons.append(f"{remote['threads_open']} unresolved review thread(s)")
    if remote.get("conflicts"):
        reasons.append("has unresolved merge conflicts")
    return reasons


def weekend(at: datetime.datetime | None = None) -> bool:
    return (at or datetime.datetime.now()).weekday() >= 5


def may_nudge(
    store: Store, cfg: Config, keys: list[str], at: datetime.datetime | None = None
) -> dict[str, Any]:
    """The pre-send gate: green, fresh (synced within 15 minutes) and not a
    weekend for an identity without weekend pings."""
    at = at or datetime.datetime.now()
    problems: dict[str, list[str]] = {}
    for key in keys:
        row = rem.need(store, key)
        reasons = not_green(rem.remote_of(row)) if row["kind"] == "mr" else []
        try:
            stale = (
                at - datetime.datetime.fromisoformat(row["synced_at"] or "")
                > NUDGE_FRESHNESS
            )
        except ValueError:
            stale = True
        if stale:
            reasons.append(
                f"cache is stale (synced {row['synced_at']}); track_refresh({key!r}) and recheck"
            )
        if weekend(at) and not cfg.identity(row["identity"]).weekend_pings:
            reasons.append("it is the weekend, and this identity has no weekend pings")
        if reasons:
            problems[key] = reasons
    return {"ok": False, "problems": problems} if problems else {"ok": True}


def merge_check(row: sqlite3.Row) -> list[str]:
    """GitLab's merge gate from a fresh fetch (check_mergeable): empty
    when nothing stands in the way."""
    remote = rem.remote_of(row)
    if row["state"] not in ("open", "draft"):
        return [f"state is {row['state']}"]
    reasons = []
    if row["state"] == "draft":
        reasons.append("still a draft")
    if not CONVENTIONAL.match(row["title"]):
        reasons.append(f"title {row['title']!r} isn't Conventional Commits format")
    if remote.get("threads_open"):
        reasons.append("unresolved discussion(s)")
    if not remote.get("approved"):
        reasons.append("approval(s) still required")
    elif not states.human_approvals(remote):
        reasons.append("no approval from a human reviewer yet")
    if remote.get("pipeline") != "success":
        reasons.append(
            f"pipeline is {remote.get('pipeline') or 'missing'}, not success"
        )
    if remote.get("conflicts"):
        reasons.append("has conflicts with the target branch")
    return reasons
