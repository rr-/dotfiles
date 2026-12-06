"""The text forms plans take: a Markdown ticket table and a notes file.

The store keeps rows and note events; these turn them into the text people
edit and read, and back.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .model import Plan, Row, TrackError, Word, claim

STATUS_LINE = "**Status:** "
STATUS_LINES = 3
STAMPED = re.compile(r"## \d{4}-\d{2}-\d{2} \d{2}:\d{2}\b")
# Where the ticket table sits in a project's prose.
TABLE = "<!-- tickets -->"


@dataclass
class Notes:
    """A notes file: its title, a short status, free text, then dated entries.

    Entries are kept newest first; undated sections stay below them in
    their own order.
    """

    title: str
    status: str
    preamble: str
    entries: list[str]

    @classmethod
    def parse(cls, text: str) -> Notes:
        title, _, rest = text.partition("\n")
        status: list[str] = []
        head: list[str] = []
        entries: list[str] = []
        in_status = False
        for line in rest.splitlines():
            if line.startswith("## "):
                entries.append(line)
            elif entries:
                entries[-1] += "\n" + line
            elif line.startswith(STATUS_LINE) and not status:
                status, in_status = [line.removeprefix(STATUS_LINE).strip()], True
            elif in_status and line.strip():
                status.append(line.strip())
            else:
                in_status = False
                head.append(line)
        dated = [e.rstrip() for e in entries if STAMPED.match(e)]
        undated = [e.rstrip() for e in entries if not STAMPED.match(e)]
        # Older files run oldest first; a stable sort keeps same-minute order.
        dated.sort(key=lambda e: e[3:19], reverse=True)
        return cls(title, "\n".join(status), "\n".join(head).strip(), dated + undated)

    def render(self) -> str:
        parts = [self.title]
        if self.status:
            # Two trailing spaces keep the lines apart in Markdown.
            parts.append(STATUS_LINE + "  \n".join(self.status.splitlines()))
        if self.preamble:
            parts.append(self.preamble)
        parts.extend(self.entries)
        return "\n\n".join(parts) + "\n"


def split_entry(entry: str) -> tuple[str, str, str]:
    """A dated entry's stamp (YYYY-MM-DD HH:MM), heading and body."""
    first, _, body = entry.partition("\n")
    stamp, _, heading = first[3:].partition(" ")
    time, _, heading = heading.partition(" ")
    return f"{stamp} {time}", heading.strip(), body.strip("\n")


def entry(stamp: str, heading: str, body: str) -> str:
    return f"## {stamp} {heading}\n{body}".rstrip()


def bullets(text: str) -> str:
    return "\n".join(
        line if line.startswith(("-", " ")) else f"- {line}"
        for line in text.splitlines()
    )


def width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def pad(text: str, size: int) -> str:
    return text + " " * (size - width(text))


def cells(line: str) -> list[str]:
    line = line.strip()
    if not line.startswith("|"):
        return []
    return [c.strip() for c in line.strip("|").split("|")]


def parse_plan(text: str, name: str) -> tuple[Plan, str]:
    """A plan from plan.md text, and its prose with TABLE where the table was."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        header = cells(line)
        if header and all(c in header for c in ("id", "status")):
            rows: list[Row] = []
            j = i + 2
            while j < len(lines) and lines[j].strip().startswith("|"):
                rows.append(dict(zip(header, cells(lines[j]), strict=False)))  # type: ignore[arg-type]
                j += 1
            for row in rows:
                cell = str(row.get("status", "todo"))
                row["status"], reason = claim(cell)
                if reason and not row.get("reason"):
                    row["reason"] = reason
                # A ticket flagged for the user's attention is their task.
                flagged = str(row.pop("attention", "")).strip()  # type: ignore[misc]
                if flagged and row["status"] not in ("done", "none"):
                    if (row["status"], reason) != ("user", "review"):
                        row.update(status=Word.USER, reason="task", why=flagged)
            if "attention" in header:
                header.remove("attention")
            plan = Plan(name, header, rows)
            plan.migrate()
            prose = "\n".join([*lines[:i], TABLE, *lines[j:]])
            return plan, prose
    raise TrackError(f"{name}: no table with id and status columns")


def render_table(plan: Plan) -> str:
    sizes = [
        max([width(h), *(width(r.get(h, "")) for r in plan.rows)])  # type: ignore[misc]
        for h in plan.header
    ]
    table = [
        "| "
        + " | ".join(pad(h, s) for h, s in zip(plan.header, sizes, strict=True))
        + " |",
        "|" + "|".join("-" * (s + 2) for s in sizes) + "|",
    ]
    for row in plan.rows:
        table.append(
            "| "
            + " | ".join(
                pad(str(row.get(h, "")), s)  # type: ignore[misc]
                for h, s in zip(plan.header, sizes, strict=True)
            )
            + " |"
        )
    return "\n".join(table)


def render_plan(plan: Plan, prose: str) -> str:
    """plan.md text: the prose with the table where TABLE marks it."""
    table = render_table(plan)
    if TABLE in prose:
        return prose.replace(TABLE, table, 1).rstrip("\n") + "\n"
    return f"{prose.rstrip()}\n\n{table}\n".lstrip("\n")


def strip_table(prose: str) -> str:
    """The prose without the table, which the ticket list shows."""
    lines = prose.splitlines()
    if TABLE in lines:
        i = lines.index(TABLE)
        j = i + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        lines[i:j] = []
    return "\n".join(lines).strip()
