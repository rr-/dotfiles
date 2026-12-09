"""GitLab merge requests, from dashgpt's fetch code (ticket_status.py).

Discovery is the user's MRs: authored (scope=created_by_me), assigned
(assigned_to_me) and, when asked, review_requested (reviewer_id = the
user). The first fetch takes open ones; later ones take every state
updated since the cursor, so a merge or a close is seen too. MRs of
archived projects are left out: GitLab still calls them opened, but
nobody can act on them.

Each MR costs a few calls (pipelines, approvals, discussions; manual jobs
when its pipeline waits on one; with `routing = true`, the code-owner
approval rules and the changed paths the nordhealth rules route by).
"""

from __future__ import annotations

import datetime
import re
import urllib.parse
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from ..config import Connector
from ..connectors import RemoteItem
from ..model import TrackError
from .http import Client, Request

MR_URL = re.compile(r"https?://([^/]+)/(.+?)/-/merge_requests/(\d+)")
MENTION = re.compile(r"@([\w.\-]+)")
SCOPES = {
    "authored": {"scope": "created_by_me"},
    "assigned": {"scope": "assigned_to_me"},
}


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def manual_jobs(jobs: list[dict[str, Any]]) -> list[str]:
    """Blocking gates and review-app launches still waiting on a click
    (ticket_status.fetch_manual_job_names): optional jobs never block, but
    a review app is what QA verifies on."""
    standard = any(job.get("name") == "start-review-app" for job in jobs)
    return [
        job["name"]
        for job in jobs
        if job.get("status") == "manual"
        and (
            not job.get("allow_failure", False)
            or job["name"].startswith("start-review-app")
        )
        and not (standard and job["name"].startswith("start-review-app-"))
    ]


def codeowners(state: Any) -> list[str] | None:
    """Owners an unsatisfied code-owner approval rule still needs; None
    when the rules can't tell (ticket_status.fetch_codeowner_approvers)."""
    if not isinstance(state, dict) or not isinstance(state.get("rules"), list):
        return None
    names: list[str] = []
    for rule in state["rules"]:
        if (
            rule.get("rule_type") != "code_owner"
            or (rule.get("approvals_required") or 0) <= 0
        ):
            continue
        if rule.get("approved") is True:
            continue
        if rule.get("approved") is not False:
            return None
        eligible = [
            u["username"]
            for u in rule.get("eligible_approvers") or []
            if u.get("username")
        ]
        if not eligible:
            return None
        names.extend(eligible)
    return sorted(set(names))


def threads(discussions: list[dict[str, Any]], me: str) -> dict[str, Any]:
    """Resolvable threads, whom the user mentioned, who spoke, how much."""
    found = []
    mentioned: set[str] = set()
    speakers: set[str] = set()
    notes = 0
    for d in discussions:
        comments = [n for n in d.get("notes") or [] if not n.get("system")]
        notes += len(comments)
        for note in comments:
            author = (note.get("author") or {}).get("username", "")
            speakers.add(author)
            if author == me:
                mentioned |= set(MENTION.findall(note.get("body") or ""))
        if not d.get("resolvable") or not comments:
            continue
        last = comments[-1]
        found.append(
            {
                "id": d.get("id"),
                "resolved": bool(d.get("resolved")),
                "note_count": len(comments),
                "last_author": (last.get("author") or {}).get("username", ""),
                "first_author": (comments[0].get("author") or {}).get("username", ""),
                "participants": sorted(
                    {(n.get("author") or {}).get("username", "") for n in comments}
                ),
                "snippet": " ".join((last.get("body") or "").split())[:200],
                "at": last.get("created_at"),
                "path": ((d.get("notes") or [{}])[0].get("position") or {}).get(
                    "new_path"
                ),
            }
        )
    return {
        "threads": found,
        "mentioned": sorted(mentioned),
        "speakers": sorted(speakers - {""}),
        "notes": notes,
    }


def on_me(found: list[dict[str, Any]], me: str, mine: bool) -> int:
    """Open threads waiting on the user: on their own MR, any whose last
    word is someone else's; on another's, those they took part in."""
    return sum(
        1
        for t in found
        if not t["resolved"]
        and t["last_author"] != me
        and (mine or me in t["participants"])
    )


