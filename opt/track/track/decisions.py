"""Decisions: questions an agent asks the user, each with an id like q12.

A decision belongs to a project and is about one of its tickets, or with
no ticket about the whole project. Ids count up across every project and
are never reused. Options number from 1, as the user answers them; pick is
the number of the option the agent recommends.

Under the question, the user and the agent talk in a flat list of messages,
oldest first. An open decision is active, waiting on the user, until the
user replies; then it waits on the agent, until the agent replies, which
makes it active again, or answers or withdraws it.
"""

from __future__ import annotations

import datetime
import json
import re
from dataclasses import asdict, dataclass
from typing import Literal

from .model import TrackError

QUESTION_MAX = 160
OPTION_MAX = 60
OPTIONS_MAX = 6
MARK = "❓"
ID = re.compile(r"q([1-9][0-9]*)")
DecisionStatus = Literal["open", "answered", "withdrawn"]
STATUSES = ("open", "answered", "withdrawn")
Author = Literal["user", "agent"]


def now() -> str:
    return datetime.datetime.now().isoformat(timespec="microseconds")


@dataclass(frozen=True)
class Message:
    author: Author
    text: str
    created: str


@dataclass(frozen=True)
class Decision:
    id: str
    question: str
    options: tuple[str, ...] = ()
    pick: int | None = None  # the recommended option's number, from 1
    ticket: str = ""  # empty: about the whole project
    context: str = ""
    status: DecisionStatus = "open"
    answer: str = ""  # the answer, or why it was withdrawn
    answered_by: str = ""  # tui or chat
    created: str = ""
    answered: str = ""
    project: str = ""
    thread: tuple[Message, ...] = ()  # the talk under the question, oldest first

    @property
    def last_author(self) -> str:
        """Who wrote the newest message, or empty with none."""
        return self.thread[-1].author if self.thread else ""

    @property
    def active(self) -> bool:
        """Open and waiting on the user: nothing said yet, or the agent spoke last."""
        return self.status == "open" and self.last_author != "user"

    @property
    def number(self) -> int:
        return number(self.id)

    @property
    def scope(self) -> str:
        return self.ticket or "project"

    def line(self) -> str:
        """q12 [scope] question (pick: option), or what it came to."""
        text = f"{self.id} [{self.scope}] {self.question}"
        if self.status == "open" and self.last_author == "user":
            text += " (user wrote last)"
        if self.status == "answered":
            return f"{text} -> {self.answer} ({self.answered_by})"
        if self.status == "withdrawn":
            return f"{text} (withdrawn: {self.answer})"
        if self.pick:
            text += f" (pick: {self.options[self.pick - 1]})"
        return text

    def to_json(self) -> str:
        """One line of the project's decisions.jsonl; the folder names the project."""
        data = asdict(self)
        del data["project"]
        data["options"] = list(self.options)
        data["thread"] = [asdict(m) for m in self.thread]
        return json.dumps(data, ensure_ascii=False)

    @classmethod
    def from_json(cls, line: str, project: str) -> Decision:
        data = json.loads(line)
        data["options"] = tuple(data.get("options", ()))
        data["thread"] = tuple(Message(**m) for m in data.get("thread") or ())
        data["project"] = project
        known = cls.__dataclass_fields__
        return cls(**{k: v for k, v in data.items() if k in known})


def number(id: str) -> int:
    match = ID.fullmatch(id.strip())
    if not match:
        raise TrackError(f"{id!r} is not a decision id like q12")
    return int(match.group(1))


def one_line(text: str, what: str, limit: int) -> str:
    text = " ".join(text.split())
    if not text:
        raise TrackError(f"empty {what}")
    if len(text) > limit:
        raise TrackError(f"a {what} is at most {limit} characters; it is {len(text)}")
    return text


def check(
    question: str, options: list[str], pick: int | None
) -> tuple[str, tuple[str, ...], int | None]:
    """The question and options cleaned up, or why they will not do."""
    question = one_line(question, "question", QUESTION_MAX)
    if len(options) > OPTIONS_MAX:
        raise TrackError(f"at most {OPTIONS_MAX} options")
    cleaned = tuple(one_line(o, "option", OPTION_MAX) for o in options)
    if pick is not None and not 1 <= pick <= len(cleaned):
        raise TrackError(f"pick is an option's number, 1 to {len(cleaned)}")
    return question, cleaned, pick


def resolve(decision: Decision, answer: str) -> str:
    """An option's number becomes the option; anything else is the answer."""
    answer = " ".join(answer.split())
    if not answer:
        raise TrackError("empty answer")
    if answer.isdigit() and decision.options:
        index = int(answer)
        if not 1 <= index <= len(decision.options):
            raise TrackError(f"{decision.id} has options 1 to {len(decision.options)}")
        return decision.options[index - 1]
    return answer


def ordered(decisions: list[Decision]) -> list[Decision]:
    """Open ones first, oldest first, those waiting on the user before those
    waiting on the agent; then the rest, latest settled first."""
    open_ = sorted(
        (d for d in decisions if d.status == "open"),
        key=lambda d: (not d.active, d.number),
    )
    rest = sorted(
        (d for d in decisions if d.status != "open"),
        key=lambda d: (d.answered, d.number),
        reverse=True,
    )
    return open_ + rest


def message_text(text: str) -> str:
    """A message as written, without blank lines around it; never empty."""
    text = text.strip()
    if not text:
        raise TrackError("empty message")
    return text
