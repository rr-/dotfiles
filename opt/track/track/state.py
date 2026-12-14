"""Whose move it is: one item's state, worked out here and stored by the
write that changes it (derive.py).

Every item resolves to one of seven words (model.Word) with a reason from
a closed list and a line for people. Local tickets start from their claim
(the word, reason and why track_set, track_handoff or a key stored) and
add what is known on top: an open decision is the user's question, a
message or a reply waiting on an agent is the agent's, linked pull
requests merged or merging say done or merging. Remote items derive it
from the forge's facts and their events, by the user's relation to them
(author, assignee, reviewer, mentioned, or only linked).

An item with no state of its own (a project, a plan's group, a remote
ticket with open work under it) shows the roll-up of its children: a
hollow ⭕ when something below is the user's, else the most pressing live
child's dot. It is never counted; the count is the items whose own state
is the user's, so every tally can be checked by eye.

GLYPH, rank, rollup and tally are the one table and order every view
uses: NOW, the project view, the tallies, text, show and the MCP tools.
"""

from __future__ import annotations

import datetime
import json
import re
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any

from . import messages, rules
from . import remote as rem
from .config import Config, Identity
from .decisions import Decision
from .model import Word
from .store import DEFAULT_HEADER, DERIVED_UPTO, STATE_COLUMNS, Store

GLYPH = {
    Word.TODO: "⚪",
    Word.HOLD: "⏸",
    Word.AGENT: "🔵",
    Word.USER: "🔴",
    Word.OTHER: "🟡",
    Word.DONE: "🟢",
    Word.NONE: "➖",
}
# The mark beside a red dot, by reason; any other reason of the user's is !.
MARKS = {"ask": "❓", "read": "↩", "reply": "↩", "ci": "✗", "merge": "⇥"}
REVIEW = "review"  # drawn alone, as the identity's glyph: 👁, 💋 in private
REVIEWED = "reviewed"  # approved, nothing on the user: shown only with the buried
MERGING = "🔀"  # agent·merging, drawn alone
HOLLOW = "⭕"  # a roll-up with something of the user's below
# Most pressing first: the words, and the user's reasons among themselves.
ORDER = {w: i for i, w in enumerate(("user", "agent", "other", "todo", "hold"))}
ORDER.update(done=5, none=6)
FIRST = ("ask", "review", "read", "reply", "ci", "merge")
LIVE = (Word.USER, Word.AGENT, Word.OTHER)


@dataclass(frozen=True)
class State:
    word: str
    reason: str = ""
    why: str = ""
    since: str = ""  # when it last moved, ISO
    own: bool = True  # False: a roll-up of its children, never counted

    def glyph(self, identity: Identity | None = None) -> str:
        if not self.own:
            return HOLLOW if self.word == Word.USER else GLYPH[Word(self.word)]
        if self.word == Word.USER:
            if self.reason == REVIEW:
                return identity.glyph(REVIEW) if identity else "👁"
            return GLYPH[Word.USER] + MARKS.get(self.reason, "!")
        if self.merging:
            return MERGING
        return GLYPH[Word(self.word)]

    def rank(self) -> tuple[int, int, str]:
        mark = FIRST.index(self.reason) if self.reason in FIRST else len(FIRST)
        return ORDER[self.word], mark if self.word == Word.USER else 0, self.since

    @property
    def live(self) -> bool:
        return self.word in LIVE

    @property
    def counted(self) -> bool:
        return self.own and self.word == Word.USER

    @property
    def replied(self) -> bool:
        """An agent's code review reply waits for the user to read."""
        return self.word == Word.USER and self.reason == "read"

    @property
    def review(self) -> bool:
        return self.counted and self.reason == REVIEW

    @property
    def merging(self) -> bool:
        return self.own and self.word == Word.AGENT and self.reason == "merging"

    @property
    def reviewed(self) -> bool:
        """The user only reviews it and approved it: hidden like a buried
        item, back once the approval goes or something is on the user."""
        return self.own and self.word == Word.OTHER and self.reason == REVIEWED


