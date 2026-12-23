"""MCP tools for remote items (tickets, MRs, PRs), sync and code review.

Reads never fetch: they answer from the cache and, when the last sync is
older than five minutes, start one in the background. track_sync starts
one and returns at once; track_refresh is the only inline fetch.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from . import actions, config, graves, links, messages, reviews, show, sync, tree
from . import remote as rem
from . import state as states
from .live import now_lines
from .store import Store

READ_ONLY = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, openWorldHint=False
)
LOCAL_WRITE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, openWorldHint=False
)
FETCH = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)
INSTRUCTIONS = (
    " Tickets and change requests (GitLab MRs, GitHub PRs, Linear issues) "
    "are a read-only cache of their remotes, kept by a background sync: "
    "track_now lists what waits on whom across plans and remotes, "
    "track_items and track_item read the cache with each item's state (user "
    "the user's move, with a reason; other someone else's; agent "
    "a machine's or an agent's; none not the user's). Reads never fetch; track_sync starts a "
    "sync and returns at once, track_refresh fetches one item now. Link an "
    "MR to its ticket with track_link when the keys don't; bury an item "
    "the user does not want to see until it changes remotely. Nothing here "
    "writes to a remote: track_actions lists what can be actioned (merge, "
    "retry, hand to an agent), and only the user runs those. Answer the user's git review comments with "
    "track_review_reply (never resolve them; the user does)."
)


def light(store: Store, cfg: config.Config, row: Any) -> dict[str, Any]:
    data = show.as_dict(store, cfg, row)
    remote = data.pop("remote")
    keep = (
        "url",
        "pipeline",
        "approvals",
        "approved",
        "threads_on_me",
        "threads_open",
        "merge_queued",
        "conflicts",
        "source_branch",
        "status",
        "assignee",
        "group",
    )
    data.update({k: remote[k] for k in keep if k in remote})
    return data


def register(server: FastMCP, store: Store) -> None:
    def cfg() -> config.Config:
        return config.load()

    def warm() -> None:
        """Starts a sync when the cache is old; never waits on it."""
        try:
            sync.kick(store, cfg(), force=False)
        except OSError:
            pass

    @server.tool(annotations=READ_ONLY)
    def track_now(
        identity: str | None = None,
        everything: bool = False,
        project: str | None = None,
    ) -> str:
        """What waits on whom, most pressing first: the user's red items
        (everything=True adds blue and yellow, buried items and MRs the user
        approved as a reviewer), local plans and remote tickets and MRs
        alike, one line each with its mark and age. project keeps only one
        project's tab (its plan and the remote items routed to it), as
        `track NAME` does."""
        warm()
        lines = now_lines(store, cfg(), identity, everything, project or None)
        out = [
            f"{ln.glyph} {ln.who:5} {ln.place}  {ln.text}  {ln.age}".rstrip()
            for ln in lines
            if everything or ln.counted
        ]
        return "\n".join(out) or "nothing waits on the user"

    @server.tool(annotations=READ_ONLY)
    def track_actions(id: str | None = None, identity: str | None = None) -> str:
        """What can be actioned: one item's recommended actions (id is
        project/ticket or a remote key), or those of every red or todo row
        of NOW. Each names its executor (open, run, dispatch, draft) and
        why it can't run here. Only a list: the user runs one from the
        live view (a, A), or you do the work yourself."""
        config_ = cfg()
        if id:
            row = rem.resolve_item(store, id)
            state = actions.state_of(store, config_, row)
            found = [(state, messages.where(row), row)]
        else:
            found = [
                (
                    n.state,
                    n.label or n.ticket,
                    messages.item_for(store, n.project, n.ticket),
                )
                for g in tree.groups(store, config_, identity)
                for n in g.nodes
                if n.state.own and (n.state.counted or n.state.word == "todo")
            ]
        out = []
        for state, where, row in found:
            choices = actions.of_item(store, config_, row, state)
            if not id and all(c.verb == "browse" for c in choices):
                continue
            head = f"{state.glyph(config_.identity(row['identity']))} {where}"
            out.append(f"{head}  {state.why}".rstrip())
            out += [f"  {at}. {c.line()}" for at, c in enumerate(choices, 1)]
            if not choices:
                out.append("  nothing to do from here")
        return "\n".join(out) or "nothing to action"

    @server.tool(annotations=READ_ONLY)
    def track_items(
        identity: str | None = None,
        kind: Literal["ticket", "mr"] | None = None,
        state: Literal["todo", "hold", "agent", "user", "other", "done", "none"]
        | None = None,
        query: str = "",
        buried: bool = False,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Cached remote tickets and MRs with their state and links, without
        the done ones unless state="done". query matches keys and titles.
        Buried items only with buried=True."""
        warm()
        config_ = cfg()
        found = []
        for row, b, _, _ in states.remote_states(store, config_, identity):
            if kind and row["kind"] != kind:
                continue
            if state and b.word != state:
                continue
            if not state and b.word == "done":
                continue
            text = f"{row['ext_key']} {rem.label(row)} {row['title']}".casefold()
            if query and query.casefold() not in text:
                continue
            if rem.burial(store, row["id"]) is not None and not buried:
                continue
            found.append(light(store, config_, row))
        return {
            "items": found[: max(1, min(limit, 200))],
            "total": len(found),
            "sync": sync.status(store, config_, identity),
        }

    @server.tool(annotations=READ_ONLY)
    def track_item(key: str) -> dict[str, Any]:
        """One remote item by key (ENT-4391, group/repo!12, repo!12, !12,
        owner/repo#5, mr:PROJECT:IID or its URL): the cached state, whose move,
        links and its last events (sync observations, nudges, tasks, notes,
        burying)."""
        warm()
        config_ = cfg()
        row = rem.need(store, key)
        data = show.as_dict(store, config_, row)
        data["events"] = [
            {
                "at": e["at"],
                "kind": e["kind"],
                "actor": e["actor"],
                **json.loads(e["payload"]),
            }
            for e in store.events.latest(row["id"], 30)
        ]
        return data

    @server.tool(annotations=FETCH)
    def track_sync(
        identity: str | None = None, connector: str | None = None
    ) -> dict[str, Any]:
        """Starts a background sync of the remotes and returns at once:
        {started | already_running, last_ok, errors}. It reads remotes only."""
        config_ = cfg()
        said = sync.kick(store, config_, identity, connector)
        said["errors"] = sync.status(store, config_, identity)["errors"]
        return said

    @server.tool(annotations=FETCH)
    def track_refresh(key: str) -> dict[str, Any]:
        """Fetches one item from its remote now (ten seconds at most) and
        returns it as track_item does; also how to start tracking one no
        discovery finds (a teammate's MR, by URL)."""
        config_ = cfg()
        done = sync.refresh(store, config_, key)
        return {
            **show.as_dict(store, config_, store.item(done["item"])),
            "what": done["what"],
        }

    @server.tool(annotations=LOCAL_WRITE)
    def track_link(a: str, b: str, title: str = "", remove: bool = False) -> str:
        """Links item a (a remote key, or a local ticket as project/ticket)
        with b: another item, or any URL (a PR, a GitHub issue, a CI run, a
        doc), shown by title in the item's links; the user's o opens it.
        remove=True unlinks them for good, whatever the keys in branch or
        title say."""
        if remove:
            return rem.unlink(store, a, b)
        if title and links.is_url(b):
            return links.attach(store, a, b, title)
        return rem.link(store, a, b)

    @server.tool(annotations=LOCAL_WRITE)
    def track_bury(key: str, reason: str = "") -> str:
        """Hides a remote item the user does not want to see until something
        about it changes remotely (status, a new commit, a thread, an
        approval, the pipeline); then it comes back by itself. A week
        buried, it sinks (no view shows it; track_dig finds it); after 45
        days it is deleted for good."""
        return rem.bury(store, key, reason)

    @server.tool(annotations=LOCAL_WRITE)
    def track_unbury(key: str) -> str:
        """Shows a buried item again, a sunk one too (digs it up)."""
        return rem.unbury(store, key)

    @server.tool(annotations=READ_ONLY)
    def track_dig() -> str:
        """The items whose bury has sunk (buried over a week: no view shows
        them, buried items shown or not), with when each was buried; until
        45 days, when they are deleted for good, track_unbury digs one up."""
        return graves.dig_list(store)

    @server.tool(annotations=READ_ONLY)
    def track_review_threads(
        repo: str | None = None, include_resolved: bool = False
    ) -> list[dict[str, Any]]:
        """git review's code threads (the user's comments on commits, kept
        by track) with their replies; repo is the repository's folder."""
        return reviews.code_threads(store, repo, None if include_resolved else "open")

    @server.tool(annotations=LOCAL_WRITE)
    def track_review_reply(
        ref: str, text: str, repo: str | None = None
    ) -> dict[str, Any]:
        """Replies to a git review thread (ref: its record id, or a reply's)
        as the agent, e.g. with the fix's commit, or to a message the user
        landed on an item (ref m12, from the prompt's "message on ...").
        Local: nothing goes to a forge. Never resolves the thread; the user
        does."""
        return reviews.reply(store, ref, text, repo)
