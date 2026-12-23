"""The live view's state: tickets as the view sees them, and navigation."""

from __future__ import annotations

import dataclasses
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Identity
from ..decisions import Decision
from ..model import Plan
from ..state import State, resolve


@dataclass(frozen=True)
class Ticket:
    id: str
    parent: str
    depth: int
    state: str
    item: str
    size: str
    leaf: bool
    notes: bool
    done: float
    total: float
    status: str = ""  # where it stands, in the agent's words for the user
    decision: bool = False  # a decision about it waits on the user
    whose: State | None = None  # its state, resolved as NOW resolves it
    glyph: str = ""  # its dot, the same as in NOW
    # A row from beyond the tab's own project: a nested project's ticket
    # or a remote item, as its home project (or @connector) and key name it.
    home: str = ""
    key: str = ""
    buried: bool = False  # hidden by b unless buried items are shown
    kind: str = ""  # mr for a change request; a ticket otherwise
    # Not a leaf only for the change requests under it: drawn as a ticket,
    # not a group.
    only_mrs: bool = False
    verb: str = ""  # its first recommended action that can run here (a)

    @property
    def percent(self) -> str:
        return f"{100 * self.done / self.total:.0f}%" if self.total else "—"


@dataclass(frozen=True)
class Snapshot:
    project: str
    tickets: list[Ticket]
    done: float
    total: float
    error: str = ""
    decisions: tuple[Decision, ...] = ()  # every one asked, in order
    identity: str = ""

    @property
    def asking(self) -> int:
        """How many decisions wait on the user."""
        return sum(d.active for d in self.decisions)

    @property
    def percent(self) -> str:
        return f"{100 * self.done / self.total:.0f}%" if self.total else "—"


@dataclass(frozen=True)
class NowLine:
    """One line of NOW: whose move, where, why, and since when."""

    glyph: str
    who: str  # the identity's short name
    project: str
    ticket: str  # "" for the project itself
    text: str
    age: str
    counted: bool = False  # the user's own: in the count
    where: str = ""  # a remote item's name on the line: ENT-4391 repo!12
    url: str = ""  # a remote item's own
    buried: bool = False
    # Its row in the tree: the group's heading, its columns, how deep.
    group: str = ""
    overdue: bool = False  # the group's target date has passed
    label: str = ""
    title: str = ""
    state: str = ""
    approvals: str = ""
    depth: int = 0
    why: str = ""  # its state's line for people
    review: bool = False  # ready for the user's review (👁)
    replied: bool = False  # an agent's review reply to read (↩)
    merging: bool = False  # merging (🔀)
    own: bool = True  # False: a roll-up of what is under it, drawn dim
    finished: bool = False  # done or none: what B buries
    more: int = 0  # siblings folded into this line
    run: str = ""  # the folded run it belongs to, while unfolded
    settled: bool = False  # nothing live in its ticket: folds with its group's
    kind: str = ""  # mr for a change request; a ticket otherwise
    verb: str = ""  # its first recommended action that can run here (a)

    @property
    def remote(self) -> bool:
        return self.project.startswith("@")

    @property
    def place(self) -> str:
        if self.where:
            return self.where
        return f"{self.project}/{self.ticket}" if self.ticket else self.project


FOLD = 3  # alike siblings in a row that fold into one line


def repo(label: str) -> str:
    """repo of repo!12 or repo#3; the label itself otherwise."""
    for mark in "!#":
        if mark in label:
            return label.rsplit(mark, 1)[0]
    return label


def fold(lines: list[NowLine], unfolded: set[str]) -> list[NowLine]:
    """Folds FOLD or more change requests in a row under one ticket, with
    the same state, reason and repository, into their first; a run named in
    unfolded stays open, its lines marked with the run's name."""

    def alike(a: NowLine, b: NowLine) -> bool:
        return (
            a.depth > 0
            and b.depth == a.depth
            and not a.settled
            and not b.settled
            and (a.group, a.glyph, a.why, repo(a.label))
            == (b.group, b.glyph, b.why, repo(b.label))
        )

    out: list[NowLine] = []
    i = 0
    while i < len(lines):
        j = i + 1
        while j < len(lines) and alike(lines[i], lines[j]):
            j += 1
        if j - i < FOLD:
            out += lines[i:j]
        else:
            name = f"{lines[i].group}|{lines[i].label}"
            if name in unfolded:
                out += [dataclasses.replace(line, run=name) for line in lines[i:j]]
            else:
                out.append(dataclasses.replace(lines[i], more=j - i - 1))
        i = j
    return out