def rollup(children: Iterable[State], since: str = "") -> State:
    """A parent with no state of its own: its most pressing live child's word
    (the user's first, ties to the older), hollow, never counted."""
    live = [c for c in children if c.word in ORDER and ORDER[c.word] <= ORDER["hold"]]
    if not live:
        done = [c for c in children if c.word == Word.DONE]
        word = Word.DONE if done else Word.NONE
        return State(word, since=since, own=False)
    first = min(live, key=lambda c: (ORDER[c.word], c.since))
    return State(first.word, first.reason, first.why, first.since, own=False)


def tally(states: Iterable[State]) -> str:
    """🔴3 👁2 🔀1: the user's items but reviews, reviews, merges in flight.
    The first two make the count; merging is not the user's to act on."""
    found = list(states)
    red = sum(s.counted and not s.review for s in found)
    eye = sum(s.review for s in found)
    merging = sum(s.merging for s in found)
    parts = [("🔴", red), ("👁", eye), (MERGING, merging)]
    return " ".join(f"{mark}{n}" for mark, n in parts if n)


# Local tickets


def resolve(
    claim: str,
    reason: str = "",
    why: str = "",
    since: str = "",
    decisions: tuple[Decision, ...] = (),
    thread: dict[str, Any] | None = None,
    mrs: tuple[dict[str, Any], ...] = (),
    unread: tuple[int, str] | None = None,
) -> State:
    """A local item's state: an open question to the user, a thread waiting
    on an agent, its pull requests merged or merging, else its claim.

    claim is the stored word ("" for a project, which has none); decisions
    are the open ones about it; thread is the user's message waiting on an
    agent; mrs are the linked change requests' remote state; unread
    counts the agent's code review replies the user has not seen, which
    make it the user's to read whatever the agent claims.
    """
    asking = [d for d in decisions if d.status == "open" and d.active]
    if asking:
        first = min(asking, key=lambda d: d.number)
        when = first.thread[-1].created if first.thread else first.created
        return State(Word.USER, "ask", f"{first.id}: {first.question}", when)
    if unread is not None and claim not in (Word.DONE, Word.NONE):
        count, at = unread
        said = "a review reply" if count == 1 else f"{count} review replies"
        if claim == Word.USER and reason == REVIEW:
            # A handoff for review outranks replies on its older threads:
            # showing only "read" hid that the work was ready.
            ready = why or "ready for your review"
            return State(Word.USER, REVIEW, f"{ready}, and {said} to read", since)
        return State(Word.USER, "read", f"{said} to read in git review", at)
    if thread is not None:
        at = thread["messages"][-1]["created"]
        return State(Word.AGENT, "reply", "your message waits on an agent", at)
    replying = [d for d in decisions if d.status == "open" and not d.active]
    if replying and claim not in (Word.DONE, Word.NONE):
        return State(Word.AGENT, "reply", f"{replying[0].id}: your reply waits", since)
    if mrs and claim in LIVE and not (claim == Word.USER and reason == REVIEW):
        # A merge never counts as done here: sync's remote.landed stores
        # done once all the ticket's work is in, so the word and dot agree.
        # A handoff for review outranks it: a rewritten branch needs the
        # user's eyes again, whatever auto-merge waits for. Auto-merge on
        # red checks or a conflict merges nothing, so it is not merging.
        if any(merging(m) for m in mrs):
            return State(Word.AGENT, "merging", "merge queued", since)
    if not claim:
        return State(Word.DONE, since=since, own=False)
    word = Word.parse(claim)
    if word == Word.USER and reason == REVIEW and not why:
        why = "ready for your review"
    return State(word, reason, why, since)


def merging(mr: dict[str, Any]) -> bool:
    """An open change request queued to merge that can: not on a failed
    pipeline or a conflict, which auto-merge waits behind for good."""
    return (
        bool(mr.get("merge_queued"))
        and mr.get("state") == "open"
        and mr.get("pipeline") != "failed"
        and not mr.get("conflicts")
    )


# Remote items

IN_FLIGHT = (
    "running",
    "pending",
    "created",
    "preparing",
    "waiting_for_resource",
    "scheduled",
)
UNSTARTED = ("backlog", "unstarted", "triage", "unsynced")


def mr_done(state: str) -> bool:
    return state in ("merged", "closed")


