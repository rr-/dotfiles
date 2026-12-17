"""Every change to a plan.

Agents shape the plan freely: they add, split, reorder and finish work in
any order. Only deleting asks for the user's approval, in the MCP layer.

Each change saves and records a change event (where track committed), and
returns what it did in one line. Callers wrap a change in store.atomic(),
so it lands whole or not at all.
"""

from __future__ import annotations

import dataclasses
import os
import re
import sqlite3
import subprocess
import tempfile
from pathlib import Path

from . import decisions
from .decisions import Decision
from .markdown import STATUS_LINES, Notes, parse_plan
from .model import (
    DEFAULT_REASON,
    REASONS,
    SLUG,
    WEIGHT,
    Plan,
    Row,
    TrackError,
    Word,
    check_item,
    check_new,
    claim,
)
from .store import Store

CLEAR = "-"  # under="-": back where the item's own rules put it


def done(store: Store, plan: Plan, message: str) -> None:
    store.save(plan)
    store.commit(message)


# The words that need a reason: a call the user should see, or a move that
# says what to do.
NEEDS_REASON = (Word.HOLD, Word.NONE, Word.USER, Word.OTHER)


def set_status(
    store: Store,
    plan: Plan,
    ticket: str,
    name: str,
    reason: str = "",
    why: str = "",
) -> str:
    """Claims a leaf for one of the seven words, with a reason.

    reason is one of the word's closed list (model.REASONS), or a line for
    people, which then goes to why under the word's usual reason; why
    gives that line beside a listed reason. The retired words (wip,
    review, landing, attention) still map, and say so.
    """
    given = " ".join(why.split())
    word, mapped = claim(name)
    row = plan.row(ticket)
    if plan.children()[ticket]:
        raise TrackError(f"{ticket}: a group's state comes from its leaves")
    said = " ".join(reason.split())
    if said in REASONS.get(word, ()):
        why = given
    else:
        why, said = said, mapped or DEFAULT_REASON.get(word, "")
    if word in NEEDS_REASON and not (reason.strip() or mapped):
        raise TrackError(f"{ticket}: say why it is {word} (reason)")
    if why:
        check_item(why)
    before = row["status"]
    old = row.get("reason", "")
    if (before, old, row.get("why", "")) == (word, said, why):
        return f"{ticket}: already {label(word, said)}"
    row["status"] = word
    row["reason"] = said
    row["why"] = why
    store.save(plan)
    # Holding or setting work out of scope is a call the user should see.
    heading = {Word.HOLD: "open", Word.NONE: "decision"}.get(word)
    if heading:
        store.append_note(plan.name, ticket, heading, f"{before}→{word}: {why or said}")
    elif word == Word.USER and why:
        store.append_note(plan.name, ticket, "open", f"needs the user: {why}")
    store.commit(f"{plan.name}: {ticket} {before}→{label(word, said)}")
    note = f" ({name.strip()} is now {label(word, mapped)})" if mapped else ""
    return f"{ticket}: {label(before, old)} → {label(word, said)}{note}"


def label(word: str, reason: str) -> str:
    return f"{word}·{reason}" if reason else word


def add(
    store: Store,
    plan: Plan,
    ticket: str,
    size: str,
    item: str,
    parent: str | None = None,
) -> str:
    """Adds a todo ticket after its last sibling."""
    check_new(plan, ticket, size, item)
    if parent:
        plan.row(parent)
        plan.ensure_parent_column()
    row: Row = {h: "" for h in plan.header}  # type: ignore[misc]
    row.update(
        id=ticket,
        parent=parent or "",
        size=size,
        item=item.strip(),
        status=Word.TODO,
    )
    plan.rows.append(row)
    try:
        plan.sort()
    except TrackError:
        plan.rows.remove(row)  # a refused add leaves the plan as it was
        raise
    done(store, plan, f"{plan.name}: add {ticket}")
    return f"{ticket}: added, todo"


