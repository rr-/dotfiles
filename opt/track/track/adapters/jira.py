"""Jira (wpp): deferred until the user settles how track may reach it
(DESIGN.md §16: an API token, or only the browser and Atlassian's MCP).

TODO: issues by `discover` JQL (assignee = currentUser() AND updated >=
cursor), normalised like Linear's, keys by the connector's `keys`.
Until then a jira connector syncs nothing and says so in its error.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from ..config import Connector
from ..connectors import RemoteItem
from ..model import TrackError


class Adapter:
    def __init__(
        self,
        connector: Connector,
        token: str,
        request: Any = None,
        deadline: float | None = None,
    ) -> None:
        self.connector = connector

    def fetch(self, since: str | None) -> Iterator[RemoteItem]:
        raise TrackError("jira: not implemented yet (deferred)")

    def cursor(self) -> str:
        return ""

    def refresh(self, key: str) -> RemoteItem | None:
        raise TrackError("jira: not implemented yet (deferred)")

    def owns(self, key: str) -> bool:
        return False