def ticket_done(remote: dict[str, Any]) -> bool:
    status = str(remote.get("status") or "").lower()
    return remote.get("status_type") in rem.DONE_TYPES or "passed" in status


def handles(names: list[str]) -> str:
    return ", ".join(f"@{n}" for n in names)


def waiting(nudges: dict[str, str]) -> State:
    who = sorted(nudges, key=lambda n: nudges[n])
    why = f"waiting on {handles(who)}, nudged"
    return State(Word.OTHER, "nudge", why, nudges[who[0]])


def messaged(found: State, thread: dict[str, Any] | None) -> State:
    """Its state, or the agent's while the user's message on it waits."""
    if thread is None:
        return found
    since = thread["messages"][-1]["created"]
    return State(Word.AGENT, "reply", "your message waits on an agent", since)


# GitLab project and group access-token bots, GitHub apps.
BOT = re.compile(r"^(project|group)_\d+_bot|\[bot\]$|^app/", re.IGNORECASE)


def human_approvals(remote: dict[str, Any]) -> list[str]:
    """Who approved it, less the user and bots: the floor track sets on top
    of the forge's own rules, which may require no approval at all."""
    me = remote.get("me") or ""
    bots = set(remote.get("bots") or [])
    return [
        name
        for name in remote.get("approved_by") or []
        if name and name != me and name not in bots and not BOT.search(name)
    ]


def relation(remote: dict[str, Any]) -> str:
    """The user's part in a change request: author > assignee > reviewer >
    mentioned; found only through a link to a ticket, linked."""
    roles = remote.get("role") or []
    for role in ("author", "assignee", "reviewer", "mentioned"):
        if role in roles:
            return role
    me = remote.get("me") or ""
    if not me or remote.get("author") == me:
        return "author"  # without the user's name, as it always read
    if int(remote.get("threads_on_me") or 0) or me in (remote.get("mentioned") or []):
        return "mentioned"
    return "linked"


def resolve_mr(
    remote: dict[str, Any], state: str, events: list[dict], since: str = ""
) -> State:
    """A change request's state from the forge's facts and its events."""
    if mr_done(state):
        return State(Word.DONE, state, state, since)
    if started := rem.addressing(events):
        return State(Word.AGENT, "work", "an agent is on it", started)
    part = relation(remote)
    on_me = int(remote.get("threads_on_me") or 0)
    author = remote.get("author") or "someone"
    if part == "linked" or (part == "mentioned" and not on_me):
        return State(Word.NONE, "linked", f"@{author}'s, not yours", since)
    if part == "mentioned":
        return State(Word.USER, "reply", f"@{author} answered you", since)
    me = remote.get("me") or ""
    if part == "reviewer":
        if on_me:
            return State(Word.USER, "reply", f"@{author} answered you", since)
        if me and me in (remote.get("approved_by") or []):
            if me in (remote.get("requested") or []):
                why = f"@{author} asks for your review again"
                return State(Word.USER, REVIEW, why, since)
            why = f"you approved; @{author}'s move"
            if me in (remote.get("mentioned") or []):
                return State(Word.OTHER, "author", why, since)
            return State(Word.OTHER, REVIEWED, why, since)
        if state == "draft":
            return State(Word.OTHER, "draft", f"@{author}'s draft", since)
        return State(Word.USER, REVIEW, f"@{author} asks for your review", since)
    pipeline = str(remote.get("pipeline") or "")
    if on_me:
        many = "s wait" if on_me > 1 else " waits"
        return State(Word.USER, "reply", f"{on_me} thread{many} on your reply", since)
    if remote.get("changes_requested"):
        return State(Word.USER, "reply", "changes requested", since)
    if pipeline == "failed":
        return State(Word.USER, "ci", "pipeline failed", since)
    if remote.get("conflicts"):
        return State(Word.USER, "conflict", "merge conflicts", since)
    if remote.get("merge_queued"):
        why = "auto-merge" + (
            f" · pipeline {pipeline}" if pipeline in IN_FLIGHT else ""
        )
        return State(Word.AGENT, "merging", why, since)
    if pipeline in IN_FLIGHT:
        return State(Word.AGENT, "ci", f"pipeline {pipeline}", since)
    if (
        state == "open"
        and remote.get("approved")
        and human_approvals(remote)
        and pipeline in ("success", "")
    ):
        return State(Word.USER, "merge", "approved, green: merge", since)
    if remote.get("can_merge") is False and state == "open":
        return State(Word.OTHER, "maintainers", "waiting on the maintainers", since)
    # As dashgpt had it: someone asked is someone else's move, until they
    # answer (nudge_cleared), whatever task is open.
    if nudges := rem.open_nudges(events):
        return waiting(nudges)
    if tasks := rem.open_tasks(events):
        first = next(iter(tasks.values()))
        return State(Word.USER, "task", first.get("summary") or "a task", first["at"])
    if state == "draft":
        return State(Word.USER, "draft", "draft", since)
    if pipeline == "manual":
        return State(Word.USER, "manual", "a manual job waits", since)
    reviewers = [r for r in remote.get("reviewers") or [] if r != me]
    if reviewers:
        why = f"waiting on {handles(reviewers)} to review"
        return State(Word.OTHER, "review", why, since)
    return State(Word.USER, "reviewer", "no reviewer yet: ask someone", since)