def split(store: Store, plan: Plan, ticket: str, pieces: list[dict[str, str]]) -> str:
    """Breaks a leaf into pieces.

    Under a group they take the leaf's place, its notes going to the first;
    a top-level leaf becomes their group.
    """
    row = plan.row(ticket)
    if plan.children()[ticket]:
        raise TrackError(f"{ticket}: only a leaf splits")
    if len(pieces) < 2:
        raise TrackError("a split makes at least two pieces")
    ids = [piece.get("id", "") for piece in pieces]
    if len(set(ids)) != len(ids):
        raise TrackError("the pieces need distinct ids")
    for piece in pieces:
        check_new(
            plan, piece.get("id", ""), piece.get("size", ""), piece.get("item", "")
        )
    grouped = not row.get("parent")
    plan.ensure_parent_column()
    new: list[Row] = []
    for index, piece in enumerate(pieces):
        made: Row = {h: "" for h in plan.header}  # type: ignore[misc]
        made.update(
            id=piece["id"],
            parent=ticket if grouped else row.get("parent", ""),
            size=piece["size"],
            item=piece["item"].strip(),
            status=row["status"] if index == 0 else Word.TODO,
            reason=row.get("reason", "") if index == 0 else "",
            why=row.get("why", "") if index == 0 else "",
        )
        new.append(made)
    at = plan.rows.index(row)
    if grouped:
        plan.rows[at + 1 : at + 1] = new
    else:
        plan.rows[at : at + 1] = new
        store.rename_notes(plan.name, ticket, ids[0])
    plan.sort()
    done(store, plan, f"{plan.name}: split {ticket} into {', '.join(ids)}")
    return f"{ticket}: split into {', '.join(ids)}"


def update(store: Store, plan: Plan, ticket: str, values: dict[str, str]) -> str:
    """Changes cells of a ticket's row; status changes through set_status."""
    row = plan.row(ticket)
    for column, value in list(values.items()):
        if column not in (*plan.header, "parent"):
            raise TrackError(f"{plan.name}: columns are {' '.join(plan.header)}")
        value = value.strip()
        if "|" in value:
            raise TrackError("a cell cannot hold |")
        if column == "parent" and value == "-":
            value = ""
        if column == "status":
            raise TrackError("status changes through set, not update")
        if column == "origin":
            raise TrackError("origin records how a ticket came in; it does not change")
        if column == "size":
            if value not in WEIGHT:
                raise TrackError(f"size is one of {' '.join(WEIGHT)}")
        if column == "id" and value != ticket:
            if not re.fullmatch(SLUG, value):
                raise TrackError("an id is lowercase letters, digits and dashes")
            if any(r["id"] == value for r in plan.rows):
                raise TrackError(f"{plan.name}: ticket {value} exists")
        if column == "item":
            check_item(value)
        values[column] = value
    changes = [f"{c}={v}" for c, v in values.items() if row.get(c, "") != v]
    if not changes:
        return f"{ticket}: unchanged"
    renamed = values.get("id", ticket)
    candidate: list[Row] = [dict(existing) for existing in plan.rows]  # type: ignore[misc]
    for existing in candidate:
        if existing["id"] == ticket:
            existing.update(values)  # type: ignore[typeddict-item]
        if renamed != ticket and existing.get("parent") == ticket:
            existing["parent"] = renamed
    Plan(plan.name, plan.header, candidate).validate()
    if "parent" in values:
        plan.ensure_parent_column()
    if renamed != ticket:
        store.rename_notes(plan.name, ticket, renamed)
    plan.rows = candidate
    plan.sort()
    done(store, plan, f"{plan.name}: {ticket} " + ", ".join(changes))
    return f"{ticket}: " + ", ".join(changes)


def deletion(plan: Plan, tickets: list[str]) -> list[str]:
    """What deleting the tickets takes: each one, and a group's leaves with it."""
    if not tickets:
        raise TrackError("name the tickets to delete")
    gone: list[str] = []
    for ticket in tickets:
        plan.row(ticket)
        gone.extend(row["id"] for row, _ in plan.tree(ticket) if row["id"] not in gone)
    return gone


def delete(store: Store, plan: Plan, tickets: list[str]) -> str:
    """Removes tickets, groups with their leaves, and their notes at once;
    their events keep them."""
    gone = deletion(plan, tickets)
    plan.rows = [row for row in plan.rows if row["id"] not in gone]
    noted = sum(store.drop_notes(plan.name, ticket) for ticket in gone)
    done(store, plan, f"{plan.name}: delete {', '.join(gone)}")
    return f"deleted {', '.join(gone)}" + (
        f" with {noted} note file{'s' if noted != 1 else ''}" if noted else ""
    )


