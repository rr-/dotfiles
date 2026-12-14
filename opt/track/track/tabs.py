"""The live view's tabs: NOW, each top-level project, each identity's
catch-all.

A tab is a top-level project: a project has one parent, so it is never in
two tabs. Projects nest by their row's parent (track_new under=) or by
the config's [project.NAME] under; the config also adds tabs of its own
and routes loose remote items into them by connector and repository.
Each identity has a catch-all tab (misc for private, else the identity's
name) for the remote items no project claims. A tab holds everything in
it, todo, live and done; the fold defaults keep the screen to what is
live.
"""

from __future__ import annotations

import dataclasses
import datetime
import sqlite3
from dataclasses import dataclass

from . import remote as rem
from . import state as states
from . import tree
from .config import Config
from .store import Store

NOW = "NOW"


@dataclass(frozen=True)
class Tab:
    name: str
    kind: str  # now | project | catch
    identity: str = ""
    owner: str = ""
    projects: tuple[str, ...] = ()  # the store's projects in it, top first
    count: int = 0  # items waiting on the user (4.4)
    review: int = 0  # of them, ready for the user's review
    agent: str = ""  # its owner's session, as the strip labels it: 🔵 koko working 2m


def catch_name(identity: str) -> str:
    return "misc" if identity == "private" else identity


def parent_of(store: Store, cfg: Config, name: str) -> str | None:
    """The project a project is nested under: its row's parent, else the
    config's under."""
    if name in store.projects():
        found = store.project_parent(name)
        if found:
            return found
    rule = cfg.projects.get(name)
    if rule and rule.under and rule.under != name:
        return rule.under
    return None


def top_of(store: Store, cfg: Config, name: str) -> str:
    """The tab a project lives in: its top-level ancestor."""
    seen = {name}
    while (up := parent_of(store, cfg, name)) is not None and up not in seen:
        seen.add(up)
        name = up
    return name


def all_projects(store: Store, cfg: Config) -> list[str]:
    """The store's projects and the ones only the config names."""
    return [*store.projects(), *(n for n in cfg.projects if n not in store.projects())]


def identity_of(store: Store, cfg: Config, name: str) -> str:
    if name in store.projects():
        return store.identity(name)
    rule = cfg.projects.get(name)
    return (rule.identity if rule else "") or "private"


def repo_of(row: sqlite3.Row) -> str:
    """The repository of a change request (group/repo!12, o/r#3); ''."""
    key = row["ext_key"] or ""
    for mark in "!#":
        if mark in key:
            return key.rsplit(mark, 1)[0]
    return ""


def matched(cfg: Config, row: sqlite3.Row) -> str | None:
    """The project whose match claims a remote item, if one does."""
    for rule in cfg.projects.values():
        if rule.claims(row["source"], repo_of(row)):
            return rule.name
    return None


class Router:
    """Which tab each item belongs to, worked out once per look."""

    def __init__(
        self,
        store: Store,
        cfg: Config,
        links: rem.Graph | None = None,
        parents: tree.Parents | None = None,
    ):
        self.store, self.cfg = store, cfg
        self.links = links or rem.graph(store)
        self.parents = parents or tree.Parents(store, cfg, self.links)
        self.top = {n: top_of(store, cfg, n) for n in all_projects(store, cfg)}
        self.retired = store.retired()

    def local_above(self, item: int) -> sqlite3.Row | None:
        """The nearest local ticket above an item (5.4), if one is."""
        for up in self.parents.ancestors(item):
            row = self.parents.rows.get(up) if isinstance(up, int) else None
            if row is not None and row["source"] == "local":
                return row if row["kind"] == "ticket" else None
        return None

    def project(self, row: sqlite3.Row) -> str | None:
        """The project a remote item routes into, or None for the catch-all:
        a project's match, else the project of a local ticket it sits
        under (a change request's linked one, or one it was placed under)."""
        claimed = matched(self.cfg, row)
        if claimed is None:
            above = self.local_above(row["id"])
            claimed = above["project"] if above is not None else None
        # A retired project's items go to the catch-all.
        return None if claimed in self.retired else claimed

    def tab(self, row: sqlite3.Row) -> str:
        if row["source"] == "local":
            return self.top.get(row["project"], row["project"])
        found = self.project(row)
        if found is not None:
            return self.top.get(found, found)
        return catch_name(row["identity"])


def tabs(store: Store, cfg: Config, buried: bool = False) -> list[Tab]:
    """NOW, then per identity (the config's order) its top-level projects
    and its catch-all. Kept while the database stays as it was."""
    return states.with_config(
        store, cfg, ("tabs", buried), lambda: find_tabs(store, cfg, buried)
    )


