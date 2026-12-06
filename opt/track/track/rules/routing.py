"""Nordhealth reviewer routing, from dashgpt's reviewer_routing.py.

Required code-owner approvals come first: a hard GitLab gate. Below that
the pick is the sprint buddy: one reviewer from the weekly Enterprise
rotation post, the same for every MR of the sprint, unless they are
marked unavailable (vacation, out sick) or the MR is backend-only and
they review frontend only. The rotation comes from Slack through the
agent (track_rotation, then track_rotation_cache) and expires after a
day; track never reads Slack itself.

The tables keep dashgpt's names and shapes, so import-dashgpt copies them
as they are.
"""

from __future__ import annotations

import json
import re
import sqlite3
import urllib.parse
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

CHANNEL_ID = "C03TN1TFFA7"
CHANNEL_URL = f"https://nordhealth.slack.com/archives/{CHANNEL_ID}"
CACHE_TTL = timedelta(days=1)
POLICY_VERSION = 2
REQUIRED_CODEOWNER_SOURCE = "required GitLab approval"
SEARCH = "in:vet-enterprise-development from:slackbot has:file"

# Reviewers who only cover frontend work, per team convention: not an
# availability fact, which would also take them off frontend MRs.
FRONTEND_ONLY_USERNAMES = frozenset({"chris.lawes"})
FRONTEND_MARKERS = (
    ".vue",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".scss",
    ".css",
    ".less",
    "/assets/",
    "/static/",
)

# Identity mappings from the team's rotation playbook, not a saved rotation.
IDENTITIES = {
    "U03AKGUUL": ("Heikki", "heikki.peltola"),
    "U03FBMRTPD1": ("Shukhrat", "shukhrat.mirrakhimov"),
    "U020Q09VA91": ("Ian", "ian.barker1"),
    "U08M32V8TEY": ("Laura", "laura.kurczewska"),
    "U08H2TH8U2G": ("Alekos", "alekos.sotiriou"),
    "U0246BEL37U": ("Nhat", "quang.nhat.tran"),
    "U0BGYD0KSSD": ("Pablo", "pablo.perez"),
    "U08QN34JX32": ("Chris", "chris.lawes"),
}


@dataclass(frozen=True)
class Rotation:
    usernames: tuple[str, ...]
    source_url: str
    fetched_at: datetime


@dataclass(frozen=True)
class Route:
    candidates: tuple[str, ...] = ()
    source: str = ""
    error: str = ""


def is_frontend_path(path: str) -> bool:
    lowered = path.lower()
    return any(marker in lowered for marker in FRONTEND_MARKERS)


def is_backend_only(paths: Iterable[str]) -> bool:
    """Only when every path is evidently not frontend; no paths never is."""
    paths = list(paths)
    return bool(paths) and not any(is_frontend_path(p) for p in paths)


def parse_rotation(text: str) -> tuple[str, ...]:
    aliases = {
        alias.casefold(): username
        for slack_id, (name, username) in IDENTITIES.items()
        for alias in (slack_id, name, username, f"@{username}")
    }
    text = re.sub(r"<@([A-Z0-9]+)(?:\|[^>]+)?>", r"\1", text)
    for line in text.splitlines():
        if not re.search(r"→|->|>|&gt;", line):
            continue
        line = re.sub(
            r"^.*?(?:rotation|codereviews|code reviews|queue)\s*:\s*",
            "",
            line,
            flags=re.I,
        )
        parts = [part.strip(" *`_\t.") for part in re.split(r"→|->|&gt;|>", line)]
        users = tuple(aliases.get(part.casefold(), "") for part in parts)
        if len(users) >= 3 and all(users):
            if users[-1] == users[0]:
                users = users[:-1]
            if len(set(users)) == len(users):
                return users
    raise ValueError(
        "Weekly reviewer post has no unambiguous rotation; inspect its source"
    )


def has_table(db: sqlite3.Connection, name: str) -> bool:
    return bool(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
    )


def cached_rotation(db: sqlite3.Connection) -> Rotation | None:
    if not has_table(db, "reviewer_rotation_cache"):
        return None
    row = db.execute(
        "SELECT data FROM reviewer_rotation_cache WHERE source = ?", (CHANNEL_ID,)
    ).fetchone()
    if not row:
        return None
    data = json.loads(row[0])
    return Rotation(
        tuple(data["usernames"]),
        data["source_url"],
        datetime.fromisoformat(data["fetched_at"]),
    )


def store_rotation(db: sqlite3.Connection, rotation: Rotation) -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS reviewer_rotation_cache"
        " (source TEXT PRIMARY KEY, data TEXT NOT NULL)"
    )
    data = {
        "usernames": rotation.usernames,
        "source_url": rotation.source_url,
        "fetched_at": rotation.fetched_at.isoformat(),
    }
    db.execute(
        "INSERT OR REPLACE INTO reviewer_rotation_cache (source, data) VALUES (?, ?)",
        (CHANNEL_ID, json.dumps(data)),
    )


