"""The plans over MCP stdio, for agents; the user has the live view.

Every tool goes through track.changes, so agents meet the same rules as
everyone, and each call lands in one transaction. Output names statuses in
words. A tool without a project uses the one the server's working directory
resolves to (identity, then the project whose repos hold it).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Literal

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

# derive at start: a deploy under a running server never mixes versions.
from . import backup, config, derive, mcp_remote, text  # noqa: F401
from . import changes as rules
from . import remote as rem
from .here import resolve
from .mcp_remote import INSTRUCTIONS
from .model import Plan, TrackError
from .rules import nordhealth_mcp
from .rules.nordhealth_mcp import INSTRUCTIONS as NORDHEALTH
from .store import Store

store = Store(actor=os.environ.get("TRACK_AGENT") or "agent")
server = FastMCP(
    "track",
    instructions=(
        "The user's private tracker for big multi-session work, kept in one "
        f"sqlite file ({store.path}); every tool call is recorded as events. "
        "Plan freely: add, split, reorder and finish work in any order; tickets "
        "nest to any depth and a group derives its status from its leaves. Read a ticket with track_show "
        "before working on it. End each step with track_handoff (next=review "
        "with the range or branch, continue, blocked with the reason, or ask "
        "with the question), never just a chat message; other notes go to "
        "track_note, and track_note kind status keeps a one-to-three line "
        "where-it-stands. When the user must choose, use track_decision_ask. "
        "Only track_delete and track_delete_project ask the user to approve; "
        "never add or delete projects unless the user asked."
        + INSTRUCTIONS
        + NORDHEALTH
    ),
)

READ_ONLY = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, openWorldHint=False
)
LOCAL_WRITE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, openWorldHint=False
)
DESTRUCTIVE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, openWorldHint=False
)
# The seven words, and for one release the retired ones, mapped and said so.
State = Literal[
    "todo",
    "hold",
    "agent",
    "user",
    "other",
    "done",
    "none",
    "wip",
    "review",
    "landing",
    "attention",
]
Size = Literal["S", "S–M", "M", "M–L", "L", "L–XL", "XL"]


def project_here() -> str | None:
    return resolve(store, config.load(), os.getcwd()).project or store.project_here()


def plan(project: str | None) -> Plan:
    name = project or project_here()
    if not name:
        raise TrackError(
            "no project lists this folder; pass project, one of "
            + ", ".join(store.projects())
        )
    return store.load(name)


def change(project: str | None, action: Callable[[Plan], str]) -> str:
    """Runs a write on the project's plan in one transaction; the answer
    says so when the project is retired."""
    with store.atomic():
        loaded = plan(project)
        return action(loaded) + rules.retired_note(store, loaded.name)


def settle(action: Callable[[], str]) -> str:
    with store.atomic():
        return action()


@server.tool(annotations=READ_ONLY)
def track_projects() -> str:
    """Every project with its progress bar and status tally; a retired
    one in one line."""
    retired = store.retired()
    return "\n".join(
        f"{name}: retired"
        if name in retired
        else text.summary(store.load(name), words=True, store=store)
        for name in store.projects()
    )


@server.tool(annotations=READ_ONLY)
def track_list(project: str | None = None, active: bool = False) -> str:
    """A project's tickets, in order: status, id, size (share done for a group), item.

    🗒 marks a ticket with notes. active=True lists only in-progress leaves, each
    with its status line, or the start of its newest note.
    """
    loaded = plan(project)
    if active:
        return text.brief(store, loaded, words=True)
    return text.detail(store, loaded, words=True)


@server.tool(annotations=READ_ONLY)
def track_show(id: str = "", project: str | None = None) -> str:
    """A ticket's row, its children and all of its notes; with no id, the
    project's own notes."""
    return text.show(store, plan(project), id)


@server.tool(annotations=READ_ONLY)
def track_next(project: str | None = None) -> str:
    """The live leaves (the user's, an agent's, someone else's) and the
    first todo ones, in tree order."""
    return text.next_up(plan(project), words=True, store=store)


@server.tool(annotations=LOCAL_WRITE)
def track_set(
    id: str, state: State, reason: str = "", project: str | None = None
) -> str:
    """Claims a leaf: whose move it is, in one of seven words.

    todo nobody's yet; agent an agent's (reason work, reply, land); user the
    user's (reason ask, review, reply, ci, merge, task, ...: a question, a
    check only they can make); other someone else's; hold parked; done
    finished; none out of scope. hold, none, user and other need a reason:
    a word of the list, or a line for people (at most 100 characters),
    which becomes a note. Handing work to the user's review is
    track_handoff(next="review"). wip, review, landing and attention still
    map (to agent·work, user·review, agent·land, user·task) for now.
    """
    return change(project, lambda p: rules.set_status(store, p, id, state, reason))