def bulk_edit(plan: Plan, edits: dict[str, dict[str, str]]) -> tuple[Plan, list[str]]:
    """The plan after cell edits of many tickets, and one line per ticket.

    The user approves these, so the rules that keep agents honest (status
    only through set, origin fixed) do not hold; the
    tree's own shape still does.
    """
    if not edits:
        raise TrackError("name the tickets to edit")
    children = plan.children()
    rows: list[Row] = [dict(existing) for existing in plan.rows]  # type: ignore[misc]
    by_id = {row["id"]: row for row in rows}
    renames: dict[str, str] = {}
    lines: list[str] = []
    for ticket, values in edits.items():
        if ticket not in by_id:
            raise TrackError(f"{plan.name}: no ticket {ticket}")
        row = by_id[ticket]
        changed: list[str] = []
        for column, value in values.items():
            if column not in (*plan.header, "parent"):
                raise TrackError(f"{plan.name}: columns are {' '.join(plan.header)}")
            value = value.strip()
            if "|" in value:
                raise TrackError("a cell cannot hold |")
            if column == "parent" and value == "-":
                value = ""
            if column == "status":
                word, mapped = claim(value)
                if children[ticket]:
                    raise TrackError(
                        f"{ticket}: a group's status comes from its leaves"
                    )
                # A cell holds no reason, and a stored claim without one
                # reads as the user's move for nothing they can act on:
                # claims that need a reason go through set, a review
                # through a handoff with its range.
                if (word, mapped) == (Word.USER, "review"):
                    raise TrackError(
                        f"{ticket}: a review needs its range: track_handoff"
                        " with next=review"
                    )
                if word in NEEDS_REASON and not mapped:
                    raise TrackError(f"{ticket}: say why it is {word}: track_set")
                value = word
                reason = mapped or DEFAULT_REASON.get(word, "")
                if (row.get("reason", ""), row.get("why", "")) != (reason, ""):
                    changed.append(f"reason={reason}")
                    row["reason"] = reason
                    row["why"] = ""
            if column == "size" and value not in WEIGHT:
                raise TrackError(f"size is one of {' '.join(WEIGHT)}")
            if column == "item":
                check_item(value)
            if column == "id" and value != ticket:
                if not re.fullmatch(SLUG, value):
                    raise TrackError("an id is lowercase letters, digits and dashes")
                if value in by_id or value in renames.values():
                    raise TrackError(f"{plan.name}: ticket {value} exists")
                renames[ticket] = value
            if row.get(column, "") != value:
                changed.append(f"{column}={value}")
                row[column] = value  # type: ignore[literal-required]
        if changed:
            lines.append(f"{ticket}: " + ", ".join(changed))
    for row in rows:
        parent = row.get("parent", "")
        explicit = "parent" in edits.get(row["id"], {})
        if parent in renames and not explicit:
            row["parent"] = renames[parent]
    edited = Plan(plan.name, list(plan.header), rows, plan.source)
    edited.validate()
    if any("parent" in values for values in edits.values()):
        edited.ensure_parent_column()
    edited.sort()
    return edited, lines


def bulk(store: Store, plan: Plan, edits: dict[str, dict[str, str]]) -> str:
    """Applies cell edits of many tickets in one commit."""
    edited, lines = bulk_edit(plan, edits)
    if not lines:
        return "unchanged"
    for ticket, values in edits.items():
        if values.get("id", ticket).strip() != ticket:
            store.rename_notes(plan.name, ticket, values["id"].strip())
    done(store, edited, f"{plan.name}: edit " + ", ".join(edits))
    return "\n".join(lines)


def move(store: Store, plan: Plan, ticket: str, where: str, other: str | None) -> str:
    """Moves a ticket among its siblings: top, bottom, before or after one."""
    row = plan.row(ticket)
    rows = [r for r in plan.rows if r is not row]
    peers = [
        i for i, r in enumerate(rows) if r.get("parent", "") == row.get("parent", "")
    ]
    if where == "top":
        rows.insert(peers[0] if peers else 0, row)
    elif where == "bottom":
        rows.insert(peers[-1] + 1 if peers else 0, row)
    else:
        if other is None:
            raise TrackError("before and after need another ticket")
        anchor = plan.row(other)
        if anchor is row:
            raise TrackError("a ticket cannot move relative to itself")
        if anchor.get("parent", "") != row.get("parent", ""):
            raise TrackError(
                "a ticket can move only among siblings; change its parent first"
            )
        rows.insert(rows.index(anchor) + (where == "after"), row)
    if [r["id"] for r in rows] == [r["id"] for r in plan.rows]:
        return f"{ticket}: already there"
    plan.rows = rows
    plan.sort()
    place = where if other is None else f"{where} {other}"
    done(store, plan, f"{plan.name}: move {ticket} {place}")
    return f"{ticket}: moved {place}"


