"""Linear issues, from dashgpt's queries (ticket_status.py).

Discovery: assigned (the viewer's assigned issues), authored (created by
the viewer) and label:NAME (any issue with the label, whoever has it:
dashgpt's "DRI: Laura", a ticket handed to QA but still driven by the
user). The first fetch leaves done and canceled issues out; later ones
take every issue updated since the cursor. An issue with one of the
labels counts as the user's own, like one assigned to them.

Attachments that are MR or PR URLs come back as links, so a ticket finds
its MR even when someone else's GitLab scopes hold it. Pages are kept
small: Linear refuses queries over its complexity budget, which once
dropped tickets from dashgpt's discovery without a word.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterator
from typing import Any

from ..config import Connector
from ..connectors import RemoteItem
from ..model import TrackError
from .http import Client, Request

API = "https://api.linear.app/graphql"
FIELDS = """
  identifier title url createdAt updatedAt description
  state { name type }
  assignee { name isMe }
  creator { isMe }
  labels(first: 20) { nodes { name } }
  project { id name targetDate }
  parent { identifier }
  attachments(first: 20) { nodes { url } }
"""


def query_for(way: str) -> tuple[str, str] | None:
    """The connection a way of discovery reads, as (query, path)."""
    if way == "assigned":
        return (
            "query($after: String, $filter: IssueFilter) { viewer {"
            " assignedIssues(first: 50, after: $after, filter: $filter) {"
            f" pageInfo {{ hasNextPage endCursor }} nodes {{ {FIELDS} }} }} }} }}",
            "viewer.assignedIssues",
        )
    if way == "authored":
        return (
            "query($after: String, $filter: IssueFilter) { viewer {"
            " createdIssues(first: 50, after: $after, filter: $filter) {"
            f" pageInfo {{ hasNextPage endCursor }} nodes {{ {FIELDS} }} }} }} }}",
            "viewer.createdIssues",
        )
    if way.startswith("label:"):
        return (
            "query($after: String, $filter: IssueFilter) {"
            " issues(first: 50, after: $after, filter: $filter) {"
            f" pageInfo {{ hasNextPage endCursor }} nodes {{ {FIELDS} }} }} }}",
            "issues",
        )
    return None


def dig(data: dict[str, Any], path: str) -> dict[str, Any]:
    for part in path.split("."):
        data = data.get(part) or {}
    return data


def normalise(node: dict[str, Any], mine_labels: set[str]) -> RemoteItem:
    labels = [n["name"] for n in (node.get("labels") or {}).get("nodes") or []]
    assignee = node.get("assignee") or {}
    project = node.get("project") or {}
    data = {
        "status": node["state"]["name"],
        "status_type": node["state"]["type"],
        "assignee": assignee.get("name", ""),
        "mine": bool(assignee.get("isMe")) or bool(mine_labels & set(labels)),
        "authored": bool((node.get("creator") or {}).get("isMe")),
        "labels": labels,
        "project": project.get("name", ""),
        "target": project.get("targetDate"),
        "parent": (node.get("parent") or {}).get("identifier", ""),
        "created": node.get("createdAt"),
    }
    links = tuple(
        a["url"]
        for a in (node.get("attachments") or {}).get("nodes") or []
        if "/merge_requests/" in (a.get("url") or "")
        or "/pull/" in (a.get("url") or "")
    )
    return RemoteItem(
        "ticket",
        node["identifier"],
        node.get("title", ""),
        node.get("url", ""),
        data["status"],
        node.get("updatedAt", ""),
        parent_key=data["project"],
        links=links,
        ticket=data,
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
        self.http = Client({"Authorization": token}, request, deadline)
        self.discover = list(connector.options.get("discover") or ["assigned"])
        self.labels = {w[6:] for w in self.discover if w.startswith("label:")}
        self.started = datetime.datetime.now(datetime.UTC)

    def query(self, text: str, variables: dict[str, Any]) -> dict[str, Any]:
        answer = self.http.post(API, {"query": text, "variables": variables}) or {}
        if answer.get("errors"):
            message = answer["errors"][0].get("message", "error")
            raise TrackError(f"linear: {message}")
        return answer.get("data") or {}

    def cursor(self) -> str:
        then = self.started - datetime.timedelta(minutes=5)
        return then.isoformat().replace("+00:00", "Z")

    def owns(self, key: str) -> bool:
        return "linear.app/" in key or (
            "-" in key and key.split("-")[-1].isdigit() and "/" not in key
        )

    def fetch(self, since: str | None) -> Iterator[RemoteItem]:
        seen: set[str] = set()
        for way in self.discover:
            found = query_for(way)
            if found is None:
                continue
            text, path = found
            filter_: dict[str, Any] = (
                {"updatedAt": {"gt": since}}
                if since
                else {
                    "state": {"type": {"nin": ["completed", "canceled", "duplicate"]}}
                }
            )
            if way.startswith("label:"):
                filter_["labels"] = {"name": {"eq": way[6:]}}
            after = None
            while True:
                data = self.query(text, {"after": after, "filter": filter_})
                connection = dig(data, path)
                for node in connection.get("nodes") or []:
                    if node["identifier"] in seen:
                        continue
                    seen.add(node["identifier"])
                    yield normalise(node, self.labels)
                page = connection.get("pageInfo") or {}
                if not page.get("hasNextPage"):
                    break
                after = page.get("endCursor")

    def refresh(self, key: str) -> RemoteItem | None:
        key = key.rstrip("/").rsplit("/issue/", 1)[-1].split("/")[0]
        data = self.query(
            f"query($id: String!) {{ issue(id: $id) {{ {FIELDS} }} }}", {"id": key}
        )
        node = data.get("issue")
        return normalise(node, self.labels) if node else None