def find_tabs(store: Store, cfg: Config, buried: bool) -> list[Tab]:
    links = rem.graph(store)
    router = Router(store, cfg, links)
    balls = states.remote_states(store, cfg, None, links)
    count: dict[str, int] = {}
    review: dict[str, int] = {}

    def tally(tab: str, ball: states.State) -> None:
        if ball.counted:
            count[tab] = count.get(tab, 0) + 1
            review[tab] = review.get(tab, 0) + ball.review

    for row, ball, _, _ in balls:
        if buried or rem.burial(store, row["id"]) is None:
            tally(router.tab(row), ball)
    for name in store.projects():
        if name in router.retired:
            continue
        _, leaves = states.project_states(store, name, links)
        for leaf in leaves:
            if leaf.leaf:
                tally(router.top[name], leaf.state)
    order = [*cfg.order()]
    known = {identity_of(store, cfg, n) for n in all_projects(store, cfg)}
    known |= {r["identity"] for r, _, _, _ in balls}
    order += sorted(known - set(order))
    total = sum(count.values())
    out = [Tab(NOW, "now", count=total, review=sum(review.values()))]
    for identity in order:
        for name in sorted(n for n, top in router.top.items() if top == n):
            if identity_of(store, cfg, name) != identity or name in router.retired:
                continue
            nested = [
                n
                for n, top in router.top.items()
                if top == name and n != name and n not in router.retired
            ]
            owner = store.owner(name) if name in store.projects() else ""
            out.append(
                Tab(
                    name,
                    "project",
                    identity,
                    owner,
                    tuple(n for n in [name, *sorted(nested)] if n in store.projects()),
                    count.get(name, 0),
                    review.get(name, 0),
                )
            )
        catch = catch_name(identity)
        if any(t.name == catch and t.kind == "project" for t in out):
            continue  # a project of the catch-all's name holds its items too
        out.append(
            Tab(
                catch,
                "catch",
                identity,
                "",
                (),
                count.get(catch, 0),
                review.get(catch, 0),
            )
        )
    return out


team, heading = tree.team, tree.heading


LOCAL = ""  # the group of remote items that sit under a local ticket


def remote_groups(
    store: Store,
    cfg: Config,
    keep,  # type: ignore[no-untyped-def]
    buried: bool = False,
    today: datetime.date | None = None,
    router: Router | None = None,
    local: frozenset[str] = frozenset(),
) -> list[tree.Group]:
    """Every remote item keep(row) lets in, todo, live and done, as trees
    of any depth (tree.Parents): one ruled heading per Linear project in
    order of due date, then one per team for tickets with no project,
    then No ticket. Each item sits under the nearest shown item above it;
    under a ticket come its change requests, then its child tickets, live
    ones first. Items under a local ticket named in local (project/slug)
    go to the LOCAL group, each node's up naming that ticket."""
    router = router or Router(store, cfg)
    parents = router.parents
    balls = [
        b for b in states.remote_states(store, cfg, None, router.links) if keep(b[0])
    ]
    by_id = {r["id"]: (r, ball) for r, ball, _, _ in balls}
    graves = rem.buried(store) | {i for i, (_, b) in by_id.items() if b.reviewed}
    hidden = hidden_by_burial(
        parents, graves, {i: ball.live for i, (_, ball) in by_id.items()}
    )
    shown = {i for i in by_id if buried or i not in hidden}
    dues: dict[str, str] = {}
    for row, _, _, _ in balls:
        if row["kind"] == "ticket":
            name, due = heading(rem.remote_of(row), row["ext_key"])
            dues[name] = dues.get(name) or due
    # Each shown item's parent in this view: a shown item, a local ticket's
    # ref, or a heading.
    above: dict[int, int | str] = {}
    for item in shown:
        row = by_id[item][0]
        chain = parents.ancestors(item)
        up: int | str | None = next(
            (a for a in chain if isinstance(a, int) and a in shown), None
        )
        if up is None:
            found = router.local_above(item)
            ref = f"{found['project']}/{found['slug']}" if found is not None else ""
            if ref in local:
                above[item] = ref
                continue
            up = own_heading(row, chain)
        above[item] = up
    children: dict[int | str, list[int]] = {}
    for item, up in above.items():
        children.setdefault(up, []).append(item)

    def subtree(item: int) -> list[int]:
        out, stack, seen = [], [item], set()
        while stack:
            at = stack.pop()
            if at in seen:
                continue
            seen.add(at)
            out.append(at)
            stack.extend(children.get(at, []))
        return out

    def order(item: int) -> tuple:
        below = subtree(item)
        return (
            by_id[item][0]["kind"] != "mr",
            not any(by_id[i][1].live for i in below),
            min(by_id[i][1].rank() for i in below),
        )

    def nodes(up: int | str, depth: int, ref: str, seen: set[int]) -> list[tree.Node]:
        out = []
        for item in sorted(children.get(up, []), key=order):
            if item in seen:
                continue
            seen.add(item)
            row, ball = by_id[item]
            node = node_of(row, ball, item in hidden, depth, ref)
            out += [node, *nodes(item, depth + 1, row["ext_key"], seen)]
        return out

    out: dict[str, tree.Group] = {}
    seen: set[int] = set()
    roots = [u for u in children if not isinstance(u, int)]
    for up in roots:
        name = LOCAL if up in local else str(up)
        group = out.setdefault(name, tree.Group(name, dues.get(name, "")))
        group.nodes += nodes(up, 0, str(up) if name == LOCAL else "", seen)
    # Items in a cycle of placements reach no heading: they show under
    # their own, at the top.
    for item in sorted(shown - seen):
        if item in seen:
            continue
        name = own_heading(by_id[item][0], [])
        children[name] = [item]
        group = out.setdefault(name, tree.Group(name, dues.get(name, "")))
        group.nodes += nodes(name, 0, "", seen)

    def rank(group: tree.Group) -> tuple:
        days = tree.days_left(group.due, today) if group.due else None
        kind = 0 if group.due else 1 if "· no project" not in group.name else 2
        if group.name in (tree.NO_PROJECT, tree.NO_TICKET):
            kind = 3
        return (kind, days if days is not None else 0, group.name)

    return sorted((g for g in out.values() if g.nodes), key=rank)