@server.tool(annotations=LOCAL_WRITE)
def track_note(
    text: str,
    id: str = "",
    kind: Literal["note", "decision", "open", "status"] = "note",
    project: str | None = None,
) -> str:
    """Adds a dated note to a ticket, newest on top, or with no id to the
    project itself: bullets, one fact per line, no pasted logs.

    Handoffs go through track_handoff, which also says whose move it is.
    decision: what the user decided and why. open: an unresolved
    question or assumption a later ticket must remember. status: replaces, never
    appends to, the one to three freetext lines above the notes that tell the
    user where the ticket stands, in their terms (4/9 test scenarios pass, PR
    opened, waiting on review); write it whole whenever that changes.
    """
    if kind == "handoff":  # type: ignore[comparison-overlap]
        raise TrackError(
            "a handoff goes through track_handoff, with next=review|continue|"
            "blocked|ask, so it also says whose move it is"
        )
    return change(project, lambda p: rules.note(store, p, id, text, kind))


@server.tool(annotations=LOCAL_WRITE)
def track_handoff(
    id: str,
    text: str,
    next: Literal["review", "continue", "blocked", "ask"],
    range: str = "",
    branch: str = "",
    reason: str = "",
    question: str = "",
    options: list[str] | None = None,
    pick: int | None = None,
    context: str = "",
    project: str | None = None,
) -> str:
    """Hands a leaf off at the end of a step: the note and whose move it is,
    in one call. next is required:

    review: give range (base..branch) or branch, which the user's review
    opens. The ticket goes to user·review, or straight to agent·land when
    git review already has every commit approved as it is now.
    continue: you (or the next session) carry on; the ticket stays or goes agent·work.
    blocked: give reason; the ticket is held with it.
    ask: give question (and options, pick, context as track_decision_ask);
    it opens a decision for the user on the ticket.

    text: what happened and the next concrete action, enough for a fresh
    session: bullets, PR number, branch, checks run.
    """
    seen = None
    if next == "review":
        from . import reviews

        seen = reviews.review_status(store, plan(project).name, id, range, branch)
    return change(
        project,
        lambda p: rules.handoff(
            store,
            p,
            id,
            text,
            next,
            range,
            branch,
            reason,
            question,
            options,
            pick,
            context,
            seen,
        ),
    )


@server.tool(annotations=LOCAL_WRITE)
def track_decision_ask(
    question: str,
    options: list[str] | None = None,
    pick: int | None = None,
    ticket: str = "",
    context: str = "",
    project: str | None = None,
) -> str:
    """Asks the user to decide something; returns its id, like q12, which you
    and the user both use to refer to it.

    question: one line, at most 160 characters. options: up to 6 short
    choices, numbered from 1; pick: the number of the one you recommend.
    ticket: the ticket it is about, or empty for the whole project. context:
    optional free text or a path to read. The user answers in the live view,
    or in chat, which you record with track_decision_answer.
    """
    return change(
        project,
        lambda p: rules.ask(store, p, question, options, pick, ticket, context),
    )


@server.tool(annotations=READ_ONLY)
def track_decisions(
    project: str | None = None,
    status: Literal["open", "answered", "withdrawn", "all"] = "open",
) -> str:
    """Decisions, one line each: q12 [ticket or project] question ("user
    wrote last" when the user's reply waits on you) (pick: option), or the
    answer once settled. Without a project, the one this folder belongs to,
    else every project."""
    name = project or project_here()
    if name:
        store.load(name)
    return text.decision_list(store, [name] if name else store.projects(), status)


@server.tool(annotations=LOCAL_WRITE)
def track_decision_answer(
    id: str, answer: str, by: Literal["chat", "tui"] = "chat"
) -> str:
    """Records the user's answer to a decision, given in chat: an option's
    number (from 1) or free text. It also becomes a decision note on the
    ticket, or on the project."""
    return settle(lambda: rules.answer(store, id, answer, by))


@server.tool(annotations=LOCAL_WRITE)
def track_decision_reply(id: str, text: str) -> str:
    """Adds your message under an open decision, which puts it back in front
    of the user."""
    return settle(lambda: rules.reply(store, id, text, "agent"))