class Adapter:
    def __init__(
        self,
        connector: Connector,
        token: str,
        request: Request | None = None,
        deadline: float | None = None,
    ) -> None:
        self.connector = connector
        self.host = connector.host or "gitlab.com"
        self.api = f"https://{self.host}/api/v4"
        self.http = Client({"PRIVATE-TOKEN": token}, request, deadline)
        self.discover = list(connector.options.get("discover") or SCOPES)
        self.routing = bool(connector.options.get("routing"))
        self.bots = set(connector.options.get("bots") or [])
        self.workers = int(connector.options.get("workers", 4))
        self.started = utc_now()
        self.user: dict[str, Any] | None = None
        self.archived: dict[int, bool] = {}

    def me(self) -> dict[str, Any]:
        if self.user is None:
            self.user = self.http.get(f"{self.api}/user") or {}
        return self.user

    def pages(self, path: str, params: dict[str, Any] | None = None) -> list[Any]:
        out: list[Any] = []
        page = 1
        while True:
            headers, items = self.http.call(
                "GET",
                f"{self.api}{path}",
                {**(params or {}), "per_page": 100, "page": page},
                missing_ok=True,
            )
            if not items:
                break
            out.extend(items)
            following = headers.get("x-next-page", "")
            if following:
                page = int(following)
            elif len(items) < 100:
                break
            else:
                page += 1
        return out

    def cursor(self) -> str:
        return (self.started - datetime.timedelta(minutes=5)).isoformat()

    def owns(self, key: str) -> bool:
        if key.startswith("mr:"):
            return True
        match = MR_URL.match(key)
        if match:
            return match.group(1) == self.host
        return "!" in key and "#" not in key

    def fetch(self, since: str | None) -> Iterator[RemoteItem]:
        me = self.me()
        base: dict[str, Any] = (
            {"state": "opened"} if since is None else {"updated_after": since}
        )
        found: dict[tuple[int, int], dict[str, Any]] = {}
        for way in self.discover:
            if way == "review_requested":
                params = {"scope": "all", "reviewer_id": me.get("id")}
            elif way in SCOPES:
                params = SCOPES[way]
            else:
                continue
            for mr in self.pages("/merge_requests", {**base, **params}):
                found[(mr["project_id"], mr["iid"])] = mr
        wanted = [
            mr
            for mr in found.values()
            if mr.get("state") != "opened" or not self.is_archived(mr["project_id"])
        ]
        with ThreadPoolExecutor(max_workers=max(1, self.workers)) as pool:
            yield from pool.map(self.detail, wanted)

    def is_archived(self, project: int) -> bool:
        if project not in self.archived:
            data = self.http.get(f"{self.api}/projects/{project}", missing_ok=True)
            self.archived[project] = bool(data and data.get("archived"))
        return self.archived[project]

    def refresh(self, key: str) -> RemoteItem | None:
        project: str | int
        if key.startswith("mr:"):
            _, project, iid = key.split(":")
        elif match := MR_URL.match(key):
            project, iid = match.group(2), match.group(3)
        elif "!" in key:
            project, _, iid = key.partition("!")
        else:
            return None
        if not project or not str(iid).isdigit():
            return None
        encoded = urllib.parse.quote(str(project), safe="")
        mr = self.http.get(
            f"{self.api}/projects/{encoded}/merge_requests/{iid}", missing_ok=True
        )
        return self.detail(mr) if mr else None

    def detail(self, mr: dict[str, Any]) -> RemoteItem:
        me = self.me().get("username", "")
        pid, iid = mr["project_id"], mr["iid"]
        path = f"/projects/{pid}/merge_requests/{iid}"
        pipelines = self.http.get(f"{self.api}{path}/pipelines", missing_ok=True)
        pipeline = pipelines[0] if pipelines else {}
        approvals = self.http.get(f"{self.api}{path}/approvals", missing_ok=True) or {}
        talk = threads(self.pages(f"{path}/discussions"), me)
        approved_by = [
            a["user"]["username"] for a in approvals.get("approved_by") or []
        ]
        reviewers = [r["username"] for r in mr.get("reviewers") or []]
        assignees = [a["username"] for a in mr.get("assignees") or []]
        author = (mr.get("author") or {}).get("username", "")
        roles = [
            role
            for role, yes in (
                ("author", author == me),
                ("assignee", me in assignees),
                ("reviewer", me in reviewers),
            )
            if yes
        ]
        mine = bool({"author", "assignee"} & set(roles))
        state = {"opened": "open", "merged": "merged"}.get(mr["state"], "closed")
        if state == "open" and mr.get("draft"):
            state = "draft"
        required = approvals.get("approvals_required") or 0
        left = approvals.get("approvals_left")
        full = (mr.get("references") or {}).get("full") or f"{pid}!{iid}"
        data: dict[str, Any] = {
            "state": state,
            "pipeline": pipeline.get("status") or "",
            "pipeline_id": pipeline.get("id"),
            "approvals": [len(approved_by), required],
            "approved": left == 0,
            "approvals_left": left,
            "approved_by": approved_by,
            "bots": sorted(self.bots & set(approved_by)),
            "threads_open": sum(not t["resolved"] for t in talk["threads"]),
            "threads_on_me": on_me(talk["threads"], me, mine),
            "threads": [t for t in talk["threads"] if not t["resolved"]],
            "notes": talk["notes"],
            "mentioned": talk["mentioned"],
            "speakers": talk["speakers"],
            "mergeable": mr.get("detailed_merge_status") == "mergeable",
            "conflicts": bool(mr.get("has_conflicts")),
            "merge_queued": bool(mr.get("merge_when_pipeline_succeeds")),
            "head_sha": mr.get("sha"),
            "source_branch": mr.get("source_branch", ""),
            "target_branch": mr.get("target_branch", ""),
            "author": author,
            "assignees": assignees,
            "reviewers": reviewers,
            "role": roles,
            "me": me,
            "draft": bool(mr.get("draft")),
            "created": mr.get("created_at"),
            "project_id": pid,
            "iid": iid,
            "legacy": f"mr:{pid}:{iid}",
        }
        if data["pipeline"] == "manual" and pipeline.get("id"):
            jobs = self.pages(f"/projects/{pid}/pipelines/{pipeline['id']}/jobs")
            data["manual_jobs"] = manual_jobs(jobs)
        if self.routing and state in ("open", "draft"):
            data["codeowners"] = codeowners(
                self.http.get(f"{self.api}{path}/approval_state", missing_ok=True)
            )
            diffs = self.http.get(
                f"{self.api}{path}/diffs", {"per_page": 100}, missing_ok=True
            )
            data["paths"] = sorted(
                {
                    p
                    for d in diffs or []
                    if isinstance(d, dict)
                    for p in (d.get("new_path"), d.get("old_path"))
                    if p
                }
            )
        return RemoteItem(
            "mr",
            full,
            mr.get("title", ""),
            mr.get("web_url", ""),
            state,
            mr.get("updated_at", ""),
            ref=f"{full.rsplit('/', 1)[-1]}",
            body=mr.get("description") or "",
            mr=data,
        )

    # Writes: only the live view's run actions call these, after the
    # user's y, and only through a connector with access = "write".

    def mr_path(self, key: str, remote: dict[str, Any]) -> str:
        project, iid = remote.get("project_id"), remote.get("iid")
        if not (project and iid) and "!" in key:
            project, _, iid = key.partition("!")
        if not (project and str(iid).isdigit()):
            raise TrackError(f"{key}: not a merge request")
        encoded = urllib.parse.quote(str(project), safe="")
        return f"{self.api}/projects/{encoded}/merge_requests/{iid}"

    def merge(self, key: str, remote: dict[str, Any], arg: str = "") -> str:
        """Merges the MR at the head the user saw, never a newer one."""
        body = {"sha": remote["head_sha"]} if remote.get("head_sha") else {}
        found = self.http.call("PUT", f"{self.mr_path(key, remote)}/merge", body=body)
        return "merged" if (found[1] or {}).get("state") == "merged" else "merging"

    def retry(self, key: str, remote: dict[str, Any], arg: str = "") -> str:
        """Retries the failed jobs of the MR's newest pipeline."""
        pipeline = remote.get("pipeline_id")
        if not pipeline or not remote.get("project_id"):
            raise TrackError(f"{key}: no pipeline to retry")
        self.http.post(
            f"{self.api}/projects/{remote['project_id']}/pipelines/{pipeline}/retry",
            None,
        )
        return f"pipeline {pipeline} retried"

    def add_reviewer(self, key: str, remote: dict[str, Any], arg: str = "") -> str:
        """Adds arg (a username) to the MR's reviewers."""
        users = self.http.get(f"{self.api}/users", {"username": arg}) or []
        if not users:
            raise TrackError(f"no GitLab user {arg}")
        path = self.mr_path(key, remote)
        mr = self.http.get(path) or {}
        ids = [r["id"] for r in mr.get("reviewers") or []]
        if users[0]["id"] not in ids:
            self.http.call("PUT", path, body={"reviewer_ids": [*ids, users[0]["id"]]})
        return f"@{arg} asked to review"

    def play(self, key: str, remote: dict[str, Any], arg: str = "") -> str:
        """Starts the manual job named arg in the MR's newest pipeline."""
        pipeline, project = remote.get("pipeline_id"), remote.get("project_id")
        if not pipeline or not project:
            raise TrackError(f"{key}: no pipeline")
        jobs = self.pages(f"/projects/{project}/pipelines/{pipeline}/jobs")
        found = [
            j for j in jobs if j.get("name") == arg and j.get("status") == "manual"
        ]
        if not found:
            raise TrackError(f"{key}: no manual job {arg}")
        self.http.post(
            f"{self.api}/projects/{project}/jobs/{found[0]['id']}/play", None
        )
        return f"{arg} started"