def find_item(store: Store, key: str, project: str | None = None) -> sqlite3.Row:
    """An item by how a call names it: a slug of project, project/slug, a
    remote key (ENT-4391, repo!12) or a project's name."""
    from . import remote as rem

    if project and re.fullmatch(SLUG, key) and key in plan_slugs(store, project):
        return store.item(store.item_id(project, key))
    if "/" in key and key.partition("/")[0] in store.projects():
        return rem.resolve_item(store, key)
    if key in store.projects():
        return store.project_row(key)
    return rem.need(store, key)


def plan_slugs(store: Store, project: str) -> set[str]:
    return {r["id"] for r in store.load(project).rows}


def move_under(
    store: Store,
    key: str,
    under: str,
    project: str | None = None,
    where: str | None = None,
    other: str | None = None,
) -> str:
    """Places an item under another ticket or a project (5.4); under="-"
    clears it. A local ticket moves within its plan, at any depth, then
    among its new siblings where says; a remote item's place is recorded
    as a place event and holds until moved again or cleared."""
    from . import config, tree

    row = find_item(store, key, project)
    if row["kind"] == "project":
        raise TrackError("a project moves with track_new under=, not here")
    if row["source"] == "local":
        plan = store.load(row["project"])
        if under == CLEAR or under == row["project"]:
            parent = "-"
        else:
            target = find_item(store, under, row["project"])
            if target["source"] != "local":
                raise TrackError(
                    f"{key} is a local ticket: it moves under a local ticket or "
                    "a project, or to its plan's top with under='-'"
                )
            if target["project"] != row["project"]:
                said = to_project(store, row, target)
                if where:
                    said += "; " + move(
                        store, store.load(target["project"]), row["slug"], where, other
                    )
                return said
            if target["kind"] == "project":
                parent = "-"
            else:
                parent = target["slug"]
        said = update(store, plan, row["slug"], {"parent": parent})
        if where:
            said += "; " + move(
                store, store.load(row["project"]), row["slug"], where, other
            )
        return said
    name = row["ext_key"]
    if under == CLEAR:
        store.event(row["id"], "place", {"under": None})
        return f"{name}: placed back where its own rules put it"
    target = find_item(store, under, project)
    if target["kind"] == "mr":
        raise TrackError(
            "an item goes under a ticket or a project, not a change request"
        )
    parents = tree.parents_of(store, config.load())
    if target["id"] == row["id"] or row["id"] in parents.ancestors(target["id"]):
        raise TrackError(f"{under} is {name} or under it; that would make a cycle")
    store.event(row["id"], "place", {"under": target["id"], "key": under})
    return f"{name}: placed under {under}"


def to_project(store: Store, row: sqlite3.Row, target: sqlite3.Row) -> str:
    """Moves a local ticket and everything under it to another project, at
    its top or under one of its tickets. Notes, events, decisions, threads
    and links go along, as they hang off the items; the id stays, so the
    target must not have it already."""
    old, new = row["project"], target["project"]
    moving = [row]
    at = 0
    while at < len(moving):
        moving += store.items.child_tickets(moving[at]["id"])
        at += 1
    taken = {
        r["slug"]
        for r in store.ticket_rows(new)
        if r["slug"] in {m["slug"] for m in moving}
    }
    if taken:
        raise TrackError(f"{new} has {', '.join(sorted(taken))} already; rename first")
    parent = target["id"]
    with store.atomic():
        store.items.move(row["id"], parent)
        for item in moving:
            store.items.set_project(item["id"], new)
            store.links.retarget(
                f"local:{old}/{item['slug']}", f"local:{new}/{item['slug']}"
            )
            store.event(item["id"], "move", {"from": old, "to": new})
        place = new if target["kind"] == "project" else f"{new}/{target['slug']}"
        store.commit(f"{old}/{row['slug']}: moved to {place}")
    more = f" with {len(moving) - 1} under it" if len(moving) > 1 else ""
    return f"{row['slug']}: moved from {old} to {place}{more}"


