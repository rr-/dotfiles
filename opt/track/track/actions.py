"""Recommended actions: the verbs an item's state implies (state.ACTIONS,
plus what its rules add), whether each can run here, and running one.

open actions are the live view's own keys (R, ?, o), so the view runs
them. run sends one forge command through the item's connector, only
with access = "write". dispatch and draft land a message on the item for
its project's owner: the item turns agent·reply and the bus wakes the
owner's idle session. Agents only list them (track_actions); the user
runs them from the live view, each after a y.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import connectors, messages, reviews, rules, sessions
from . import remote as rem
from . import state as states
from .config import Config
from .model import TrackError, Word
from .store import Store


@dataclass(frozen=True)
class Choice:
    """One action on one item, and why it can't run here ("" when it can)."""

    action: states.Action
    item: int
    unavailable: str = ""
    arg: str = ""  # run: what the method needs besides the item (a reviewer)

    @property
    def verb(self) -> str:
        return self.action.verb

    @property
    def ready(self) -> bool:
        return not self.unavailable

    def line(self) -> str:
        """merge: merge it (run), or why it can't."""
        arg = f" @{self.arg}" if self.arg else ""
        said = f"{self.verb}{arg}: {self.action.what} ({self.action.executor})"
        return said + (
            f" — unavailable: {self.unavailable}" if self.unavailable else ""
        )


def state_of(store: Store, cfg: Config, row: sqlite3.Row) -> states.State:
    """The item's state, as NOW resolves it."""
    if rem.is_remote(row):
        return states.of_row(store, cfg, row)
    project, leaves = states.project_states(store, row["project"])
    if row["kind"] == "project":
        return project
    return next((t.state for t in leaves if t.slug == row["slug"]), states.State(""))


def owner_of(store: Store, row: sqlite3.Row) -> str:
    """The agent that owns the item's project (a remote item's linked
    tickets' project), "" for none."""
    for name in messages.item_projects(store, row):
        try:
            if owner := store.owner(name):
                return owner
        except TrackError:
            continue
    return ""


def presence(store: Store, agent: str) -> str:
    """working, idle, or "" when the agent has no live session."""
    found = ""
    for row in store.db.execute(
        "SELECT * FROM sessions WHERE agent = ? AND status != 'ended'", (agent,)
    ):
        if sessions.alive(row):
            if row["status"] == "working":
                return "working"
            found = "idle"
    return found


def url_of(row: sqlite3.Row) -> str:
    return str(rem.remote_of(row).get("url") or "") if rem.is_remote(row) else ""


def reviewable(store: Store, item: int) -> bool:
    """A local item has a range to review: a review handoff or a branch."""
    if reviews.last_review_handoff(store, item):
        return True
    return (
        store.db.execute(
            "SELECT 1 FROM links WHERE item = ? AND via = 'branch'", (item,)
        ).fetchone()
        is not None
    )


def can_run(cfg: Config, row: sqlite3.Row, method: str) -> str:
    """Why a run action can't go through the item's connector; "" when it can."""
    if not rem.is_remote(row):
        return "not a forge item"
    connector = cfg.connectors.get(row["source"])
    if connector is None:
        return f"no connector {row['source']}"
    if connector.access != "write":
        return f"{connector.name} has {connector.access} access, not write"
    try:
        adapter = connectors.adapter_class(connector.kind)
    except TrackError as error:
        return str(error)
    if not callable(getattr(adapter, method, None)):
        return f"{connector.kind} can't {method.replace('_', ' ')}"
    return ""