@dataclass
class Prefix:
    """Vim-style prefixes: a count, and the g and z that open two-key commands."""

    count: str = ""
    pending: str = ""

    @property
    def active(self) -> bool:
        return bool(self.count or self.pending)

    def feed(self, key: str) -> tuple[int | None, str] | None:
        """The count and command once a key completes one; None while pending."""
        if key == "escape" and self.active:
            self.count = self.pending = ""
            return None
        if not self.pending and key.isdigit() and (self.count or key != "0"):
            self.count += key
            return None
        if not self.pending and key in ("g", "z", "[", "]"):
            self.pending = key
            return None
        count = int(self.count) if self.count else None
        command = self.pending + key
        self.count = self.pending = ""
        return count, command


FINISHED = ("done", "none")


def hop(marked: list[int], at: int, forward: bool, count: int) -> int | None:
    """The count-th marked index after at (before it, going back), wrapping
    round the ends; None when nothing is marked."""
    if not marked:
        return None
    if forward:
        after = [i for i in marked if i > at] + [i for i in marked if i <= at]
    else:
        after = [i for i in reversed(marked) if i < at]
        after += [i for i in reversed(marked) if i >= at]
    return after[(count - 1) % len(after)]


def reviewable(ticket: Ticket) -> bool:
    """Ready for the user's review (👁) or with an agent's review reply
    to read (↩): where ]r goes."""
    found = ticket.whose
    return found is not None and (found.review or found.replied)


def step(visible: list[Ticket], index: int, by: int) -> str:
    return visible[max(0, min(index + by, len(visible) - 1))].id


def sibling(visible: list[Ticket], index: int, by: int) -> str:
    """by siblings on, past what they hold; past the last one, the parent's
    next sibling, and before the first, the parent."""
    depth, way = visible[index].depth, 1 if by > 0 else -1
    for _ in range(abs(by)):
        i = index + way
        while 0 <= i < len(visible) and visible[i].depth > depth:
            i += way
        if not 0 <= i < len(visible):
            break
        index = i
    return visible[index].id


