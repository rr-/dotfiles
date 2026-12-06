"""The seam remote services plug into: one small interface per forge or tracker.

An adapter fetches what changed since a cursor and hands back remote items
in one normalised shape; sync (track.sync, a separate process) writes them
as cached items and observation events. Sync never writes outward:
comments, nudges and merges go through explicit agent tools, after the
user's OK, and only within the connector's access.

A change request (a GitLab MR, a GitHub PR) is normalised to RemoteItem.mr:

    state          open | draft | merged | closed
    pipeline       success | failed | running | pending | manual | canceled | ""
    approvals      [given, required]; approved says nothing more is required
    threads_open   unresolved threads; threads_on_me those waiting on the user
    mergeable, conflicts, merge_queued (a merge train, queue or auto-merge)
    head_sha, source_branch, target_branch, url, author, reviewers,
    approved_by, role (author | assignee | reviewer), me (the user's login)

and a ticket to RemoteItem.ticket: {status, status_type (backlog | unstarted
| started | completed | canceled | ...), assignee, mine, labels, project}.
"""

from __future__ import annotations

import importlib
import shlex
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from .config import Connector
from .model import TrackError


@dataclass(frozen=True)
class RemoteItem:
    kind: Literal["ticket", "mr"]
    ext_key: str  # ENT-4391, group/repo!19174, rr-/opentouhou#12
    title: str
    url: str
    state: str  # an MR's: open, draft, merged or closed; a ticket's own status
    updated: str
    ref: str = ""  # how a line shows it: provetcloud!19174; the key if empty
    parent_key: str = ""  # a Linear project or Jira epic
    links: tuple[str, ...] = ()  # URLs or keys the remote itself links
    body: str = ""  # searched for ticket keys, never stored
    mr: dict[str, Any] = field(default_factory=dict)
    ticket: dict[str, Any] = field(default_factory=dict)

    @property
    def remote(self) -> dict[str, Any]:
        """What the items table keeps of it, as JSON."""
        data = {"url": self.url, "updated": self.updated, "ref": self.ref}
        if self.parent_key:
            data["group"] = self.parent_key
        return {**data, **(self.mr if self.kind == "mr" else self.ticket)}


class Adapter(Protocol):
    def fetch(self, since: str | None) -> Iterable[RemoteItem]:
        """Items changed since the cursor (None: a first full fetch)."""
        ...

    def cursor(self) -> str:
        """Where the next fetch starts."""
        ...

    def refresh(self, key: str) -> RemoteItem | None:
        """One item fetched again, by its key or URL; None when not found."""
        ...

    def owns(self, key: str) -> bool:
        """Whether a key or URL names something on this connector's service."""
        ...


# kind → module under track.adapters with an Adapter class taking
# (Connector, token, request=None, deadline=None)
ADAPTERS = {
    "gitlab": "gitlab",
    "github": "github",
    "linear": "linear",
    "jira": "jira",
}


def token(connector: Connector) -> str:
    """Runs the connector's token_cmd; the token lives only in memory."""
    if not connector.token_cmd:
        raise TrackError(f"connector {connector.name}: no token_cmd")
    try:
        result = subprocess.run(
            shlex.split(connector.token_cmd),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise TrackError(
            f"connector {connector.name}: token_cmd failed ({type(error).__name__})"
        ) from None
    if result.returncode != 0 or not result.stdout.strip():
        raise TrackError(f"connector {connector.name}: token_cmd failed")
    return result.stdout.strip()


def adapter_class(kind: str) -> type:
    if kind not in ADAPTERS:
        raise TrackError(f"no {kind} adapter")
    module = importlib.import_module(f".adapters.{ADAPTERS[kind]}", __package__)
    return module.Adapter


def adapter(
    connector: Connector, deadline: float | None = None, request: Any = None
) -> Adapter:
    cls = adapter_class(connector.kind)
    return cls(connector, token(connector), request=request, deadline=deadline)
