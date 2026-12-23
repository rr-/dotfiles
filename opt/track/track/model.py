"""Plans as data: tickets in a tree of any depth, their statuses and progress.

A plan's tickets form groups holding leaves, nothing deeper. Work happens on
leaves; a group's status comes from its leaves. Progress counts the weight
of finished leaves: held leaves stay unfinished, none ones and buried ones
do not count.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, TypedDict


class Word(StrEnum):
    """Whose move an item is, in one of seven words; plans store the value."""

    TODO = "todo"  # nobody's yet
    HOLD = "hold"  # nobody's, parked with a reason
    AGENT = "agent"  # an agent's or a machine's
    USER = "user"  # the user's
    OTHER = "other"  # someone else's
    DONE = "done"  # nobody's, finished
    NONE = "none"  # not the user's business: does not count

    @classmethod
    def parse(cls, cell: str) -> Word:
        """A word from a stored cell; older plans hold retired words or emoji."""
        return claim(cell)[0]


WORDS = tuple(Word)
# Why an item is in its state, a closed list per word: the mark, the sort
# order and the action follow from it. hold takes free words, kept in why.
REASONS: dict[str, tuple[str, ...]] = {
    Word.USER: (
        "ask",
        "review",
        "reply",
        "ci",
        "merge",
        "conflict",
        "draft",
        "manual",
        "reviewer",
        "task",
        "work",
    ),
    Word.AGENT: ("work", "reply", "land", "merging", "ci"),
    Word.OTHER: (
        "review",
        "author",
        "reviewed",
        "draft",
        "maintainers",
        "nudge",
        "qa",
        "work",
    ),
    Word.DONE: ("merged", "closed"),
    Word.NONE: ("scope", "linked", "retired"),
}
# The reason a word takes when none of the list is given.
DEFAULT_REASON = {
    Word.USER: "task",
    Word.AGENT: "work",
    Word.OTHER: "work",
    Word.NONE: "scope",
}
# The retired words and emoji older plans and callers use, as (word, reason).
LEGACY: dict[str, tuple[Word, str]] = {
    "wip": (Word.AGENT, "work"),
    "review": (Word.USER, "review"),
    "landing": (Word.AGENT, "land"),
    "proposed": (Word.TODO, ""),
    "attention": (Word.USER, "task"),
    "🟡": (Word.AGENT, "work"),
    "💋": (Word.USER, "review"),
    "🔵": (Word.AGENT, "land"),
    "🟢": (Word.DONE, ""),
    "⚪": (Word.TODO, ""),
    "⏸": (Word.HOLD, ""),
    "❌": (Word.NONE, ""),
    "🔴": (Word.TODO, ""),
    "➖": (Word.NONE, ""),
    "💡": (Word.TODO, ""),
}


def claim(cell: str) -> tuple[Word, str]:
    """The word and reason a stored or given cell means, retired words mapped."""
    cell = cell.strip()
    if cell in LEGACY:
        return LEGACY[cell]
    for word in Word:
        if cell == word.value:
            return word, ""
    raise TrackError(f"state is one of {', '.join(Word)}, not {cell!r}")


WEIGHT = {"S": 1, "S–M": 1.5, "M": 2, "M–L": 2.5, "L": 3, "L–XL": 4, "XL": 5}
# Which words a group takes from its leaves, most pressing first.
PRESSING = (Word.USER, Word.AGENT, Word.OTHER, Word.TODO, Word.HOLD)
COLUMNS = ("id", "parent", "item", "size", "status")
SLUG = r"[a-z0-9][a-z0-9-]*"
ITEM_MAX = 100


class TrackError(ValueError):
    """A change the plan refuses; the message says why, for people and agents."""


class Row(TypedDict, total=False):
    id: str
    parent: str
    item: str
    size: str
    status: Word
    origin: str
    reason: str
    why: str


@dataclass
class Plan:
    """One project's tickets, in table order. source is the store's own."""

    name: str
    header: list[str]
    rows: list[Row]
    source: Any = None

    def row(self, ticket: str) -> Row:
        for row in self.rows:
            if row["id"] == ticket:
                return row
        raise TrackError(f"{self.name}: no ticket {ticket}")

    def validate(self) -> None:
        ids = {row["id"] for row in self.rows}
        if len(ids) != len(self.rows):
            raise TrackError(f"{self.name}: duplicate ticket IDs")
        parents = {row["id"]: row.get("parent", "") for row in self.rows}
        for ticket, parent in parents.items():
            if parent and parent not in ids:
                raise TrackError(f"{self.name}: {ticket} has missing parent {parent}")
        visited: set[str] = set()
        for ticket in ids:
            path: set[str] = set()
            current = ticket
            while current and current not in visited:
                if current in path:
                    raise TrackError(f"{self.name}: parent cycle involving {current}")
                path.add(current)
                current = parents[current]
            visited.update(path)

    def children(self) -> dict[str, list[Row]]:
        children: dict[str, list[Row]] = {"": []}
        for row in self.rows:
            children.setdefault(row["id"], [])
            children.setdefault(row.get("parent", ""), []).append(row)
        return children

    def tree(
        self, ticket: str | None = None, key: Callable[[Row], float] | None = None
    ) -> list[tuple[Row, int]]:
        """Rows depth first; siblings in table order, or sorted by key."""
        children = self.children()

        def ordered(rows: list[Row]) -> list[Row]:
            return sorted(rows, key=key) if key else rows

        roots = [self.row(ticket)] if ticket is not None else children[""]
        stack = [(row, 0) for row in reversed(ordered(roots))]
        result: list[tuple[Row, int]] = []
        while stack:
            row, depth = stack.pop()
            result.append((row, depth))
            stack.extend(
                (child, depth + 1) for child in reversed(ordered(children[row["id"]]))
            )
        return result

    def leaves(self) -> list[tuple[Row, str]]:
        """Leaves in tree order, each with its path from the root."""
        children = self.children()
        path: list[str] = []
        result = []
        for row, depth in self.tree():
            path[depth:] = [row["id"]]
            if not children[row["id"]]:
                result.append((row, "/".join(path)))
        return result

    def states(self) -> dict[str, str]:
        """Each ticket's word: a leaf's own, a group's from its leaves."""
        children = self.children()
        states: dict[str, str] = {}
        for row, _ in reversed(self.tree()):
            child_states = [states[child["id"]] for child in children[row["id"]]]
            required = [s for s in child_states if s != Word.NONE]
            if not child_states:
                state = row.get("status", Word.TODO)
            elif not required:
                state = Word.NONE
            elif all(state == Word.DONE for state in required):
                state = Word.DONE
            else:
                state = next(w for w in PRESSING if w in required)
            states[row["id"]] = state
        return states

    def measures(
        self, buried: frozenset[str] = frozenset()
    ) -> dict[str, tuple[float, float]]:
        """Done and total weight per ticket, and for the whole plan under "";
        a buried ticket, with what is under it, counts for nothing."""
        children = self.children()
        measures: dict[str, tuple[float, float]] = {}
        for row, _ in reversed(self.tree()):
            ticket = row["id"]
            if ticket in buried:
                measures[ticket] = 0.0, 0.0
            elif children[ticket]:
                measures[ticket] = (
                    sum(measures[child["id"]][0] for child in children[ticket]),
                    sum(measures[child["id"]][1] for child in children[ticket]),
                )
            elif row.get("status") != Word.NONE:
                weight = WEIGHT.get(row.get("size", ""), 1)
                measures[ticket] = weight * (row.get("status") == Word.DONE), weight
            else:
                measures[ticket] = 0.0, 0.0
        measures[""] = (
            sum(measures[row["id"]][0] for row in children[""]),
            sum(measures[row["id"]][1] for row in children[""]),
        )
        return measures

    def points(
        self, ticket: str | None = None, buried: frozenset[str] = frozenset()
    ) -> tuple[float, float]:
        return self.measures(buried)[ticket or ""]

    def sort(self) -> None:
        """Keeps each group together, siblings in table order."""
        self.validate()
        self.rows = [row for row, _ in self.tree()]

    def ensure_parent_column(self) -> None:
        if "parent" not in self.header:
            self.header.insert(self.header.index("id") + 1, "parent")

    def migrate(self) -> None:
        """Brings an older plan up to date: no order column."""
        self.validate()
        if "order" in self.header:
            # Siblings keep their place in the table; an old order column
            # sorts them once and is dropped at the next save.
            self.rows = [row for row, _ in self.tree(key=legacy_rank)]
            self.header.remove("order")


def legacy_rank(row: Row) -> float:
    number = re.match(r"\d+(\.\d+)?", row.get("order", ""))  # type: ignore[call-overload]
    return float(number.group()) if number else math.inf


def check_item(item: str) -> None:
    if not item:
        raise TrackError("an item cannot be empty")
    if len(item) > ITEM_MAX:
        raise TrackError(
            f"an item is at most {ITEM_MAX} characters, this one is {len(item)}: "
            "split it into smaller tickets, or keep the item short and put the "
            "details in a note"
        )


def check_new(plan: Plan, ticket: str, size: str, item: str) -> None:
    if any(r["id"] == ticket for r in plan.rows):
        raise TrackError(f"{plan.name}: ticket {ticket} exists")
    if not re.fullmatch(SLUG, ticket):
        raise TrackError("an id is lowercase letters, digits and dashes")
    check_item(item.strip())
    if size not in WEIGHT:
        raise TrackError(f"size is one of {' '.join(WEIGHT)}")
