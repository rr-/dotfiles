"""An item's links, in the order `o` and `O` want them; nothing stored twice.

1. the item's own URL (the Linear issue, the MR);
2. its children with a URL: the change requests linked to it, or to a
   local group's leaves, live ones first, most pressing first;
3. the tickets it is linked with, its tree parent among them;
4. URLs attached by hand (via 'url', with a title), and URLs a remote
   links that no sync has seen as an item.

`o` opens main(): its own URL; else the most pressing live child; else
the first attached; else the newest finished child; else whatever there
is. A link names a URL once, at its first place in that order.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from . import remote as rem
from .model import TrackError
from .store import Store

OWN, CHILD, TICKET, ATTACHED = "own", "child", "ticket", "attached"


@dataclass(frozen=True)
class Link:
    url: str
    title: str
    kind: str  # own | child | ticket | attached
    live: bool = False  # a child still open
    item: int = 0  # the item it is the URL of, 0 for a bare URL

    def line(self) -> str:
        return f"{self.title}  {self.url}" if self.title else self.url


def is_url(text: str) -> bool:
    return text.startswith(("http://", "https://"))


def name_of(row: sqlite3.Row) -> str:
    """How a list of links names an item: its key and title."""
    key = rem.remote_of(row).get("ref") or row["ext_key"] or row["slug"]
    return f"{key} {row['title']}".strip()


def live_of(row: sqlite3.Row) -> bool:
    from . import state as states

    if row["kind"] == "mr":
        return not states.mr_done(row["state"])
    return not states.ticket_done(rem.remote_of(row))


def of(
    store: Store,
    item: int,
    graph: rem.Graph | None = None,
    rank: Callable[[sqlite3.Row], tuple] | None = None,
) -> list[Link]:
    """The item's links; rank orders live children (lowest first), else
    they keep the forge's order of last update."""
    row = store.item(item)
    if row is None:
        return []
    graph = graph or rem.graph(store)
    out: list[Link] = []
    if rem.is_remote(row) and (url := rem.remote_of(row).get("url")):
        out.append(Link(url, name_of(row), OWN, live_of(row), item))
    family = [item] + [
        r["id"]
        for r in store.db.execute(
            "SELECT id FROM items WHERE parent = ? AND deleted IS NULL"
            " AND kind = 'ticket'",
            (item,),
        )
    ]
    near = [store.item(o) for i in family for o in sorted(graph.of(i))]
    near = [r for r in near if r is not None and r["deleted"] is None]
    children = [r for r in near if r["kind"] == "mr" and r["id"] != item]
    live = [r for r in children if live_of(r)]
    done = [r for r in children if not live_of(r)]
    if rank and len(live) > 1:
        live.sort(key=rank)
    else:
        live.sort(key=lambda r: r["updated"] or "", reverse=True)
    done.sort(key=lambda r: r["updated"] or "", reverse=True)
    for r in live + done:
        if url := rem.remote_of(r).get("url"):
            out.append(Link(url, name_of(r), CHILD, live_of(r), r["id"]))
    for r in near:
        if r["kind"] != "ticket" or r["id"] == item:
            continue
        if rem.is_remote(r):
            if url := rem.remote_of(r).get("url"):
                out.append(Link(url, name_of(r), TICKET, live_of(r), r["id"]))
        else:
            # A local ticket has no URL of its own: its first attached one.
            for attached in bare(store, r["id"])[:1]:
                title = f"{r['project']}/{r['slug']} {r['title']}"
                out.append(Link(attached.url, title, TICKET, item=r["id"]))
    out += bare(store, item)
    seen: set[str] = set()
    unique = []
    for link in out:
        key = rem.clean_url(link.url)
        if key not in seen:
            seen.add(key)
            unique.append(link)
    return unique


def bare(store: Store, item: int) -> list[Link]:
    """URLs on the item's own links: attached by hand, or a remote's."""
    return [
        Link(r["other"][4:], r["title"], ATTACHED)
        for r in store.db.execute(
            "SELECT other, title FROM links WHERE item = ? AND other LIKE 'url:%'"
            " AND via IN ('url', 'remote') ORDER BY via = 'remote', created",
            (item,),
        )
    ]


def main(links: list[Link]) -> Link | None:
    """The link `o` opens."""
    for wanted in (
        lambda link: link.kind == OWN,
        lambda link: link.kind == CHILD and link.live,
        lambda link: link.kind == ATTACHED,
        lambda link: link.kind == CHILD,
    ):
        for link in links:
            if wanted(link):
                return link
    return links[0] if links else None


def attach(store: Store, key: str, url: str, title: str = "") -> str:
    """Links an item with a URL: the item that URL is, once synced, else
    the URL itself with its title."""
    if not is_url(url):
        raise TrackError(f"{url} is not a URL")
    if rem.find(store, url) is not None:
        return rem.link(store, key, url)
    with store.atomic():
        row = rem.resolve_item(store, key)
        store.link(
            row["id"], f"url:{rem.clean_url(url)}", "url", " ".join(title.split())
        )
        store.event(row["id"], "link", {"with": url, "title": title})
    return f"linked {key} and {url}"


def detach(store: Store, key: str, url: str) -> str:
    with store.atomic():
        row = rem.resolve_item(store, key)
        gone = store.db.execute(
            "DELETE FROM links WHERE item = ? AND other = ? AND via = 'url'",
            (row["id"], f"url:{rem.clean_url(url)}"),
        ).rowcount
        if not gone:
            raise TrackError(f"{key} has no link to {url}")
        store.event(row["id"], "unlink", {"with": url})
    return f"unlinked {key} and {url}"