@server.tool(annotations=LOCAL_WRITE)
def track_decision_withdraw(id: str, reason: str) -> str:
    """Withdraws an open decision the user no longer needs to make, with why."""
    return settle(lambda: rules.withdraw(store, id, reason))


@server.tool(annotations=LOCAL_WRITE)
def track_add(
    id: str,
    size: Size,
    item: str,
    parent: str | None = None,
    project: str | None = None,
    links: list[str] | None = None,
) -> str:
    """Adds a todo ticket after its last sibling. parent is any ticket (a
    leaf becomes a group) or none; item is at most 100 characters; links are keys or URLs it
    links with (see track_link)."""
    return change(
        project,
        lambda p: with_links(p, id, links, rules.add(store, p, id, size, item, parent)),
    )


def with_links(plan: Plan, ticket: str, links: list[str] | None, said: str) -> str:
    """Links a ticket just added or changed with each of links."""
    for other in links or []:
        said += "; " + rem.link(store, f"{plan.name}/{ticket}", other)
    return said


@server.tool(annotations=LOCAL_WRITE)
def track_split(
    id: str, pieces: list[dict[str, str]], project: str | None = None
) -> str:
    """Breaks a leaf into pieces, each {"id", "size", "item"}. Under a group
    the pieces take the leaf's place, its notes going to the first; a
    top-level leaf becomes the pieces' group."""
    return change(project, lambda p: rules.split(store, p, id, pieces))


@server.tool(annotations=LOCAL_WRITE)
def track_update(
    id: str,
    changes: dict[str, str],
    project: str | None = None,
    links: list[str] | None = None,
) -> str:
    """Changes cells of a ticket: item, size, id (renames its notes), parent ("-" for top level) or an extra
    column. The state changes only through track_set. links are keys or
    URLs to link it with (see track_link)."""
    renamed = changes.get("id") or id
    return change(
        project,
        lambda p: with_links(
            p, renamed, links, rules.update(store, p, id, dict(changes))
        ),
    )


@server.tool(annotations=LOCAL_WRITE)
def track_move(
    id: str,
    where: Literal["top", "bottom", "before", "after"] | None = None,
    other: str | None = None,
    under: str | None = None,
    project: str | None = None,
) -> str:
    """Reorders a ticket among its siblings (where; before and after need
    other), or places it under another ticket or a project, at any depth
    (under; "-" puts it back where its own rules put it). id and under are
    slugs of the project, project/slug, or remote keys (ENT-4391,
    repo!12); a remote item placed by hand stays there until moved again.
    A local ticket moves to another project with under=<project> or
    under=<project>/<slug>: everything under it, its notes, events,
    decisions and links go along, and its id stays (refused when the
    project has that id already). With both, it moves under first, then
    among its new siblings."""
    if (where in ("before", "after")) != (other is not None):
        raise TrackError("other goes with before and after, and only with them")
    if under is not None:
        name = project or project_here()
        return settle(lambda: rules.move_under(store, id, under, name, where, other))
    if where is None:
        raise TrackError("say where among its siblings, or under what")
    return change(project, lambda p: rules.move(store, p, id, where, other))


class Approval(BaseModel):
    approve: bool = Field(default=True, description="Apply these changes")


async def approved(ctx: Context, message: str) -> None:
    """Asks the user, not the agent, through the client; refuses unless yes."""
    try:
        answer = await ctx.elicit(message, Approval)
    except Exception as error:  # a client without elicitation cannot ask
        raise TrackError(
            f"this needs the user's approval, which the client could not ask: {error}"
        ) from error
    if answer.action != "accept" or not answer.data.approve:
        raise TrackError("the user did not approve; nothing changed")


async def approve_then(
    ctx: Context,
    project: str | None,
    preview: Callable[[Plan], str],
    action: Callable[[Plan], str],
) -> str:
    # The plan is read again after the user answers: what changes is what
    # they saw, or nothing. No transaction stays open while they are asked.
    shown = preview(plan(project))
    await approved(ctx, shown)
    with store.atomic():
        current = plan(project)
        if preview(current) != shown:
            raise TrackError(
                "the plan changed while the user was asked; nothing changed"
            )
        return action(current)