@dataclass
class View:
    snapshot: Snapshot
    selected: str = ""
    collapsed: set[str] = field(default_factory=set)
    query: str = ""
    searching: bool = False
    top: int = 0
    height: int = 1  # the list's rows when last drawn, for zt zz zb
    note_offset: int = 0
    prefix: Prefix = field(default_factory=Prefix)

    def levels(self) -> int:
        """How many levels show: groups deeper than this many are folded."""
        depths = [t.depth for t in self.snapshot.tickets if t.id in self.collapsed]
        if depths:
            return min(depths) + 1
        return max((t.depth for t in self.snapshot.tickets), default=0) + 1

    def show_levels(self, levels: int) -> None:
        self.collapsed = {
            ticket.id
            for ticket in self.snapshot.tickets
            if not ticket.leaf and ticket.depth >= levels - 1
        }

    def visible(self) -> list[Ticket]:
        allowed: set[str] | None = None
        if self.query:
            lookup = {ticket.id: ticket for ticket in self.snapshot.tickets}
            allowed = set()
            for ticket in self.snapshot.tickets:
                if self.query.casefold() in f"{ticket.id} {ticket.item}".casefold():
                    current = ticket.id
                    while current and current not in allowed:
                        allowed.add(current)
                        current = lookup[current].parent
        result = []
        hidden_depth: int | None = None
        for ticket in self.snapshot.tickets:
            if allowed is not None:
                if ticket.id in allowed:
                    result.append(ticket)
                continue
            if hidden_depth is not None:
                if ticket.depth > hidden_depth:
                    continue
                hidden_depth = None
            result.append(ticket)
            if ticket.id in self.collapsed:
                hidden_depth = ticket.depth
        return result

    def reveal(self, ticket: str) -> None:
        """Selects a ticket, unfolding what hides it: its ancestors' folds,
        and the … N done that stands for it or for one of them."""
        lookup = {t.id: t for t in self.snapshot.tickets}
        self.selected = ticket
        if ticket not in lookup:
            return
        at = ticket
        for _ in range(len(lookup)):
            if at not in lookup:
                break
            found = lookup[at]
            if at != ticket:
                self.collapsed.discard(at)
            at = found.parent

    def reconcile(self, snapshot: Snapshot) -> None:
        old_visible = self.visible()
        old_index = next(
            (i for i, task in enumerate(old_visible) if task.id == self.selected), 0
        )
        lookup = {ticket.id: ticket for ticket in self.snapshot.tickets}
        ancestors = []
        current = self.selected
        while current in lookup and lookup[current].parent:
            current = lookup[current].parent
            ancestors.append(current)
        self.snapshot = snapshot
        self.collapsed.intersection_update(ticket.id for ticket in snapshot.tickets)
        visible = self.visible()
        ids = {ticket.id for ticket in visible}
        if self.selected not in ids:
            self.selected = next(
                (ancestor for ancestor in ancestors if ancestor in ids),
                visible[min(old_index, len(visible) - 1)].id if visible else "",
            )
            self.note_offset = 0

    def window(self, height: int) -> list[Ticket]:
        self.height = height
        visible = self.visible()
        index = next(
            (i for i, task in enumerate(visible) if task.id == self.selected), 0
        )
        self.top = max(0, min(self.top, max(0, len(visible) - height)))
        if index < self.top:
            self.top = index
        elif index >= self.top + height:
            self.top = index - height + 1
        return visible[self.top : self.top + height]

    def key(self, key: str) -> bool:
        """Handles view state; returns false only when the user quits."""
        if self.searching:
            if key in ("enter", "escape"):
                self.searching = False
                if key == "escape":
                    self.query = ""
            elif key == "backspace":
                self.query = self.query[:-1]
            elif len(key) == 1 and key.isprintable():
                self.query += key
            self.reconcile(self.snapshot)
            return True
        if key in ("q", "ctrl-c") and not self.prefix.active:
            return False
        parsed = self.prefix.feed(key)
        if parsed is None:
            return True
        count, key = parsed
        visible = self.visible()
        index = next(
            (i for i, task in enumerate(visible) if task.id == self.selected), 0
        )
        current = visible[index] if visible else None
        before = self.selected
        if key in ("j", "down", "+") and visible:
            self.selected = step(visible, index, count or 1)
        elif key in ("k", "up", "-") and visible:
            self.selected = step(visible, index, -(count or 1))
        elif key in ("J", "K") and visible:
            self.selected = sibling(
                visible, index, (count or 1) * (1 if key == "J" else -1)
            )
        elif key in ("gg", "home") and visible:
            self.selected = step(visible, 0, (count or 1) - 1)
        elif key in ("G", "end") and visible:
            self.selected = step(visible, 0, count - 1 if count else len(visible))
        elif key in ("]r", "[r"):
            tickets = self.snapshot.tickets
            at = next((i for i, t in enumerate(tickets) if t.id == self.selected), -1)
            marked = [i for i, t in enumerate(tickets) if reviewable(t)]
            found = hop(marked, at, key == "]r", count or 1)
            if found is not None:
                self.reveal(tickets[found].id)
        elif key in ("zt", "zz", "zb") and visible:
            above = {"zt": 0, "zz": (self.height - 1) // 2, "zb": self.height - 1}
            self.top = max(0, index - above[key])
        elif key == "zR":
            self.collapsed.clear()
        elif key == "zM":
            self.show_levels(1)
        elif key == "zr":
            self.show_levels(self.levels() + (count or 1))
        elif key == "zm":
            self.show_levels(max(1, self.levels() - (count or 1)))
        elif key in ("za", "zo", "zc") and current is not None:
            # On a leaf, the fold is its group's.
            group = current if not current.leaf else None
            if group is None and current.parent:
                group = next(t for t in visible if t.id == current.parent)
            if group is not None:
                folded = group.id in self.collapsed
                if key == "zo" or (key == "za" and folded):
                    self.collapsed.discard(group.id)
                else:
                    self.collapsed.add(group.id)
                    self.selected = group.id
        elif key in ("right", "l", "enter", " ") and visible:
            ticket = visible[index]
            if not ticket.leaf:
                if ticket.id in self.collapsed:
                    self.collapsed.remove(ticket.id)
                elif key in ("enter", " "):
                    self.collapsed.add(ticket.id)
                elif index + 1 < len(visible):
                    self.selected = visible[index + 1].id
        elif key in ("left", "h") and visible:
            ticket = visible[index]
            if not ticket.leaf and ticket.id not in self.collapsed:
                self.collapsed.add(ticket.id)
            elif ticket.parent:
                self.selected = ticket.parent
        elif key == "/":
            self.searching = True
            self.query = ""
        elif key == "escape":
            self.query = ""
        elif key == "page-down":
            self.note_offset += 10
        elif key == "page-up":
            self.note_offset = max(0, self.note_offset - 10)
        if self.selected != before:
            self.note_offset = 0
        self.reconcile(self.snapshot)
        return True


class Folds:
    """Each tab's folds, kept in the live view's state file across runs:
    the groups folded, the parents whose finished children show. A group
    the file never saw takes the fold defaults."""

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            self.data = json.loads(path.read_text())
        except (OSError, ValueError):
            self.data = {}
        if not isinstance(self.data.get("folds"), dict):
            self.data["folds"] = {}

    def restore(self, name: str, view: View) -> None:
        saved = self.data["folds"].get(name)
        if not isinstance(saved, dict):
            return
        from .render import dim

        groups = {t.id for t in view.snapshot.tickets if not t.leaf}
        known = set(saved.get("known", []))
        # A dim group starts folded whatever was saved: opening one lasts
        # until the view closes.
        faded = {t.id for t in view.snapshot.tickets if not t.leaf and dim(t)}
        view.collapsed = (
            {g for g in view.collapsed if g not in known}
            | (set(saved.get("closed", [])) & groups)
            | faded
        )

    def keep(self, name: str, view: View) -> None:
        self.data["folds"][name] = {
            "known": sorted(t.id for t in view.snapshot.tickets if not t.leaf),
            "closed": sorted(view.collapsed),
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            spare = self.path.with_suffix(".tmp")
            spare.write_text(json.dumps(self.data, indent=1))
            os.replace(spare, self.path)
        except OSError:
            pass  # folds are a convenience; the view goes on without them


def snapshot(
    plan: Plan,
    noted: set[str],
    statuses: dict[str, str] | None = None,
    decisions: list[Decision] | None = None,
    identity: str = "",
    resolved: dict[str, State] | None = None,
    who: Identity | None = None,
    buried: frozenset[str] = frozenset(),
) -> Snapshot:
    """What the view shows of a plan; noted are the tickets with notes,
    statuses their status lines, decisions the questions asked about it,
    resolved each ticket's state (state.project_states), who its identity,
    buried the tickets a bury hides, which progress leaves out."""
    statuses = statuses or {}
    decisions = decisions or []
    asked = {d.ticket for d in decisions if d.active}
    children, states = plan.children(), plan.states()
    measures = plan.measures(buried)
    tickets = []
    for row, depth in plan.tree():
        done, total = measures[row["id"]]
        whose = (resolved or {}).get(row["id"]) or resolve(
            row["status"], row.get("reason", ""), row.get("why", "")
        )
        if children[row["id"]] and resolved is None:
            whose = State(states[row["id"]], own=False)
        if not children[row["id"]] and whose.word == "done":
            done = total  # landed (its change merged) before it was marked done
        tickets.append(
            Ticket(
                id=row["id"],
                parent=row.get("parent", ""),
                depth=depth,
                state=states[row["id"]],
                item=row.get("item", ""),
                size=row.get("size", ""),
                leaf=not children[row["id"]],
                notes=row["id"] in noted,
                done=done,
                total=total,
                status=statuses.get(row["id"], ""),
                decision=row["id"] in asked,
                whose=whose,
                glyph=whose.glyph(who),
            )
        )
    done, total = measures[""]
    return Snapshot(
        plan.name,
        tickets,
        done,
        total,
        decisions=tuple(decisions),
        identity=identity,
    )