def note(store: Store, plan: Plan, ticket: str, text: str, heading: str) -> str:
    """Adds a dated note to a ticket, or with no ticket to the project.

    A status heading instead replaces the few lines saying where it stands.
    """
    if ticket:
        plan.row(ticket)
    text = text.strip()
    if not text:
        raise TrackError("empty note")
    where = f"{plan.name}/{ticket}" if ticket else plan.name
    if heading == "status":
        text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
        if text.count("\n") >= STATUS_LINES:
            raise TrackError(
                f"a status is at most {STATUS_LINES} lines; details go in a note"
            )
        store.set_status_line(plan.name, ticket, text)
        store.commit(f"{where}: status")
        return f"{ticket or plan.name}: status is {text!r}"
    store.append_note(plan.name, ticket, heading, text)
    store.commit(f"{where}: {heading}")
    return f"{ticket or plan.name}: {heading} noted"


def edit(store: Store, plan: Plan, ticket: str | None) -> None:
    """Opens the plan, or a ticket's notes, in the user's editor."""
    if ticket:
        plan.row(ticket)  # "" is the project's notes, None the plan
    if ticket is None:
        before = store.plan_document(plan.name)
    else:
        before = store.read_notes(plan.name, ticket).render()
    with tempfile.TemporaryDirectory(prefix="track-") as folder:
        path = Path(folder) / (
            "plan.md" if ticket is None else f"{ticket or 'notes'}.md"
        )
        path.write_text(before)
        subprocess.run([os.environ.get("EDITOR", "vi"), str(path)])
        after = path.read_text()
    if after != before:
        apply_edit(store, plan.name, ticket, after)


def apply_edit(store: Store, name: str, ticket: str | None, text: str) -> str:
    """Takes back an edited plan.md (ticket None) or notes file."""
    what = "plan" if ticket is None else "notes" if not ticket else ticket
    with store.atomic():
        if ticket is None:
            edited, prose = parse_plan(text, name)
            edited.sort()
            store.set_prose(name, prose)
            store.save(edited)
        else:
            store.write_notes(name, ticket, Notes.parse(text))
        store.project_touched = name
        store.commit(f"{name}: edit {what}")
    return f"{name}: {what} edited"


def new_project(
    store: Store,
    name: str,
    repos: list[str],
    under: str | None = None,
    owner: str = "",
) -> str:
    """A new project: its own tab, or nested under another project, whose
    identity and owner it takes unless an owner is given."""
    if not re.fullmatch(SLUG, name):
        raise TrackError("a project name is lowercase letters, digits and dashes")
    where = store.create(name, repos, owner=owner, under=under or None)
    store.commit(f"{name}: new project")
    place = f"under {under}" if under else "a tab"
    who = store.owner(name)
    return f"{name}: created, {place}, owner {who or 'the user'} ({where})"


def set_owner(store: Store, name: str, agent: str) -> str:
    """Hands a project and everything under it to another agent at once."""
    agent = agent.strip().lower()
    if agent in ("user", "you", "-"):
        agent = ""
    if agent and not re.fullmatch(r"[a-z][a-z0-9-]*", agent):
        raise TrackError("an owner is an agent's name, or empty for the user")
    if store.project_parent(name) is not None:
        top = store.project_parent(name)
        raise TrackError(f"{name} is under {top}; hand over {top} instead")
    before = store.owner(name)
    if before == agent:
        return f"{name}: already {agent or 'the user'}'s"
    moved = [name, *store.under(name)]
    store.set_owner(name, agent)
    store.commit(f"{name}: owner {before or 'user'} -> {agent or 'user'}")
    return (
        f"{', '.join(moved)}: owner {before or 'the user'} → {agent or 'the user'};"
        f" only {agent or 'the user'}'s sessions hear its news from now on"
    )


def retire(store: Store, name: str) -> str:
    """Retires a project: its tab, its items in NOW and its sessions' news
    go; nothing is deleted, and writes to it still work."""
    if name in store.retired():
        return f"{name}: already retired"
    store.retire(name)
    store.commit(f"{name}: retired")
    return (
        f"{name}: retired; its tab, its items in NOW and its sessions' news are"
        " gone, nothing is deleted; track_revive brings it back"
    )


def revive(store: Store, name: str) -> str:
    """Brings a retired project back as it was."""
    row = store.project_row(name)
    if (row["state"], row["reason"]) != ("none", "retired"):
        if name in store.retired():
            up = store.project_parent(name)
            while up and store.project_row(up)["reason"] != "retired":
                up = store.project_parent(up)
            raise TrackError(f"{name} is under {up}, which is retired; revive {up}")
        return f"{name}: not retired"
    store.revive(name)
    store.commit(f"{name}: revived")
    return f"{name}: revived, back as it was"