def resolve_ticket(
    remote: dict[str, Any],
    state: str,
    events: list[dict],
    children: list[State],
    since: str = "",
) -> State:
    """A remote ticket's state; with open work of the user's under it (its
    change requests not merely linked), their roll-up."""
    if ticket_done(remote):
        return State(Word.DONE, "", state, since)
    if remote.get("status_type") == "unsynced":
        return State(Word.TODO, "", "not synced yet", since)
    if started := rem.addressing(events):
        return State(Word.AGENT, "work", "an agent is on it", started)
    if tasks := rem.open_tasks(events):
        first = next(iter(tasks.values()))
        return State(Word.USER, "task", first.get("summary") or "a task", first["at"])
    if nudges := rem.open_nudges(events):
        return waiting(nudges)
    if children:
        return rollup(children, since)
    if not remote.get("mine", True):
        who = remote.get("assignee")
        return State(Word.OTHER, "work", f"with {who}" if who else "unassigned", since)
    if remote.get("status_type") in UNSTARTED:
        return State(Word.TODO, "", state, since)
    return State(Word.USER, "work", f"{state}: yours", since)


def remote_since(row: sqlite3.Row, events: list[dict]) -> str:
    """When its state last moved, as far as track saw it."""
    times = [rem.local_time(str(rem.remote_of(row).get("updated") or ""))]
    times += [e["at"] for e in events if e["kind"] not in ("bury", "unbury")]
    return max(times)


def remote_states(
    store: Store,
    cfg: Config,
    identity: str | None = None,
    links: rem.Graph | None = None,
) -> list[tuple[sqlite3.Row, State, bool, str]]:
    """(row, state, shown in NOW, where) of every remote item; a ticket
    with open change requests of the user's is shown through them. Kept
    while the database stays as it was, for the links it keeps too."""
    graph = rem.graph(store)
    if links is not None and links is not graph:
        return find_remote_states(store, cfg, identity, links)
    return with_config(
        store,
        cfg,
        ("remote_states", identity),
        lambda: find_remote_states(store, cfg, identity, graph),
    )


def with_config[T](store: Store, cfg: Config, key: Any, compute: Callable[[], T]) -> T:
    """store.memo for what cfg shapes too: kept per config object. cfg
    rides along in the kept value, as an id is reused only once freed."""
    kept, found = store.memo((key, id(cfg)), lambda: (cfg, compute()))
    return found if kept is cfg else compute()


def find_remote_states(
    store: Store, cfg: Config, identity: str | None, links: rem.Graph
) -> list[tuple[sqlite3.Row, State, bool, str]]:
    """As stored at each item's last write (derive.py); worked out here
    only when the store holds none for this config."""
    found = rem.rows(store, identity)
    stored = store.items.states() if derived_for(store, cfg) else {}
    if not all(r["id"] in stored for r in found):
        worked = work_out_remote(store, cfg, None, links)
        return [(r, *worked[r["id"]]) for r in ordered_remote(found)]
    out = []
    for row in ordered_remote(found):
        state, shown, where = decode_remote(stored[row["id"]])
        out.append((row, state, shown, where))
    return out


