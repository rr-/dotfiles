"""Identities and connectors, from ~/.config/track/config.toml.

An identity is who you are in a directory tree: it owns folders, the
states that apply, glyphs, and outward rules like weekend pings. A
connector is one account on one service, tied to an identity. Without a
config file, track knows the private identity only.
See config.example.toml for the documented shape.
"""

from __future__ import annotations

import fnmatch
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import paths
from .model import LEGACY, TrackError, Word

ACCESS = ("read", "comment", "write")
KINDS = ("gitlab", "github", "linear", "jira")
ALL_STATES = (*(w.value for w in Word), "qa")
DEFAULT_GLYPHS = {"review": "👁"}


@dataclass(frozen=True)
class Identity:
    name: str
    short: str
    dirs: tuple[str, ...] = ()
    states: tuple[str, ...] = tuple(w.value for w in Word)
    glyphs: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_GLYPHS))
    weekend_pings: bool = True
    rules: str = ""

    def glyph(self, mark: str) -> str:
        return self.glyphs.get(mark, DEFAULT_GLYPHS.get(mark, mark))

    def holds(self, path: str | Path) -> int:
        """How deep the deepest of its folders holding path is; 0 for none."""
        here = Path(path).expanduser().resolve()
        best = 0
        for folder in self.dirs:
            root = Path(os.path.expanduser(folder)).resolve()
            if here == root or root in here.parents:
                best = max(best, len(root.parts))
        return best


@dataclass(frozen=True)
class Connector:
    """One account on one service. The token is never stored: token_cmd
    prints it when a sync needs it."""

    name: str
    identity: str
    kind: str
    access: str = "read"
    host: str = ""
    token_cmd: str = ""
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Match:
    """Which loose remote items a project claims: a connector's, and of
    those, the ones whose repository fits a glob ('' or * for any)."""

    connector: str = ""
    repo: str = ""

    def fits(self, connector: str, repo: str) -> bool:
        if self.connector and self.connector != connector:
            return False
        return not self.repo or fnmatch.fnmatch(repo, self.repo)


@dataclass(frozen=True)
class ProjectRule:
    """[project.NAME]: a tab the config adds, or routing for a project the
    store has. under nests it in another project's tab."""

    name: str
    identity: str = ""
    match: tuple[Match, ...] = ()
    under: str = ""

    def claims(self, connector: str, repo: str) -> bool:
        return any(m.fits(connector, repo) for m in self.match)


@dataclass(frozen=True)
class Config:
    identities: dict[str, Identity]
    connectors: dict[str, Connector] = field(default_factory=dict)
    path: Path | None = None
    bell: bool = True  # ring once when a review is ready for the user
    # [reviews] adopt: the repositories whose review.store sync points at
    # track (true: every one a project lists); none by default.
    adopt: bool | tuple[str, ...] = ()

    def adopts(self, repo: str) -> bool:
        if isinstance(self.adopt, bool):
            return self.adopt
        here = Path(repo).expanduser().resolve()
        return any(Path(a).expanduser().resolve() == here for a in self.adopt)

    projects: dict[str, ProjectRule] = field(default_factory=dict)

    def identity_for(self, path: str | Path) -> Identity | None:
        """The identity whose folders hold path most closely."""
        found = [(i.holds(path), i) for i in self.identities.values()]
        depth, identity = max(found, key=lambda f: f[0], default=(0, None))
        return identity if depth else None

    def identity(self, name: str) -> Identity:
        if name in self.identities:
            return self.identities[name]
        return Identity(name, name[:4])

    def order(self) -> list[str]:
        return list(self.identities)


PRIVATE = Identity(
    "private",
    "priv",
    dirs=("~/work/priv", "~/work/ext", "~/dotfiles", "~/srv", "~/oc"),
    glyphs={"review": "💋"},
)
DEFAULT = Config({"private": PRIVATE})


def parse(data: dict[str, Any], path: Path | None = None) -> Config:
    identities: dict[str, Identity] = {}
    for name, raw in data.get("identity", {}).items():
        # Older configs list retired words (wip, review, ...): read as theirs.
        listed = raw.get("states", PRIVATE.states)
        states = tuple(
            dict.fromkeys(LEGACY[s][0].value if s in LEGACY else s for s in listed)
        )
        unknown = set(states) - set(ALL_STATES)
        if unknown:
            raise TrackError(f"identity {name}: unknown states {sorted(unknown)}")
        identities[name] = Identity(
            name=name,
            short=raw.get("short", name[:4]),
            dirs=tuple(raw.get("dirs", ())),
            states=states,
            glyphs={**DEFAULT_GLYPHS, **raw.get("glyphs", {})},
            weekend_pings=bool(raw.get("weekend_pings", True)),
            rules=raw.get("rules", ""),
        )
    if not identities:
        identities = dict(DEFAULT.identities)
    connectors: dict[str, Connector] = {}
    for name, raw in data.get("connector", {}).items():
        raw = dict(raw)
        identity, kind = raw.pop("identity", ""), raw.pop("kind", "")
        access = raw.pop("access", "read")
        if identity not in identities:
            raise TrackError(f"connector {name}: no identity {identity!r}")
        if kind not in KINDS:
            raise TrackError(f"connector {name}: kind is one of {', '.join(KINDS)}")
        if access not in ACCESS:
            raise TrackError(f"connector {name}: access is one of {', '.join(ACCESS)}")
        if "token" in raw:
            raise TrackError(f"connector {name}: no tokens here; use token_cmd")
        connectors[name] = Connector(
            name,
            identity,
            kind,
            access,
            raw.pop("host", ""),
            raw.pop("token_cmd", ""),
            raw,
        )
    adopt = data.get("reviews", {}).get("adopt", ())
    adopt = adopt if isinstance(adopt, bool) else tuple(str(a) for a in adopt)
    projects: dict[str, ProjectRule] = {}
    for name, raw in data.get("project", {}).items():
        identity = raw.get("identity", "")
        if identity and identity not in identities:
            raise TrackError(f"project {name}: no identity {identity!r}")
        listed = raw.get("match", [])
        listed = [listed] if isinstance(listed, dict) else listed
        matches = []
        for one in listed:
            if not isinstance(one, dict) or set(one) - {"connector", "repo"}:
                raise TrackError(f"project {name}: match is {{connector, repo}}")
            if one.get("connector") and one["connector"] not in connectors:
                raise TrackError(f"project {name}: no connector {one['connector']!r}")
            matches.append(Match(one.get("connector", ""), one.get("repo", "")))
        projects[name] = ProjectRule(
            name, identity, tuple(matches), str(raw.get("under", ""))
        )
    for rule in projects.values():
        seen, at = {rule.name}, rule.under
        while at in projects:
            if at in seen:
                raise TrackError(f"project {rule.name}: under makes a cycle")
            seen.add(at)
            at = projects[at].under
    return Config(
        identities,
        connectors,
        path,
        bool(data.get("bell", True)),
        adopt=adopt,
        projects=projects,
    )


def load(path: Path | None = None) -> Config:
    path = path or paths.config()
    if not path.exists():
        return DEFAULT
    try:
        return parse(tomllib.loads(path.read_text()), path)
    except tomllib.TOMLDecodeError as error:
        raise TrackError(f"{path}: {error}") from error