def retired_note(store: Store, name: str) -> str:
    """The line a write to a retired project ends with, or ""."""
    if name in store.retired():
        return f"\n(note: {name} is retired; track_revive brings it back)"
    return ""


def rename_project(store: Store, name: str, new: str) -> str:
    """Renames a project with its notes; the repos file comes along."""
    if not re.fullmatch(SLUG, new):
        raise TrackError("a project name is lowercase letters, digits and dashes")
    store.load(name)
    store.rename(name, new)
    store.commit(f"{name}: rename to {new}")
    return f"{name}: renamed to {new}"


def delete_project(store: Store, name: str) -> str:
    """Deletes a project: plan, notes and repos; its events keep them."""
    tickets = len(store.load(name).rows)
    store.remove(name)
    store.commit(f"{name}: delete project")
    return (
        f"{name}: deleted with {tickets} ticket{'s' if tickets != 1 else ''} "
        f"({store.history_hint(name)} to get it back)"
    )


def ask(
    store: Store,
    plan: Plan,
    question: str,
    options: list[str] | None = None,
    pick: int | None = None,
    ticket: str = "",
    context: str = "",
) -> str:
    """Asks the user to decide something; returns the decision's id."""
    if ticket:
        plan.row(ticket)
    question, cleaned, pick = decisions.check(question, options or [], pick)
    decision = Decision(
        id=store.next_decision_id(),
        question=question,
        options=cleaned,
        pick=pick,
        ticket=ticket,
        context=context.strip(),
        created=decisions.now(),
        project=plan.name,
    )
    store.save_decisions(plan.name, [*store.decisions(plan.name), decision])
    store.commit(f"{plan.name}: ask {decision.id}")
    return decision.id


def settle(store: Store, id: str, status: str, answer: str, by: str) -> Decision:
    """Answers or withdraws an open decision, wherever it was asked."""
    found = store.find_decision(id)
    if found.status != "open":
        raise TrackError(f"{found.id} is already {found.status}")
    settled = dataclasses.replace(
        found,
        status=status,
        answer=answer,
        answered_by=by,
        answered=decisions.now(),
    )
    store.save_decisions(
        found.project,
        [settled if d.id == found.id else d for d in store.decisions(found.project)],
    )
    return settled


def answer(store: Store, id: str, text: str, by: str = "chat") -> str:
    """Records the user's answer: an option's number, or free text. The
    answer becomes a decision note on the ticket, or on the project."""
    if by not in ("tui", "chat"):
        raise TrackError("an answer comes by tui or chat")
    decision = settle(
        store, id, "answered", decisions.resolve(store.find_decision(id), text), by
    )
    tickets = {row["id"] for row in store.load(decision.project).rows}
    ticket = decision.ticket if decision.ticket in tickets else ""
    store.append_note(
        decision.project,
        ticket,
        "decision",
        f"{decision.id}: {decision.question} -> {decision.answer}",
    )
    store.commit(f"{decision.project}: answer {decision.id}")
    return f"{decision.id}: {decision.answer}"


def withdraw(store: Store, id: str, reason: str) -> str:
    """Takes back a question that no longer needs the user."""
    reason = " ".join(reason.split())
    if not reason:
        raise TrackError("say why it is withdrawn (reason)")
    decision = settle(store, id, "withdrawn", reason, "")
    store.commit(f"{decision.project}: withdraw {decision.id}")
    return f"{decision.id}: withdrawn"


def reply(store: Store, id: str, text: str, author: decisions.Author) -> str:
    """Adds a message to an open decision's talk."""
    if author not in ("user", "agent"):
        raise TrackError("a reply comes from the user or the agent")
    found = store.find_decision(id)
    if found.status != "open":
        raise TrackError(f"{found.id} is already {found.status}")
    message = decisions.Message(author, decisions.message_text(text), decisions.now())
    replied = dataclasses.replace(found, thread=(*found.thread, message))
    store.save_decisions(
        found.project,
        [replied if d.id == found.id else d for d in store.decisions(found.project)],
    )
    store.commit(f"{found.project}: reply {found.id}")
    return f"{found.id}: {len(replied.thread)} messages"


