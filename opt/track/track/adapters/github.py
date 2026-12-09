"""GitHub pull requests, through one GraphQL search per way of discovery.

Discovery is the user's PRs: authored (author:@me), assigned
(assignee:@me) and review_requested (review-requested:@me), within `org`
or `repos` when the connector names them. The first fetch takes open
ones; later ones take every state updated since the cursor. The same
adapter serves every account: only the token (token_cmd) differs.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Iterator
from typing import Any

from ..config import Connector
from ..connectors import RemoteItem
from ..model import TrackError
from .http import Client, Request

API = "https://api.github.com/graphql"
REST = "https://api.github.com"
PR_URL = re.compile(r"https?://github\.com/([^/]+/[^/]+)/pull/(\d+)")
WAYS = {
    "authored": "author:@me",
    "assigned": "assignee:@me",
    "review_requested": "review-requested:@me",
}
PR_FIELDS = """
  number title url state isDraft mergeable updatedAt createdAt body
  headRefName baseRefName headRefOid reviewDecision
  author { login }
  repository { nameWithOwner viewerPermission }
  assignees(first: 10) { nodes { login } }
  reviewRequests(first: 20) {
    nodes { requestedReviewer { ... on User { login } ... on Team { name } } }
  }
  latestReviews(first: 20) { nodes { author { login __typename } state } }
  mergeQueueEntry { state }
  autoMergeRequest { enabledAt }
  commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
  comments { totalCount }
  reviewThreads(first: 50) {
    nodes {
      isResolved path
      comments(first: 50) { totalCount nodes { author { login } body createdAt } }
    }
  }
