"""The live view wired to the store: each key's change in one transaction."""

from __future__ import annotations

import dataclasses
import datetime
import os
import sqlite3
import subprocess
import time
from collections.abc import Callable

from . import (
    actions,
    changes,
    config,
    links,
    messages,
    paths,
    reviews,
    sessions,
    tabs,
    tree,
)
from . import remote as rem
from . import state as states
from .model import TrackError
from .store import DERIVE_ERROR, Store
from .tui.model import NowLine, Snapshot, Ticket

TICK = 60.0  # seconds between checks whether a background sync is due
STRIP_EVERY = 5.0  # seconds between two looks at the sessions


def age(since: str) -> str:
    """How long ago, shortly: 12m, 3h, 2d."""
    if not since:
        return ""
    try:
        then = datetime.datetime.fromisoformat(since)
    except ValueError:
        return ""
    if then.tzinfo is not None:
        then = then.astimezone().replace(tzinfo=None)
    seconds = (datetime.datetime.now() - then).total_seconds()
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{int(seconds // size)}{unit}"
    return "now"


def now_lines(
    store: Store,
    cfg: config.Config,
    identity: str | None,
    buried: bool = False,
    focus: str | set[str] | None = None,
) -> list[NowLine]:
    """NOW's lines in tree order: each group's tickets, each ticket's
    change requests after it; in focus mode only those of items in the
    focused tabs."""
    names = focus_set(focus)
    if not names:
        found = tree.groups(store, cfg, identity, buried)
        return lines_of(cfg, found, verbs(store, cfg))
    found = tree.groups(store, cfg, identity, buried, frozenset(names))
    return lines_of(cfg, found, verbs(store, cfg), in_tabs(store, cfg, names))


def verbs(store: Store, cfg: config.Config) -> Callable[[tree.Node], str]:
    """A row's verb: its first recommended action that can run here."""
    return lambda node: actions.top(store, cfg, node.project, node.ticket, node.state)


def lines_of(
    cfg: config.Config,
    groups: list[tree.Group],
    verb: Callable[[tree.Node], str] | None = None,
    keep: Callable[[tree.Node], bool] | None = None,
) -> list[NowLine]:
    """Groups as lines; a ticket with nothing live in or under it is
    settled. Groups with nothing live at all go last and are never overdue.
    Finished rows all show: the user buries them by hand. verb(node), when
    given, is the action each row shows; keep(node), when given, which
    rows show at all."""
    lines = []
    active = [g for g in groups if any(n.state.live for n in g.nodes)]
    finished = [g for g in groups if g not in active]
    for group in active + finished:
        done = group in finished
        heading = group.heading()
        settled = False
        for at, node in enumerate(group.nodes):
            if node.depth == 0 or group.name == tree.NO_TICKET:
                block = [node]
                for after in group.nodes[at + 1 :]:
                    if after.depth == 0 or group.name == tree.NO_TICKET:
                        break
                    block.append(after)
                settled = done or not any(n.state.live for n in block)
            if keep is not None and not keep(node):
                continue
            who = cfg.identity(node.identity)
            why = node.state.why
            text = (
                node.title
                if not why or why == "in progress"
                else f"{why} — {node.title}"
            )
            lines.append(
                NowLine(
                    node.state.glyph(who),
                    who.short,
                    node.project,
                    node.ticket,
                    text,
                    age(node.state.since),
                    node.state.counted,
                    node.label,
                    node.url,
                    node.buried,
                    group=heading,
                    overdue=not done and group.overdue(),
                    label=node.label,
                    title=node.title,
                    state=node.cell,
                    approvals=node.approvals,
                    depth=node.depth,
                    why=why,
                    review=node.state.review,
                    replied=node.state.replied,
                    merging=node.state.merging,
                    own=node.state.own,
                    finished=node.state.word in ("done", "none"),
                    settled=settled,
                    kind=node.kind,
                    verb=verb(node) if verb else "",
                )
            )
    return lines


def sync_line(store: Store, cfg: config.Config, identity: str | None) -> str:
    """synced 2m ago · nh-linear: token expired ⚠, for the header."""
    from . import sync

    stale = (
        f"derived state stale, see {paths.derive_log()} ⚠"
        if store.sync.meta(DERIVE_ERROR)
        else ""
    )
    if not sync.chosen(cfg, identity):
        return stale
    found = sync.status(store, cfg, identity)
    last = age(found["last_ok"])
    words = ("syncing… " if found["running"] else "") + (
        f"synced {last} ago" if last else "never synced"
    )
    for name, error in found["errors"].items():
        words += f" · {name}: {error[:60]} ⚠"
    return f"{words} · {stale}" if stale else words


class Remote:
    """What the live view does with remote lines: bury, show buried."""

    def __init__(self, store: Store, cfg: config.Config) -> None:
        self.store, self.cfg = store, cfg
        self.buried = False
        self.ticked = 0.0

    def act(self, key: str, line: NowLine) -> str:
        if key == "C-b":
            self.buried = not self.buried
            return "buried items shown" if self.buried else "buried items hidden"
        if rem.burial(self.store, rem.need(self.store, line.ticket)["id"]):
            return rem.unbury(self.store, line.ticket)
        return rem.bury(self.store, line.ticket)

    def tick(self) -> None:
        """Starts a background sync now and then; never waits on it."""
        from . import sync

        if self.ticked and time.monotonic() - self.ticked < TICK:
            return
        # The first tick is the view starting: a recent sync is enough.
        age = sync.MIN_AGE if self.ticked else sync.STARTUP_AGE
        self.ticked = time.monotonic()
        try:
            sync.kick(self.store, self.cfg, force=False, age=age)
        except OSError:
            pass


def browse(url: str) -> None:
    """Opens a URL in the browser, without waiting or a word on the terminal."""
    subprocess.Popen(
        ["xdg-open", url],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def windows() -> dict[str, str]:
    """Each tmux pane's window, as index:name; nothing outside tmux."""
    try:
        out = subprocess.run(
            [
                "tmux",
                "list-panes",
                "-a",
                "-F",
                "#{pane_id}\t#{window_index}:#{window_name}",
            ],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    return dict(line.split("\t", 1) for line in out.splitlines() if "\t" in line)


def session_strip(store: Store) -> list[sessions.Strip]:
    """The strip's sessions, each with its pane's window."""
    panes = windows()
    return [
        dataclasses.replace(line, window=panes.get(line.pane, ""))
        for line in sessions.strip(store)
    ]


def goto(line: sessions.Strip) -> str:
    """Selects the tmux window of the session's pane; never types into it."""
    if not line.pane:
        return f"{line.agent}'s session has no tmux pane"
    result = subprocess.run(
        ["tmux", "select-window", "-t", line.pane],
        capture_output=True,
        text=True,
        timeout=2,
        check=False,
    )
    if result.returncode:
        return f"tmux: {result.stderr.strip() or 'no such window'}"
    return f"went to {line.agent} in {line.window or line.pane}"


def with_agents(found: list[tabs.Tab], strip: list[sessions.Strip]) -> list[tabs.Tab]:
    """Each project tab with its owner's session, as its header shows it."""
    return [
        dataclasses.replace(
            tab, agent=sessions.owner_line(strip, tab.owner, tab.projects)
        )
        if tab.owner
        else tab
        for tab in found
    ]


def item_links(
    store: Store, cfg: config.Config, name: str, ticket: str
) -> list[links.Link]:
    """A live-view row's links, live children the most pressing first."""
    row = messages.item_for(store, name, ticket)
    found: dict[int, states.State] = {}

    def rank(r: sqlite3.Row) -> tuple:
        if not found:  # only when two children are live
            found.update(
                (f["id"], s) for f, s, _, _ in states.remote_states(store, cfg)
            )
        return found[r["id"]].rank() if r["id"] in found else (9, 0, "")

    return links.of(store, row["id"], rank=rank)


def project_snapshot(
    store: Store, cfg: config.Config, name: str, buried: bool = False
) -> Snapshot:
    """One project's plan as the View shows it; a finished ticket buried,
    or under a buried one, only on asking (5.4), and never once its bury
    has sunk. Progress leaves the buried ones out."""
    from .tui.model import snapshot

    leaves = states.project_states(store, name)[1]
    graves, sunk = rem.buried(store), rem.sunk(store)
    ids = {t.slug: t.item for t in leaves if t.item in graves}
    found = snapshot(
        store.load(name),
        store.noted(name),
        store.statuses(name),
        store.decisions(name),
        store.identity(name),
        {t.slug: t.state for t in leaves},
        cfg.identity(store.identity(name)),
        frozenset(ids),
    )
    if not ids:
        return found
    lookup = {t.id: t for t in found.tickets}
    kept = []
    for t in found.tickets:
        grave, at = (t.id if t.id in ids else ""), t.parent
        while at and not grave:
            grave = at if at in ids else ""
            at = lookup[at].parent if at in lookup else ""
        if grave and t.state in ("done", "none"):
            if not buried or ids[grave] in sunk:
                continue
            t = dataclasses.replace(t, buried=True)
        kept.append(t)
    return dataclasses.replace(found, tickets=kept)


def tab_snapshot(
    store: Store, cfg: config.Config, tab: tabs.Tab, buried: bool = False
) -> Snapshot:
    """A project tab: its project's plan, then each project nested in it
    as a row holding that plan, then the remote items routed into it
    under their headings. Rows from beyond the tab's own project carry
    their home and key."""
    if tab.projects and tab.projects[0] == tab.name:
        base = project_snapshot(store, cfg, tab.name, buried)
    else:
        base = Snapshot(tab.name, [], 0, 0, identity=tab.identity)
    tickets = list(base.tickets)
    done, total = base.done, base.total
    decisions = list(base.decisions)
    for name in (n for n in tab.projects if n != tab.name):
        inner = project_snapshot(store, cfg, name, buried)
        owner = store.owner(name)
        tickets.append(
            Ticket(
                f"{name}/",
                "",
                0,
                "",
                f"{name}" + (f" ({owner})" if owner else ""),
                "",
                False,
                False,
                inner.done,
                inner.total,
                home=name,
            )
        )
        for t in inner.tickets:
            tickets.append(
                dataclasses.replace(
                    t,
                    id=f"{name}/{t.id}",
                    parent=f"{name}/{t.parent}" if t.parent else f"{name}/",
                    depth=t.depth + 1,
                    home=name,
                    key=t.id,
                )
            )
        done, total = done + inner.done, total + inner.total
        decisions += inner.decisions
    found = tabs.project_matches(store, cfg, tab.projects or (tab.name,), buried)
    if tab.identity and tab.name == tabs.catch_name(tab.identity):
        # The misc project is its identity's catch-all as well.
        found += tabs.catch_groups(store, cfg, tab.identity, buried)
    for group in found:
        head = f"@{group.name}"
        if not group.nodes:
            continue
        if group.name != tabs.LOCAL:
            whole = states.rollup(n.state for n in group.nodes)
            who = cfg.identity(group.nodes[0].identity)
            tickets.append(
                Ticket(
                    head,
                    "",
                    0,
                    whole.word,
                    group.heading(),
                    "",
                    False,
                    False,
                    0,
                    0,
                    whose=whole,
                    glyph=whole.glyph(who),
                )
            )
        for node in group.nodes:
            if node.depth:
                parent = f"@{node.up}"
            elif group.name != tabs.LOCAL:
                parent = head
            else:
                home, _, slug = node.up.partition("/")
                parent = slug if home == tab.name else node.up
            who = cfg.identity(node.identity)
            tickets.append(
                Ticket(
                    f"@{node.ticket}",
                    parent,
                    0,
                    node.state.word,
                    node.title,
                    "",
                    True,
                    False,
                    1.0 if not node.state.live else 0.0,
                    1.0,
                    status=node.cell,
                    whose=node.state,
                    glyph=node.state.glyph(who),
                    home=node.project,
                    key=node.ticket,
                    buried=node.buried,
                    kind=node.kind,
                )
            )
    tickets = [with_verb(store, cfg, tab.name, t) for t in tickets]
    parents = {t.parent for t in tickets}
    groups = {t.parent for t in tickets if t.kind != "mr"}
    tickets = [
        dataclasses.replace(t, leaf=False, only_mrs=t.id not in groups)
        if t.leaf and t.id in parents
        else t
        for t in tickets
    ]
    return dataclasses.replace(
        base,
        tickets=tree_order(tickets),
        done=done,
        total=total,
        decisions=tuple(decisions),
    )


def with_verb(store: Store, cfg: config.Config, tab: str, ticket: Ticket) -> Ticket:
    """A tab's row with its first recommended action, as NOW shows it."""
    if ticket.whose is None or not ticket.whose.own:
        return ticket
    home, key = ticket.home or tab, ticket.key or ticket.id
    verb = actions.top(store, cfg, home, key, ticket.whose)
    return dataclasses.replace(ticket, verb=verb) if verb else ticket


def tree_order(tickets: list[Ticket]) -> list[Ticket]:
    """Tickets depth first, each after its parent and its parent's earlier
    children, their depths worked out again; a ticket whose parent is not
    among them is a root."""
    ids = {t.id for t in tickets}
    children: dict[str, list[Ticket]] = {}
    for t in tickets:
        children.setdefault(t.parent if t.parent in ids else "", []).append(t)
    out: list[Ticket] = []
    stack = [(t, 0) for t in reversed(children.get("", []))]
    seen: set[str] = set()
    while stack:
        t, depth = stack.pop()
        if t.id in seen:
            continue
        seen.add(t.id)
        out.append(dataclasses.replace(t, depth=depth))
        stack.extend((c, depth + 1) for c in reversed(children.get(t.id, [])))
    return out


def tab_of(store: Store, cfg: config.Config, project: str, ticket: str) -> str:
    """The tab an item lives in."""
    if not project.startswith("@"):
        return tabs.top_of(store, cfg, project)
    found = rem.find(store, ticket, project)
    if found is None:
        return ""
    return tabs.Router(store, cfg).tab(found)


def catch_identity(cfg: config.Config, name: str) -> str | None:
    """The identity whose catch-all tab is called name (nordhealth, misc)."""
    return next((i for i in cfg.identities if tabs.catch_name(i) == name), None)


def focus_set(focus: str | set[str] | None) -> set[str] | None:
    return {focus} if isinstance(focus, str) else focus


def focused_tabs(found: list[tabs.Tab], focus: str | set[str] | None) -> list[tabs.Tab]:
    """Focus mode (track NAME..., each a project or a catch-all tab's
    name): NOW and those tabs, NOW counting only what is in them; every
    tab without a focus."""
    names = focus_set(focus)
    if not names:
        return found
    kept = [t for t in found if t.kind != "now" and t.name in names]
    now = dataclasses.replace(
        found[0],
        count=sum(t.count for t in kept),
        review=sum(t.review for t in kept),
    )
    return [now, *kept]


def in_tabs(
    store: Store, cfg: config.Config, names: set[str]
) -> Callable[[tree.Node], bool]:
    """Focus mode's test of a row: its item is in one of the named tabs."""
    router = tabs.Router(store, cfg)
    # A remote row names its item exactly: its connector and key. One read
    # of them all, not a lookup per row.
    if states.stored(store, cfg):
        homes = store.items.remote_tabs()
    else:
        homes = {(r["source"], r["ext_key"]): router.tab(r) for r in rem.rows(store)}

    def keep(node: tree.Node) -> bool:
        if not node.ticket and not node.project:
            return False
        if not node.project.startswith("@"):
            return router.top.get(node.project, node.project) in names
        home = homes.get((node.project.removeprefix("@"), node.ticket))
        if home is None:
            row = rem.find(store, node.ticket)
            home = router.tab(row) if row is not None else ""
        return home in names

    return keep


def bury_row(store: Store, name: str, ticket: str, down: bool) -> str:
    """b and U on a row: a remote item by its key, a local one as
    project/ticket."""
    key = ticket if name.startswith("@") else f"{name}/{ticket}"
    return rem.bury(store, key) if down else rem.unbury(store, key)


def focus_of(store: Store, cfg: config.Config, names: list[str]) -> set[str]:
    """The tabs that track NAME... focuses: a project's top-level tab, or
    the catch-all tab of that name. Fails on a name that is neither."""
    found = set()
    for name in names:
        if name not in store.projects() and catch_identity(cfg, name) is not None:
            found.add(name)
        else:
            store.load(name)
            found.add(tabs.top_of(store, cfg, name))
    return found


def live_view(
    store: Store,
    project: str | list[str] | None,
    refresh: float,
    buried: bool = False,
) -> None:
    from . import show
    from .tui.app import Actions, Links, Sessions, Tabs, run
    from .tui.model import Folds

    cfg = config.load()
    names = [project] if isinstance(project, str) else list(project or [])
    # track PROJECT focuses the view on that project's tab, track
    # nordhealth on that identity's catch-all; several names, on all of
    # them together.
    focus = focus_of(store, cfg, names) if names else None
    project = names[0] if names else None
    remote = Remote(store, cfg)
    remote.buried = buried
    filtered: list[str | None] = [None]

    def now(identity: str | None) -> list[NowLine]:
        filtered[0] = identity
        return now_lines(store, cfg, identity, remote.buried, focus)

    def change(action: Callable[[], object]) -> None:
        with store.atomic():
            action()

    def said_on(name: str, ticket: str) -> str:
        try:
            return messages.panel(store, store.item_id(name, ticket))
        except TrackError:
            return ""

    def notes(name: str, ticket: str) -> str:
        if name.startswith("@"):
            found = rem.find(store, ticket, name)
            if found is None:
                return "Not synced yet."
            return show.detail(store, cfg, found, head=False)
        if not ticket:
            # The plan, then what agents and the user noted on the project.
            own = store.notes(name, "")
            asked = [
                f"- {d.line()}"
                for d in store.decisions(name)
                if d.status == "open" and not d.ticket
            ]
            head = "## Decisions\n\n" + "\n".join(asked) + "\n\n" if asked else ""
            said = said_on(name, "")
            head += f"{said}\n\n" if said else ""
            return head + store.plan_text(name) + (f"\n\n---\n\n{own}" if own else "")
        said = said_on(name, ticket)
        own = store.notes(name, ticket) or "No notes yet."
        return f"{said}\n\n{own}" if said else own

    def facts(name: str, ticket: str) -> list[tuple[str, str]]:
        if not name.startswith("@"):
            if not ticket:
                return []
            row = store.item(store.item_id(name, ticket))
            return show.local_facts(store, row) if row is not None else []
        found = rem.find(store, ticket, name)
        return show.facts(store, cfg, found) if found else []

    def message(name: str, ticket: str) -> str:
        """Lands a message, written in the editor, on the item for an agent."""
        row = messages.item_for(store, name, ticket)
        text = messages.compose(store, row["id"], os.environ.get("EDITOR", "vi"))
        if text is None:
            return "No message sent."
        ref = messages.post(store, row["id"], text)
        return f"{ref} on {messages.where(row)} waits for an agent in its repository"

    looked: list = [-STRIP_EVERY, None, []]

    def strip() -> list[sessions.Strip]:
        """The strip, looked at again when the store's stamp moved, and
        otherwise at most every STRIP_EVERY seconds."""
        stamp = store.stamp()
        if time.monotonic() - looked[0] >= STRIP_EVERY or stamp != looked[1]:
            looked[:] = [time.monotonic(), stamp, session_strip(store)]
        return looked[2]

    def catch_lines(tab: tabs.Tab) -> list[NowLine]:
        return lines_of(
            cfg,
            tabs.catch_groups(store, cfg, tab.identity, remote.buried),
            verbs(store, cfg),
        )

    def hand(name: str, agent: str) -> str:
        with store.atomic():
            return changes.set_owner(store, name, agent)

    run(
        project,
        refresh,
        store.projects,
        lambda name: project_snapshot(store, cfg, name),
        notes,
        # The editor runs outside any transaction; its result lands in one.
        edit=lambda name, ticket: changes.edit(store, store.load(name), ticket),
        move=lambda name, ticket, where, other: change(
            lambda: changes.move(store, store.load(name), ticket, where, other)
        ),
        delete=lambda name, ticket: change(
            lambda: changes.delete(store, store.load(name), [ticket])
        ),
        status=lambda name, ticket, status, reason: change(
            lambda: changes.set_status(store, store.load(name), ticket, status, reason)
        ),
        delete_project=lambda name: change(lambda: changes.delete_project(store, name)),
        reply=lambda id, text: change(lambda: changes.reply(store, id, text, "user")),
        now=now,
        tabs=Tabs(
            lambda: with_agents(
                focused_tabs(tabs.tabs(store, cfg, remote.buried), focus), strip()
            ),
            catch_lines,
            lambda tab: tab_snapshot(store, cfg, tab, remote.buried),
            lambda name, ticket: tab_of(store, cfg, name, ticket),
            hand,
        ),
        review=lambda name, ticket: reviews.launch(
            store, reviews.target_for(store, name, ticket)
        ),
        act=remote.act,
        links=Links(
            lambda name, ticket: item_links(store, cfg, name, ticket),
            links.main,
            browse,
        ),
        message=message,
        facts=facts,
        bell=cfg.bell,
        status_line=lambda: sync_line(store, cfg, filtered[0]),
        tick=remote.tick,
        bury=lambda name, ticket, down: bury_row(store, name, ticket, down),
        folds=Folds(paths.tui_state()),
        sessions=Sessions(strip, goto),
        actions=Actions(
            lambda name, ticket: actions.of_item(
                store, cfg, messages.item_for(store, name, ticket)
            ),
            lambda choice: actions.run(store, cfg, choice),
        ),
        stamp=store.stamp,
    )