def ordered_remote(rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """Tickets first, then change requests; each by id."""
    return [r for r in rows if r["kind"] == "ticket"] + [
        r for r in rows if r["kind"] == "mr"
    ]


DERIVED_CONFIG = "derived_config"  # meta: the rules the stored states follow


# What derive.py stores, by version: a change to it works everything out
# again, as a change to the config's rules does.
DERIVED = 2


def fingerprint(cfg: Config) -> str:
    """What stored states and placements depend on besides the data: what
    derive.py stores, each identity's rules, and which project claims and
    nests what."""
    rules = sorted((name, i.rules) for name, i in cfg.identities.items())
    projects = sorted(
        (rule.name, rule.identity, repr(rule.match), rule.under)
        for rule in cfg.projects.values()
    )
    return json.dumps([DERIVED, rules, cfg.identity("").rules, projects])


def derived_for(store: Store, cfg: Config, upto: int | None = None) -> bool:
    """The stored states were worked out under cfg's rules, and every
    write up to event upto (the newest when None) followed."""
    if store.sync.meta(DERIVED_CONFIG) != fingerprint(cfg):
        return False
    newest = store.events.last_id() if upto is None else upto
    return store.sync.meta(DERIVED_UPTO) == str(newest)


def stored(store: Store, cfg: Config) -> bool:
    """The store holds every live item's state, place and burial, worked
    out under cfg's rules: a look reads them instead of working them out."""
    if store.pending():
        return False
    return store.memo(
        ("stored", fingerprint(cfg)),
        lambda: derived_for(store, cfg) and store.items.whole(),
    )


def encode(state: State, shown: bool | None = None, where: str = "") -> tuple:
    """A state as the store keeps it (store.STATE_COLUMNS); shown and
    where only for remote items."""
    return (
        str(state.word),
        state.reason,
        state.why,
        state.since,
        int(state.own),
        None if shown is None else int(shown),
        None if shown is None else where,
    )


def decode(found: tuple) -> State:
    word, reason, why, since, own = found[:5]
    return State(word, reason, why, since, bool(own))


def decode_remote(found: tuple) -> tuple[State, bool, str]:
    return decode(found), bool(found[5]), str(found[6] or "")


def work_out_remote(
    store: Store, cfg: Config, ids: set[int] | None, links: rem.Graph
) -> dict[int, tuple[State, bool, str]]:
    """(state, shown in NOW, where) of the remote items ids name, every
    one's when None. An item's state follows from its own row, events and
    messages and its linked items' rows: those are read alongside."""
    if ids is None:
        found = rem.rows(store)
        targets = {r["id"] for r in found}
    else:
        near = ids | {o for i in ids for o in links.of(i)}
        found = [
            r
            for r in store.items.by_ids(near)
            if rem.is_remote(r) and r["deleted"] is None
        ]
        targets = ids
    events = rem.history(store, [r["id"] for r in found])
    waits = messages.find_waiting(
        store, None if ids is None else [r["id"] for r in found]
    )
    by_id = {r["id"]: r for r in found}
    states: dict[int, State] = {}
    out: dict[int, tuple[State, bool, str]] = {}

    def adjust(row: sqlite3.Row, state: State) -> State:
        plugin = rules.for_identity(cfg, row["identity"])
        if plugin is not None and hasattr(plugin, "adjust"):
            return plugin.adjust(row, rem.remote_of(row), state)
        return state

    for row in found:
        if row["kind"] != "mr":
            continue
        mine = events.get(row["id"], [])
        state = resolve_mr(rem.remote_of(row), row["state"], mine)
        state = replace(state, since=state.since or remote_since(row, mine))
        states[row["id"]] = messaged(adjust(row, state), waits.get(row["id"]))
    for row in found:
        if row["kind"] != "ticket" or row["id"] not in targets:
            continue
        mine = events.get(row["id"], [])
        children = [
            states[o]
            for o in links.of(row["id"])
            if o in states
            and not mr_done(by_id[o]["state"])
            and states[o].word != Word.NONE
        ]
        state = resolve_ticket(
            rem.remote_of(row), row["state"], mine, children, remote_since(row, mine)
        )
        state = messaged(adjust(row, state), waits.get(row["id"]))
        states[row["id"]] = state
        if row["id"] in targets:
            out[row["id"]] = (state, state.own, rem.label(row))
    for row in found:
        if row["kind"] != "mr" or row["id"] not in targets:
            continue
        tickets = [
            by_id[o]["ext_key"]
            for o in sorted(links.of(row["id"]))
            if o in by_id and by_id[o]["kind"] == "ticket"
        ]
        where = " ".join([*tickets[:1], rem.label(row)])
        out[row["id"]] = (states[row["id"]], True, where)
    return out


def of_row(store: Store, cfg: Config, row: sqlite3.Row) -> State:
    """One remote item's state."""
    for found, state, _, _ in remote_states(store, cfg, row["identity"]):
        if found["id"] == row["id"]:
            return state
    return State(Word.NONE)


# Local plans


def moved_at(store: Store, project: str) -> dict[int, str]:
    """When each item's state last moved: its newest claim event or add."""
    return store.memo(("moved_at", project), lambda: find_moved_at(store, project))


def find_moved_at(store: Store, project: str) -> dict[int, str]:
    return store.events.moved_at(project)


def linked_mrs(store: Store, links: rem.Graph, item: int) -> tuple[dict[str, Any], ...]:
    found = []
    for other in links.of(item):
        row = store.item(other)
        if row is not None and row["kind"] == "mr" and row["deleted"] is None:
            found.append({**rem.remote_of(row), "state": row["state"]})
    return tuple(found)


@dataclass(frozen=True)
class Leaf:
    """A local plan's ticket and its state; a group's is its leaves' roll-up."""

    slug: str
    title: str
    claim: str  # the stored word
    state: State
    item: int  # its items row, 0 when it has none yet
    leaf: bool = True


def project_states(
    store: Store,
    name: str,
    links: rem.Graph | None = None,
    waits: dict[int, dict[str, Any]] | None = None,
) -> tuple[State, list[Leaf]]:
    """A local project's own state (a question on it, else its tickets'
    roll-up), and every ticket's, in plan order: as stored at the last
    write (derive.py), worked out here only when some are missing or this
    transaction wrote since."""
    found = None if store.pending() else stored_plans(store.items.plan_leaves(name))
    if found is None or name not in found:
        return work_out_project(store, name, links, waits)
    return found[name]


def stored_plans(
    rows: list[sqlite3.Row],
) -> dict[str, tuple[State, list[Leaf]]] | None:
    """Each project's own state and its tickets', from the store's plan
    rows (store.items.plan_leaves); None when some are not stored."""
    own: dict[str, State] = {}
    titled: dict[str, bool] = {}
    leaves: dict[str, list[Leaf]] = {}
    for row in rows:
        if row["st_word"] is None:
            return None
        name = row["project"]
        state = decode(tuple(row[c] for c in STATE_COLUMNS))
        if row["kind"] == "project":
            own[name] = state
            # A plan without the item column names no ticket's title.
            titled[name] = "item" in (json.loads(row["header"]) or DEFAULT_HEADER)
            continue
        leaves.setdefault(name, []).append(
            Leaf(
                row["slug"],
                row["title"],
                Word.parse(row["state"]),
                state,
                row["id"],
                bool(row["leaf"]),
            )
        )
    return {
        name: (
            state,
            [
                leaf if titled[name] else replace(leaf, title="")
                for leaf in leaves.get(name, [])
            ],
        )
        for name, state in own.items()
    }


def work_out_project(
    store: Store,
    name: str,
    links: rem.Graph | None = None,
    waits: dict[int, dict[str, Any]] | None = None,
    unread: dict[int, tuple[int, str]] | None = None,
) -> tuple[State, list[Leaf]]:
    """project_states, worked out from the plan, its events, threads and
    linked change requests."""
    links = links or rem.graph(store)
    waits = messages.waiting(store) if waits is None else waits
    unread = messages.unread(store) if unread is None else unread
    plan = store.load(name)
    children = plan.children()
    times = moved_at(store, name)
    ids = {t["slug"]: t["id"] for t in store.ticket_rows(name)}
    asked: dict[str, list[Decision]] = {}
    for d in store.decisions(name):
        if d.status == "open":
            asked.setdefault(d.ticket, []).append(d)
    found: dict[str, State] = {}
    for row, _ in reversed(plan.tree()):
        item = ids.get(row["id"], 0)
        below = [found[c["id"]] for c in children[row["id"]]]
        decided = tuple(asked.get(row["id"], ()))
        if below:
            own = resolve("", decisions=decided, thread=waits.get(item))
            found[row["id"]] = own if own.own else rollup(below)
            continue
        found[row["id"]] = resolve(
            row["status"],
            row.get("reason", ""),
            row.get("why", ""),
            times.get(item, ""),
            decided,
            waits.get(item),
            linked_mrs(store, links, item),
            unread.get(item),
        )
    tickets = [
        Leaf(
            row["id"],
            row.get("item", ""),
            row["status"],
            found[row["id"]],
            ids.get(row["id"], 0),
            not children[row["id"]],
        )
        for row in plan.rows
    ]
    project = resolve(
        "",
        decisions=tuple(asked.get("", ())),
        thread=waits.get(store.item_id(name, "")),
    )
    if not project.own:
        project = rollup([found[r["id"]] for r in children[""]])
    return project, tickets


def age_days(since: str, at: datetime.datetime | None = None) -> int | None:
    try:
        then = datetime.datetime.fromisoformat(since)
    except ValueError:
        return None
    if then.tzinfo is not None:
        then = then.astimezone().replace(tzinfo=None)
    return ((at or datetime.datetime.now()) - then).days


# Recommended actions (actions.py runs them)


@dataclass(frozen=True)
class Action:
    """A verb a state implies, and how it is done. executor is one of
    open (how is the live view's key that does it: R, ?, o), run (how is
    the forge adapter's method, behind the connector's write access),
    dispatch (how is the message the owner gets) and draft (a dispatch
    asking the owner for a reply to post)."""

    verb: str
    executor: str
    what: str  # for people: "merge it"
    how: str = ""


# state·reason → its actions, the one NOW shows first. A todo ticket's
# implement is offered only while its project's owner is idle.
ACTIONS: dict[tuple[str, str], tuple[Action, ...]] = {
    (Word.USER, "review"): (
        Action("review", "open", "open git review on the stored range", "R"),
    ),
    (Word.USER, "ask"): (Action("answer", "open", "answer it", "?"),),
    (Word.USER, "read"): (
        Action("read", "open", "read the replies in git review", "R"),
    ),
    (Word.USER, "ci"): (
        Action("retry", "run", "retry the pipeline", "retry"),
        Action(
            "fix ci",
            "dispatch",
            "hand the failed job to the agent",
            "The pipeline of {where} failed. Read the failed job's log and"
            " fix it.{url}",
        ),
    ),
    (Word.USER, "merge"): (Action("merge", "run", "merge it", "merge"),),
    (Word.USER, "conflict"): (
        Action(
            "rebase",
            "dispatch",
            "hand the rebase to the agent",
            "{where} conflicts with {target}. Rebase it, resolve the"
            " conflicts and push.{url}",
        ),
    ),
    (Word.USER, "reply"): (
        Action(
            "draft",
            "draft",
            "draft a reply to the thread",
            "Draft a reply to the open thread on {where} and send it back as"
            " your answer to this message. Do not post it.{url}",
        ),
    ),
    (Word.USER, "reviewer"): (
        Action("reviewer", "run", "pick a reviewer", "add_reviewer"),
    ),
    (Word.TODO, ""): (
        Action("implement", "dispatch", "implement it", "Implement {where}: {title}."),
    ),
}
# Any row with a URL can be opened in the browser, last.
BROWSE = Action("browse", "open", "open it in the browser", "o")


def actions_of(state: State) -> tuple[Action, ...]:
    """The table's actions for a state; a todo's whatever its reason."""
    if not state.own:
        return ()
    if state.word == Word.TODO:
        return ACTIONS[(Word.TODO, "")]
    return ACTIONS.get((state.word, state.reason), ())