# Claim events: what says whose move it is after a note or commit.
CLAIM_EVENTS = ("handoff", "status", "ask", "answer", "withdraw")
NEXT = ("review", "continue", "blocked", "ask")


def reviewed(review: dict | None) -> tuple[str, str, str]:
    """The state a review handoff takes, from git review list --json."""
    commits = (review or {}).get("commits") or []
    if review and review.get("covered") and commits:
        return Word.AGENT, "land", "approved earlier, nothing new"
    approved = sum(c.get("verdict") == "approved" for c in commits)
    if not approved:
        return Word.USER, "review", ""
    n, new = len(commits), len(commits) - approved
    return (
        Word.USER,
        "review",
        f"{approved} of {n} commits approved; {new} new or changed",
    )


MAINLINES = {"main", "master", "trunk", "HEAD"}


def mainline(name: str) -> bool:
    """main, master, origin/main, HEAD and the like: never a ticket's own."""
    return name.strip().removeprefix("origin/") in MAINLINES


def merged_pr(store: Store, item: int) -> bool:
    """A change request linked to the item has merged."""
    from . import remote as rem

    for other in rem.graph(store).of(item):
        found = store.item(other)
        if found is not None and found["kind"] == "mr" and found["state"] == "merged":
            return True
    return False


def handoff(
    store: Store,
    plan: Plan,
    ticket: str,
    text: str,
    next: str,
    range: str = "",
    branch: str = "",
    reason: str = "",
    question: str = "",
    options: list[str] | None = None,
    pick: int | None = None,
    context: str = "",
    review: dict | None = None,
) -> str:
    """Writes the handoff note and says whose move it is, in one go.

    review (with the range or branch to look at) hands it to the user;
    continue keeps it with the agent; blocked holds it with the reason;
    ask opens a decision for the user on the ticket.

    review, for next=review, is what git review list --json says of the
    range: every commit approved at its diff as it is now lands it at
    once; else the user's review says how much is already approved.
    """
    row = plan.row(ticket)
    if plan.children()[ticket]:
        raise TrackError(f"{ticket}: hand off a leaf; a group's status follows them")
    if next not in NEXT:
        raise TrackError(f"next is one of {', '.join(NEXT)}")
    text = text.strip()
    if not text:
        raise TrackError("a handoff says what happened and what is next (text)")
    state = row["status"]
    said = ""
    extra: dict[str, object] = {"next": next}
    if branch.strip() and mainline(branch):
        # A ticket's branch is its own; main linked as one never lands.
        raise TrackError(
            f"{branch.strip()} is the mainline, not {ticket}'s branch;"
            " name the ticket's branch, or leave branch out"
        )
    item = store.item_id(plan.name, ticket)
    # Its pull request merged: the ticket is done, and a late handoff
    # only adds its note.
    settled = state == Word.DONE and merged_pr(store, item)
    if settled and next == "ask":
        raise TrackError(
            f"{ticket} is done (its pull request merged); ask on an open"
            " ticket, or reopen this one with track_set first"
        )
    with store.atomic():
        if settled:
            said = "stays done: its pull request merged"
        elif next == "review":
            where = range.strip() or branch.strip()
            if not where:
                raise TrackError(
                    "next=review needs the range or branch the user reviews"
                )
            word, reason_, why = reviewed(review)
            said = set_status(store, plan, ticket, word, reason_, why)
            if said.startswith(f"{ticket}: already"):
                said = ""
            extra.update(range=range.strip(), branch=branch.strip())
        elif next == "continue":
            if (state, row.get("reason")) != (Word.AGENT, "work"):
                said = set_status(store, plan, ticket, "agent", "work")
        elif next == "blocked":
            if not reason.strip():
                raise TrackError("next=blocked needs the reason (reason)")
            if state != Word.HOLD:
                said = set_status(store, plan, ticket, "hold", reason)
            extra["reason"] = " ".join(reason.split())
        else:
            if not question.strip():
                raise TrackError("next=ask needs the question for the user (question)")
            said = ask(store, plan, question, options, pick, ticket, context)
            extra["thread"] = said
            said = f"asked {said}"
        if branch.strip():
            store.links.add(item, branch.strip(), "branch")
        store.append_note(plan.name, ticket, "handoff", text, "handoff", extra)
        store.commit(f"{plan.name}: {ticket} handoff, next {next}")
    return f"{ticket}: handed off, next {next}" + (f" ({said})" if said else "")