def choose(
    store: Store, cfg: Config, row: sqlite3.Row, action: states.Action
) -> Choice | None:
    """The action on this item, or None when it does not apply at all."""
    item = row["id"]
    if action.executor == "open":
        if action.how == "R" and rem.is_remote(row):
            # A forge's review happens on the forge.
            action = states.Action(action.verb, "open", "open it to review", "o")
        if action.how == "o" and not url_of(row):
            return None
        if action.how == "R" and not reviewable(store, item):
            return Choice(action, item, "no range or branch to review")
        return Choice(action, item)
    if action.executor == "run":
        method = action.how.partition(":")[0]
        why = can_run(cfg, row, method)
        arg = action.how.partition(":")[2]
        if method == "add_reviewer" and not why:
            plugin = rules.for_identity(cfg, row["identity"])
            suggest = getattr(plugin, "suggest_reviewers", None)
            found = suggest(store, row) if suggest else []
            arg = found[0] if found else ""
            why = "" if arg else "no reviewer to suggest"
        return Choice(action, item, why, arg)
    if action.verb == "implement":
        # Only a ticket nobody works on, while its owner is free.
        owner = owner_of(store, row)
        if not owner or presence(store, owner) == "working":
            return None
    return Choice(action, item)


def of_item(
    store: Store, cfg: Config, row: sqlite3.Row, state: states.State | None = None
) -> list[Choice]:
    """The item's actions, the one to take first first; those that can't
    run here stay, saying why."""
    state = state if state is not None else state_of(store, cfg, row)
    wanted = list(states.actions_of(state))
    plugin = rules.for_identity(cfg, row["identity"])
    extra = getattr(plugin, "actions", None)
    if extra is not None:
        wanted += [a for a in extra(row, state) if a not in wanted]
    if rem.is_remote(row) and state.own:
        wanted.append(states.BROWSE)
    found = [choose(store, cfg, row, action) for action in wanted]
    out: list[Choice] = []
    for choice in found:
        if choice is not None and choice.action not in [c.action for c in out]:
            out.append(choice)
    return out


def top(store: Store, cfg: Config, project: str, ticket: str, state: Any) -> str:
    """The verb a row shows: its first action that can run; browsing,
    always there, is never shown."""
    if not states.actions_of(state) and not (state.counted or state.word == Word.TODO):
        return ""
    try:
        row = messages.item_for(store, project, ticket)
    except TrackError:
        return ""
    for choice in of_item(store, cfg, row, state):
        if choice.ready and choice.action != states.BROWSE:
            return choice.verb
    return ""


def message_for(row: sqlite3.Row, action: states.Action) -> str:
    remote = rem.remote_of(row) if rem.is_remote(row) else {}
    url = url_of(row)
    return action.how.format(
        where=messages.where(row),
        title=row["title"],
        url=f" {url}" if url else "",
        target=remote.get("target_branch") or "its target branch",
    )


def dispatch(store: Store, row: sqlite3.Row, action: states.Action) -> str:
    """Lands the action's message on the item for its owner; says whom it
    wakes, or that the owner has no session to wake."""
    ref = messages.post(store, row["id"], message_for(row, action))
    where = messages.where(row)
    owner = owner_of(store, row)
    if not owner:
        said = f"{ref} on {where} waits for an agent in its repository"
    elif presence(store, owner):
        said = f"{ref} on {where} for {owner}"
    else:
        said = f"{ref} on {where} for {owner} · {owner}: no session"
    if action.executor == "draft":
        said += "; posting the draft: not yet"
    return said


Factory = Callable[[Any], Any]


def run(
    store: Store, cfg: Config, choice: Choice, adapter: Factory | None = None
) -> str:
    """Does a dispatch, draft or run action; open ones are the view's keys.
    adapter(connector) makes the forge adapter (tests hand a fake)."""
    row = store.item(choice.item)
    if row is None:
        raise TrackError("the item is gone")
    if not choice.ready:
        raise TrackError(f"{choice.verb}: {choice.unavailable}")
    action = choice.action
    if action.executor in ("dispatch", "draft"):
        return dispatch(store, row, action)
    if action.executor != "run":
        raise TrackError(f"{choice.verb} is opened in the live view")
    method = action.how.partition(":")[0]
    if why := can_run(cfg, row, method):
        raise TrackError(f"{choice.verb}: {why}")
    connector = cfg.connectors[row["source"]]
    forge = (adapter or connectors.adapter)(connector)
    said = getattr(forge, method)(row["ext_key"], rem.remote_of(row), choice.arg)
    with store.atomic():
        store.event(
            row["id"], "action", {"verb": choice.verb, "arg": choice.arg, "said": said}
        )
    return f"{messages.where(row)}: {said}"