def cache_slack_observation(
    db: sqlite3.Connection,
    message_text: str,
    source_url: str,
    observed_at: str,
    now: datetime | None = None,
) -> Rotation:
    """Keeps a rotation the agent read from Slack, after checking its source."""
    now = now or datetime.now(UTC)
    source = urllib.parse.urlsplit(source_url)
    if (
        source.scheme != "https"
        or source.netloc != "nordhealth.slack.com"
        or not re.fullmatch(rf"/archives/{CHANNEL_ID}/p\d{{16,}}", source.path)
    ):
        raise ValueError("Use the source post link from #vet-enterprise-development")
    fetched_at = datetime.fromisoformat(observed_at)
    if fetched_at.tzinfo is None:
        raise ValueError("observed_at must include a timezone")
    fetched_at = fetched_at.astimezone(UTC)
    if not timedelta(0) <= now - fetched_at < CACHE_TTL:
        raise ValueError(
            "The Slack read must be within the last 24 hours and not in the future"
        )
    rotation = Rotation(parse_rotation(message_text), source_url, fetched_at)
    existing = cached_rotation(db)
    if existing and existing.fetched_at > fetched_at:
        raise ValueError("A newer Slack observation is already cached")
    store_rotation(db, rotation)
    return rotation


def get_rotation(db: sqlite3.Connection, now: datetime | None = None) -> Rotation:
    now = now or datetime.now(UTC)
    rotation = cached_rotation(db)
    if rotation and timedelta(0) <= now - rotation.fetched_at < CACHE_TTL:
        return rotation
    raise ValueError(
        "Refresh the weekly Enterprise reviewer queue from connected Slack; "
        "use track_rotation then track_rotation_cache"
    )


def select_route(
    codeowners: list[str] | None,
    author: str,
    approved_by: list[str],
    assigned: list[str],
    rotation: Rotation | None = None,
    *,
    buddy: str | None = None,
    unavailable: frozenset[str] = frozenset(),
    backend_only: bool = False,
) -> Route:
    """Code owners first; else the sprint buddy, then the rotation after
    them; backend_only skips frontend-only reviewers for this MR alone."""
    if codeowners is None:
        return Route(
            error="Could not verify required GitLab approvals; refresh before chasing reviewers"
        )
    excluded = {*approved_by, author, *unavailable}
    owners = list(dict.fromkeys(u for u in codeowners if u not in excluded))
    if owners:
        owners.sort(key=lambda user: user not in assigned)
        return Route(tuple(owners), REQUIRED_CODEOWNER_SOURCE)
    if rotation is None:
        return Route(
            error="Refresh the weekly Enterprise reviewer queue before chasing reviewers"
        )
    route_excluded = excluded | (FRONTEND_ONLY_USERNAMES if backend_only else set())
    if buddy and buddy not in route_excluded:
        rest = tuple(
            u for u in rotation.usernames if u not in route_excluded and u != buddy
        )
        return Route((buddy, *rest), rotation.source_url)
    if buddy:
        position = (
            rotation.usernames.index(buddy) + 1 if buddy in rotation.usernames else 0
        )
    elif author in rotation.usernames:
        position = rotation.usernames.index(author) + 1
    else:
        return Route(
            error="MR author is absent from the current Enterprise reviewer queue"
        )
    ordered = rotation.usernames[position:] + rotation.usernames[:position]
    candidates = tuple(u for u in ordered if u not in route_excluded)
    if not candidates:
        return Route(
            error="No eligible reviewer remains in the Enterprise reviewer queue"
        )
    return Route(candidates, rotation.source_url)


def get_buddy(db: sqlite3.Connection, source_url: str) -> str | None:
    if not has_table(db, "reviewer_buddy"):
        return None
    row = db.execute(
        "SELECT username FROM reviewer_buddy WHERE source_url = ?", (source_url,)
    ).fetchone()
    return row[0] if row else None


def set_buddy(db: sqlite3.Connection, source_url: str, username: str) -> None:
    """A new weekly post (another source_url) starts a fresh pick."""
    db.execute(
        "CREATE TABLE IF NOT EXISTS reviewer_buddy"
        " (source_url TEXT PRIMARY KEY, username TEXT NOT NULL)"
    )
    db.execute(
        "INSERT OR REPLACE INTO reviewer_buddy (source_url, username) VALUES (?, ?)",
        (source_url, username),
    )


def get_unavailable(db: sqlite3.Connection) -> frozenset[str]:
    if not has_table(db, "reviewer_unavailable"):
        return frozenset()
    return frozenset(
        r[0] for r in db.execute("SELECT username FROM reviewer_unavailable")
    )


def mark_unavailable(db: sqlite3.Connection, username: str, reason: str = "") -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS reviewer_unavailable"
        " (username TEXT PRIMARY KEY, reason TEXT NOT NULL DEFAULT '')"
    )
    db.execute(
        "INSERT OR REPLACE INTO reviewer_unavailable (username, reason) VALUES (?, ?)",
        (username, reason),
    )


def clear_unavailable(db: sqlite3.Connection, username: str) -> None:
    if has_table(db, "reviewer_unavailable"):
        db.execute("DELETE FROM reviewer_unavailable WHERE username = ?", (username,))
