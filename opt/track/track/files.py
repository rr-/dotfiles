"""The old track's plans repository, read only: what the importer brings over.

<project>/plan.md holds one ticket table and the prose around it;
notes.md the project's notes, notes/<id>.md each ticket's; repos the
repository paths, one per line; decisions.jsonl the questions asked;
review.md what changed unattended. .decision-seq in the root holds the
last decision id taken.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .decisions import Decision
from .markdown import Notes, parse_plan
from .model import Plan

DEFAULT = Path.home() / "work/priv/plans"


@dataclass
class PlansRepo:
    home: Path = DEFAULT

    def projects(self) -> list[str]:
        """Every project folder, empty ones too."""
        return [
            folder.name
            for folder in sorted(self.home.iterdir())
            if folder.is_dir() and not folder.name.startswith(".")
        ]

    def plan(self, name: str) -> tuple[Plan, str] | None:
        path = self.home / name / "plan.md"
        if not path.exists():
            return None
        return parse_plan(path.read_text(), name)

    def note_files(self, name: str) -> dict[str, Path]:
        """Notes files by ticket; "" is the project's own."""
        folder = self.home / name
        files = {p.stem: p for p in sorted((folder / "notes").glob("*.md"))}
        if (folder / "notes.md").exists():
            files[""] = folder / "notes.md"
        return files

    def notes(self, name: str, ticket: str) -> Notes | None:
        path = self.note_files(name).get(ticket)
        return Notes.parse(path.read_text()) if path else None

    def repos(self, name: str) -> list[str]:
        path = self.home / name / "repos"
        if not path.exists():
            return []
        return [
            line.strip()
            for line in path.read_text().splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]

    def decisions(self, name: str) -> list[Decision]:
        path = self.home / name / "decisions.jsonl"
        if not path.exists():
            return []
        return [
            Decision.from_json(line, name)
            for line in path.read_text().splitlines()
            if line.strip()
        ]

    def review(self, name: str) -> str:
        path = self.home / name / "review.md"
        return path.read_text() if path.exists() else ""

    def decision_seq(self) -> int:
        try:
            return int((self.home / ".decision-seq").read_text().strip() or 0)
        except (OSError, ValueError):
            return 0
