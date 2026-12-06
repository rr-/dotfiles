"""Where a folder sits: cwd → identity → project (its repos) → item (branch)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import Config, Identity
from .store import Store


@dataclass(frozen=True)
class Here:
    identity: Identity | None
    project: str | None = None
    branch: str = ""
    ticket: str = ""  # the item the branch belongs to, if one does


def branch(path: str | Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "symbolic-ref", "--short", "-q", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip()


def ticket_for_branch(store: Store, project: str, name: str) -> str:
    """The project's ticket a branch is about: a branch link, its slug as
    the branch's last part (pr/scene-driver → scene-driver), or an item
    that opens with the branch name ("pr/stg-ecl: ...")."""
    if not name:
        return ""
    linked = store.db.execute(
        "SELECT i.slug FROM links l JOIN items i ON i.id = l.item WHERE"
        " l.via = 'branch' AND l.other = ? AND i.project = ? AND i.deleted IS NULL"
        " ORDER BY l.created DESC",
        (name, project),
    ).fetchone()
    if linked:
        return linked[0]
    rows = store.ticket_rows(project)
    tail = name.rsplit("/", 1)[-1]
    for wanted in (name, tail):
        for row in rows:
            if row["slug"] == wanted:
                return row["slug"]
    for row in rows:
        if row["title"].startswith((f"{name}:", f"{name} ")):
            return row["slug"]
    return ""


def resolve(store: Store, config: Config, path: str | Path) -> Here:
    identity = config.identity_for(path)
    if identity is None:
        return Here(None)
    project = store.project_here(str(path), identity.name)
    if project is None:
        return Here(identity)
    current = branch(path)
    return Here(identity, project, current, ticket_for_branch(store, project, current))