"""
SEARCH = """
query($q: String!, $after: String) {
  viewer { login }
  search(query: $q, type: ISSUE, first: 25, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest { FIELDS } }
  }
}
""".replace("FIELDS", PR_FIELDS)
ONE = """
query($owner: String!, $name: String!, $number: Int!) {
  viewer { login }
  repository(owner: $owner, name: $name) { pullRequest(number: $number) { FIELDS } }
}
""".replace("FIELDS", PR_FIELDS)
CHECKS = {
    "SUCCESS": "success",
    "FAILURE": "failed",
    "ERROR": "failed",
    "PENDING": "running",
    "EXPECTED": "pending",
}


def normalise(
    pr: dict[str, Any], me: str, bots: frozenset[str] = frozenset()
) -> RemoteItem:
    repo = pr["repository"]["nameWithOwner"]
    author = (pr.get("author") or {}).get("login", "")
    assignees = [a["login"] for a in (pr.get("assignees") or {}).get("nodes") or []]
    requested = [
        (r.get("requestedReviewer") or {}).get("login")
        or (r.get("requestedReviewer") or {}).get("name", "")
        for r in (pr.get("reviewRequests") or {}).get("nodes") or []
    ]
    reviews = (pr.get("latestReviews") or {}).get("nodes") or []
    approved_by = [
        (r.get("author") or {}).get("login", "")
        for r in reviews
        if r.get("state") == "APPROVED"
    ]
    bots = bots | {
        (r.get("author") or {}).get("login", "")
        for r in reviews
        if (r.get("author") or {}).get("__typename") == "Bot"
    }
    reviewers = list(
        dict.fromkeys(
            [*requested, *((r.get("author") or {}).get("login", "") for r in reviews)]
        )
    )
    reviewers = [r for r in reviewers if r and r != author]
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
    found = []
    notes = (pr.get("comments") or {}).get("totalCount") or 0
    for t in (pr.get("reviewThreads") or {}).get("nodes") or []:
        comments = (t.get("comments") or {}).get("nodes") or []
        notes += (t.get("comments") or {}).get("totalCount") or len(comments)
        if not comments:
            continue
        found.append(
            {
                "resolved": bool(t.get("isResolved")),
                "last_author": (comments[-1].get("author") or {}).get("login", ""),
                "participants": sorted(
                    {(c.get("author") or {}).get("login", "") for c in comments}
                ),
                "snippet": " ".join((comments[-1].get("body") or "").split())[:200],
                "path": t.get("path"),
                "at": comments[-1].get("createdAt"),
            }
        )
    waiting = sum(
        1
        for t in found
        if not t["resolved"]
        and t["last_author"] != me
        and (mine or me in t["participants"])
    )
    state = {"OPEN": "open", "MERGED": "merged"}.get(pr.get("state", ""), "closed")
    if state == "open" and pr.get("isDraft"):
        state = "draft"
    decision = pr.get("reviewDecision")
    commits = (pr.get("commits") or {}).get("nodes") or [{}]
    rollup = ((commits[-1].get("commit") or {}).get("statusCheckRollup")) or {}
    required = 0 if decision is None else max(1, len(approved_by))
    # Only a maintainer merges; elsewhere an approved PR waits on them.
    can_merge = (pr["repository"].get("viewerPermission") or "WRITE") in (
        "ADMIN",
        "MAINTAIN",
        "WRITE",
    )
    data = {
        "state": state,
        "pipeline": CHECKS.get(rollup.get("state") or "", ""),
        "approvals": [len(approved_by), required],
        "approved": decision in ("APPROVED", None) and can_merge,
        "can_merge": can_merge,
        "approved_by": approved_by,
        "bots": sorted(bots & set(approved_by)),
        "changes_requested": decision == "CHANGES_REQUESTED" and mine,
        "threads_open": sum(not t["resolved"] for t in found),
        "threads_on_me": waiting,
        "threads": [t for t in found if not t["resolved"]],
        "notes": notes,
        "mergeable": pr.get("mergeable") == "MERGEABLE",
        "conflicts": pr.get("mergeable") == "CONFLICTING",
        "merge_queued": bool(pr.get("mergeQueueEntry") or pr.get("autoMergeRequest")),
        "head_sha": pr.get("headRefOid"),
        "source_branch": pr.get("headRefName", ""),
        "target_branch": pr.get("baseRefName", ""),
        "author": author,
        "assignees": assignees,
        "reviewers": reviewers,
        "requested": requested,  # after an approval, a re-request
        "role": roles,
        "me": me,
        "draft": bool(pr.get("isDraft")),
        "created": pr.get("createdAt"),
    }
    key = f"{repo}#{pr['number']}"
    return RemoteItem(
        "mr",
        key,
        pr.get("title", ""),
        pr.get("url", ""),
        state,
        pr.get("updatedAt", ""),
        ref=f"{repo.rsplit('/', 1)[-1]}#{pr['number']}",
        body=pr.get("body") or "",
        mr=data,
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
        self.http = Client({"Authorization": f"bearer {token}"}, request, deadline)
        self.discover = list(connector.options.get("discover") or WAYS)
        self.org = connector.options.get("org", "")
        self.repos = list(connector.options.get("repos") or [])
        self.bots = frozenset(connector.options.get("bots") or [])
        self.started = datetime.datetime.now(datetime.UTC)

    def query(self, text: str, variables: dict[str, Any]) -> dict[str, Any]:
        answer = self.http.post(API, {"query": text, "variables": variables}) or {}
        if answer.get("errors"):
            message = answer["errors"][0].get("message", "error")
            raise TrackError(f"github: {message}")
        return answer.get("data") or {}

    def cursor(self) -> str:
        then = self.started - datetime.timedelta(minutes=5)
        return then.strftime("%Y-%m-%dT%H:%M:%SZ")

    def owns(self, key: str) -> bool:
        """A pull request's URL or owner/repo#N, inside this connector's
        repos or org when it names them: two GitHub connectors never both
        claim one pull request."""
        match = PR_URL.match(key)
        if match:
            repo = match.group(1)
        elif "#" in key and "/" in key:
            repo = key.split("#", 1)[0]
        else:
            return False
        repo = repo.lower()
        if self.repos:
            return repo in {r.lower() for r in self.repos}
        if self.org:
            return repo.split("/", 1)[0] == self.org.lower()
        return True

    def scope(self) -> str:
        if self.repos:
            return " ".join(f"repo:{r}" for r in self.repos)
        return f"org:{self.org}" if self.org else ""

    def fetch(self, since: str | None) -> Iterator[RemoteItem]:
        when = f"updated:>={since}" if since else "is:open"
        seen: set[str] = set()
        for way in self.discover:
            if way not in WAYS:
                continue
            q = " ".join(filter(None, ["is:pr", WAYS[way], when, self.scope()]))
            after = None
            while True:
                data = self.query(SEARCH, {"q": q, "after": after})
                me = (data.get("viewer") or {}).get("login", "")
                search = data.get("search") or {}
                for pr in search.get("nodes") or []:
                    if not pr or "number" not in pr:
                        continue
                    item = normalise(pr, me, self.bots)
                    if item.ext_key not in seen:
                        seen.add(item.ext_key)
                        yield item
                page = search.get("pageInfo") or {}
                if not page.get("hasNextPage"):
                    break
                after = page.get("endCursor")

    def refresh(self, key: str) -> RemoteItem | None:
        if match := PR_URL.match(key):
            repo, number = match.group(1), match.group(2)
        elif "#" in key:
            repo, _, number = key.partition("#")
        else:
            return None
        owner, _, name = repo.partition("/")
        if not (owner and name and number.isdigit()):
            return None
        data = self.query(ONE, {"owner": owner, "name": name, "number": int(number)})
        pr = (data.get("repository") or {}).get("pullRequest")
        me = (data.get("viewer") or {}).get("login", "")
        return normalise(pr, me, self.bots) if pr else None

    # Writes: only the live view's run actions call these, after the
    # user's y, and only through a connector with access = "write".

    def pull(self, key: str) -> str:
        if match := PR_URL.match(key):
            repo, number = match.group(1), match.group(2)
        else:
            repo, _, number = key.partition("#")
        if "/" not in repo or not number.isdigit():
            raise TrackError(f"{key}: not a pull request")
        return f"{REST}/repos/{repo}/pulls/{number}"

    def merge(self, key: str, remote: dict[str, Any], arg: str = "") -> str:
        """Merges the PR at the head the user saw, never a newer one."""
        body = {"sha": remote["head_sha"]} if remote.get("head_sha") else {}
        found = self.http.call("PUT", f"{self.pull(key)}/merge", body=body)[1] or {}
        return "merged" if found.get("merged") else "merging"

    def add_reviewer(self, key: str, remote: dict[str, Any], arg: str = "") -> str:
        """Asks arg (a login) for a review."""
        self.http.post(f"{self.pull(key)}/requested_reviewers", {"reviewers": [arg]})
        return f"@{arg} asked to review"