@server.tool(annotations=DESTRUCTIVE)
async def track_delete(ctx: Context, ids: list[str], project: str | None = None) -> str:
    """Deletes tickets with their notes, a group with all its leaves, at
    once; their events keep them. The user approves it first, in the client."""

    def preview(p: Plan) -> str:
        return f"{p.name}: delete {', '.join(rules.deletion(p, ids))} and their notes?"

    return await approve_then(
        ctx, project, preview, lambda p: rules.delete(store, p, ids)
    )


@server.tool(annotations=LOCAL_WRITE)
def track_bulk(
    edits: dict[str, dict[str, str]] | None = None,
    project: str | None = None,
    add: list[dict[str, str]] | None = None,
) -> str:
    """Changes many tickets in one change. add first creates todo tickets,
    each {"id", "item", "size" (default S), "under"?}; then edits sets cells,
    {id: {column: value}}, with item, size, status, id, parent or under
    (another ticket, "-" for top level) or an extra column. To regroup old
    done tickets: add the group tickets, then edit each done one's under to
    its group; a group whose children are all done folds to one dim line."""

    def apply(p: Plan) -> str:
        said = []
        for ticket in add or []:
            said.append(
                rules.add(
                    store,
                    p,
                    ticket.get("id", ""),
                    ticket.get("size") or "S",
                    ticket.get("item", ""),
                    ticket.get("under") or ticket.get("parent") or None,
                )
            )
            p = store.load(p.name)
        if edits:
            renamed = {
                ticket: {("parent" if c == "under" else c): v for c, v in cells.items()}
                for ticket, cells in edits.items()
            }
            said.append(rules.bulk(store, p, renamed))
        if not said:
            raise TrackError("give add, edits or both")
        return "\n".join(said)

    return change(project, apply)


@server.tool(annotations=LOCAL_WRITE)
def track_new(
    name: str, repos: list[str] | None = None, under: str | None = None
) -> str:
    """Creates a project, only when the user asked; repos are the paths it
    belongs to. Top level it is its own tab in the live view; under names a
    project to nest it in. Its owner is you (TRACK_AGENT), or under's."""
    agent = os.environ.get("TRACK_AGENT", "")
    return settle(
        lambda: rules.new_project(store, name, repos or [], under=under, owner=agent)
    )


@server.tool(annotations=LOCAL_WRITE)
def track_owner(project: str, agent: str) -> str:
    """Hands a top-level project and everything under it to another agent
    ("" for the user), when the user asks ("koko takes tr05 this week").
    Owners change hands, never mix: from then on only the new owner's
    sessions hear its news, and the previous owner's are told it left."""
    return settle(lambda: rules.set_owner(store, project, agent))


@server.tool(annotations=LOCAL_WRITE)
def track_release(id: str = "", project: str | None = None) -> str:
    """Lets go of a ticket this session holds (id), or of every ticket it
    holds (no id), so other sessions of the agent hear its news again. A
    session holds a ticket once it acts on it; the harness hook, which
    knows the session, does the release after this call. Acting on the
    ticket again holds it again."""
    what = f"{project + '/' if project else ''}{id}" if id else "every ticket"
    return f"released {what} for this session"


@server.tool(annotations=LOCAL_WRITE)
def track_retire(project: str) -> str:
    """Retires a project when the user says it is over for now ("retire
    th04"): its tab, its items in NOW and its sessions' news go; nothing
    is deleted, writes to it still work, and track_revive brings it back
    as it was. Needs no approval."""
    return settle(lambda: rules.retire(store, project))


@server.tool(annotations=LOCAL_WRITE)
def track_revive(project: str) -> str:
    """Brings a retired project back exactly as it was before track_retire."""
    return settle(lambda: rules.revive(store, project))


@server.tool(annotations=LOCAL_WRITE)
def track_rename_project(name: str, new_name: str) -> str:
    """Renames a project with its notes, only when the user asked."""
    return settle(lambda: rules.rename_project(store, name, new_name))


@server.tool(annotations=DESTRUCTIVE)
async def track_delete_project(ctx: Context, name: str) -> str:
    """Deletes a whole project with its notes, only when the user asked; its
    events keep it. The user approves it first, in the client."""
    if not name:
        raise TrackError("name the project to delete")

    def preview(p: Plan) -> str:
        count = len(p.rows)
        return (
            f"{p.name}: delete the whole project with {count} "
            f"ticket{'s' if count != 1 else ''} and its notes?"
        )

    return await approve_then(
        ctx, name, preview, lambda p: rules.delete_project(store, p.name)
    )


mcp_remote.register(server, store)
nordhealth_mcp.register(server, store)


def main() -> None:
    backup.daily(store)
    server.run()