def hidden_by_burial(
    parents: tree.Parents, buried: set[int], live: dict[int, bool]
) -> set[int]:
    """What burying hides: each buried item, and the finished ones under a
    buried item (5.4). A done parent with a live child stays, dim."""
    out = set()
    for item, is_live in live.items():
        if item in buried:
            out.add(item)
        elif not is_live and any(
            isinstance(a, int) and a in buried for a in parents.ancestors(item)
        ):
            out.add(item)
    for item, is_live in live.items():
        if is_live and item not in out:
            out -= {
                a
                for a in parents.ancestors(item)
                if isinstance(a, int) and not live.get(a)
            }
    return out


def own_heading(row: sqlite3.Row, chain: list) -> str:
    """The heading an item shows under with no shown item above it."""
    if row["kind"] == "ticket":
        return heading(rem.remote_of(row), row["ext_key"])[0]
    last = chain[-1] if chain else ""
    return last if isinstance(last, str) and last else tree.NO_TICKET


def node_of(
    row: sqlite3.Row, ball: states.State, buried: bool, depth: int, up: str
) -> tree.Node:
    if row["kind"] == "mr":
        return dataclasses.replace(tree.mr_node(row, ball, buried), depth=depth, up=up)
    remote = rem.remote_of(row)
    return tree.Node(
        row["identity"],
        row["project"],
        row["ext_key"],
        rem.label(row),
        row["title"],
        ball,
        row["state"],
        depth=depth,
        url=str(remote.get("url") or ""),
        buried=buried,
        up=up,
    )


def live(block: list[tree.Node]) -> bool:
    return any(n.state.live for n in block)


def project_matches(
    store: Store, cfg: Config, names: tuple[str, ...], buried: bool = False
) -> list[tree.Group]:
    """The remote items routed into a project tab's projects."""
    router = Router(store, cfg)
    wanted = set(names) | {n for n, top in router.top.items() if top in names}
    local = frozenset(
        f"{name}/{row['id']}"
        for name in wanted & set(store.projects())
        for row in store.load(name).rows
    )

    def keep(row: sqlite3.Row) -> bool:
        return router.project(row) in wanted

    return remote_groups(store, cfg, keep, buried, router=router, local=local)


def catch_groups(
    store: Store, cfg: Config, identity: str, buried: bool = False
) -> list[tree.Group]:
    """An identity's catch-all: its remote items no project claims."""
    router = Router(store, cfg)

    def keep(row: sqlite3.Row) -> bool:
        return row["identity"] == identity and router.project(row) is None

    return remote_groups(store, cfg, keep, buried, router=router)
