"""The track command: the live view in a terminal, terse text when piped.

The command line mostly reads; message, bury and link write. Every
change goes through track.changes, from here, the live view's keys
or the MCP server.

  track [project]           live view, or terse text when piped
  track --here [PATH]       what the SessionStart hook prints
  track now [-i ID] [--all] your red items, one line each
  track log PROJECT         the project's change events, newest first
  track inbox SEEN          decision answers, replies and code review since SEEN
  track inbox --session [ID]  the same for one agent session (no ID: a hook)
  track wait [--session ID] [--detach]   wake an idle agent with its news
  track review [ITEM|RANGE] git review on an item, track keeping its records
  track review-store OP CTX git review's store protocol (git review --help)
  track review-threads [--repo R] [--all]   code review threads, as JSON
  track review-reply REF TEXT [--repo R]    answer one, as the agent
  track message KEY [TEXT]   land a message on an item for an agent
  track import-reviews REPO... [--dry-run]   bring .git/review.jsonl files over
  track import-dashgpt [DB] [--dry-run]   bring dashgpt's ledger over
  track sync [-i ID] [-c NAME] [--wait]   fetch remotes in the background
  track refresh KEY         fetch one remote item now (10 s at most)
  track show KEY            a remote item: ENT-4391, repo!12, !12, a URL
  track bury KEY [REASON]   hide a remote item until it changes remotely
  track unbury KEY          show it again
  track link A B            link two items (remote keys or project/ticket)
  track unlink A B          unlink them, for good
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import sys
from collections.abc import Callable

# derive at start: a deploy under a running view never mixes versions.
from . import derive, text  # noqa: F401
from .store import DatabaseError, Store

COMMANDS: dict[str, Callable[[list[str]], None]] = {}


def command(
    name: str,
) -> Callable[[Callable[[list[str]], None]], Callable[[list[str]], None]]:
    def register(function: Callable[[list[str]], None]) -> Callable[[list[str]], None]:
        COMMANDS[name] = function
        return function

    return register


def refresh_interval(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or number < 0.1:
        raise argparse.ArgumentTypeError("a finite number of at least 0.1 seconds")
    return number


@command("log")
def log_command(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="track log")
    parser.add_argument("project")
    parser.add_argument("-n", type=int, default=50, help="how many (default 50)")
    a = parser.parse_args(argv)
    store = Store()
    store.project_row(a.project)
    print("\n".join(store.log(a.project, a.n)) or "no changes yet")


@command("import-dashgpt")
def import_dashgpt_command(argv: list[str]) -> None:
    from . import dashgpt

    dashgpt.main(argv)


@command("now")
def now_command(argv: list[str]) -> None:
    from . import config
    from .live import now_lines

    parser = argparse.ArgumentParser(
        prog="track now", description="Your red items, one line each."
    )
    parser.add_argument("-i", "--identity", help="only this identity")
    parser.add_argument("--all", action="store_true", help="blue and yellow too")
    a = parser.parse_args(argv)
    lines = now_lines(Store(), config.load(), a.identity)
    for line in lines:
        if a.all or line.counted:
            print(
                f"{line.glyph} {line.who:5} {line.place}  {line.text}  {line.age}".rstrip()
            )


@command("review-store")
def review_store_command(argv: list[str]) -> None:
    from . import reviews

    reviews.store_main(argv)


@command("review-threads")
def review_threads_command(argv: list[str]) -> None:
    from . import reviews

    parser = argparse.ArgumentParser(prog="track review-threads")
    parser.add_argument("--repo", help="only this repository's folder")
    parser.add_argument("--all", action="store_true", help="resolved ones too")
    a = parser.parse_args(argv)
    found = reviews.code_threads(Store(), a.repo, None if a.all else "open")
    print(json.dumps(found, ensure_ascii=False, indent=1))


@command("review-reply")
def review_reply_command(argv: list[str]) -> None:
    from . import reviews

    parser = argparse.ArgumentParser(
        prog="track review-reply",
        description="Reply to a git review thread as the agent; never resolves it.",
    )
    parser.add_argument("ref", help="the thread's (or a reply's) record id")
    parser.add_argument("text")
    parser.add_argument("--repo", help="the repository, when the id is ambiguous")
    parser.add_argument("--author", default="claude")
    a = parser.parse_args(argv)
    done = reviews.reply(Store(), a.ref, a.text, a.repo, a.author)
    print(json.dumps(done, ensure_ascii=False))


@command("review")
def review_command(argv: list[str]) -> None:
    from . import reviews

    reviews.review_main(argv)


@command("import-reviews")
def import_reviews_command(argv: list[str]) -> None:
    from . import reviews

    reviews.import_main(argv)


@command("sync")
def sync_command(argv: list[str]) -> None:
    from . import sync

    sync.main(argv)


def keyed(prog: str, argv: list[str], *extra: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=f"track {prog}")
    parser.add_argument("key", help="ENT-4391, group/repo!12, repo!12, !12 or a URL")
    for name in extra:
        parser.add_argument(name, nargs="?" if name == "reason" else None, default="")
    return parser.parse_args(argv)


@command("show")
def show_command(argv: list[str]) -> None:
    from . import config, show
    from . import remote as rem

    a = keyed("show", argv)
    store = Store()
    print(show.detail(store, config.load(), rem.need(store, a.key), events=30))


@command("refresh")
def refresh_command(argv: list[str]) -> None:
    from . import config, show, sync

    a = keyed("refresh", argv)
    store, cfg = Store(actor="user"), config.load()
    done = sync.refresh(store, cfg, a.key)
    print(show.detail(store, cfg, store.item(done["item"])))


@command("bury")
def bury_command(argv: list[str]) -> None:
    from . import remote as rem

    a = keyed("bury", argv, "reason")
    print(rem.bury(Store(), a.key, a.reason))


@command("unbury")
def unbury_command(argv: list[str]) -> None:
    from . import remote as rem

    print(rem.unbury(Store(), keyed("unbury", argv).key))


@command("dig")
def dig_command(argv: list[str]) -> None:
    """track dig lists the items whose bury has sunk (a week buried: no view
    shows them); track dig KEY digs one up, unburying it."""
    from . import graves
    from . import remote as rem

    if not argv:
        print(graves.dig_list(Store()))
        return
    print(rem.unbury(Store(), keyed("dig", argv).key))


@command("link")
def link_command(argv: list[str]) -> None:
    from . import remote as rem

    a = keyed("link", argv, "other")
    print(rem.link(Store(), a.key, a.other))


@command("unlink")
def unlink_command(argv: list[str]) -> None:
    from . import remote as rem

    a = keyed("unlink", argv, "other")
    print(rem.unlink(Store(), a.key, a.other))


@command("message")
def message_command(argv: list[str]) -> None:
    import os

    from . import messages

    parser = argparse.ArgumentParser(
        prog="track message",
        description="Land a message on an item for the next agent session in "
        "its repository (track inbox --session delivers it). Without TEXT, "
        "the editor asks for it.",
    )
    parser.add_argument("key", help="project/ticket, a project, or a remote key")
    parser.add_argument("text", nargs="?", default="")
    a = parser.parse_args(argv)
    store = Store(actor="user")
    if a.key in store.projects():
        row = store.item(store.item_id(a.key, ""))
    else:
        row = messages.item_for(store, "", a.key)
    text = a.text or messages.compose(store, row["id"], os.environ.get("EDITOR", "vi"))
    if not text:
        print("no message sent")
        return
    ref = messages.post(store, row["id"], text)
    print(f"{ref} on {messages.where(row)}")


@command("react")
def react_command(argv: list[str]) -> None:
    from . import bus

    parser = argparse.ArgumentParser(
        prog="track react",
        description="Fetch again what an agent's tool call touched; "
        "bin/track-bus-hook starts it. Each line goes to sync.log.",
    )
    parser.add_argument("--key", action="append", default=[], help="URL or key")
    parser.add_argument("--repo", default="", help="the pushed repository")
    parser.add_argument("--branch", action="append", default=[])
    a = parser.parse_args(argv)

    def say(line: str) -> None:
        stamp = datetime.datetime.now().isoformat(timespec="seconds")
        print(f"{stamp} {line}", flush=True)

    fetched: list[str] = []
    for line in bus.react(a.key, a.repo, a.branch, fetched=fetched):
        say(line)
    # Then watch what is merging or running, so the merge shows unasked.
    from . import config
    from .store import Store

    store = Store(actor="react")
    try:
        bus.watch_merges(store, config.load(), fetched, say=say)
    finally:
        store.close()


@command("inbox")
def inbox_command(argv: list[str]) -> None:
    from . import inbox

    inbox.main(argv)


@command("wait")
def wait_command(argv: list[str]) -> None:
    from . import waiter

    waiter.main(argv)


def here(store: Store, path: str | None, as_json: bool) -> str:
    """cwd → identity → project → the branch's item, briefly."""
    import json
    import os

    from . import config
    from .here import resolve

    found = resolve(store, config.load(), path or os.getcwd())
    if found.project is None:
        return ""
    if as_json:
        data = json.loads(text.as_json(store, [found.project]))[0]
        data.update(
            identity=found.identity.name if found.identity else "",
            branch=found.branch,
            ticket=found.ticket,
        )
        return json.dumps(data, ensure_ascii=False, indent=2)
    if found.project in store.retired():
        return retired_line(found.project)
    lines = [text.brief(store, store.load(found.project))]
    if found.ticket:
        plan = store.load(found.project)
        lines.append(
            f"  this branch ({found.branch}) is {found.ticket}: "
            f"{plan.states()[found.ticket]} — {plan.row(found.ticket).get('item', '')}"
        )
    return "\n".join(lines)


def retired_line(name: str) -> str:
    return f"{name}: retired (track_revive brings it back)"


def kick(store: Store) -> None:
    """Starts a background sync when the last is old; never waits on it."""
    from . import config, sync

    try:
        sync.kick(store, config.load(), force=False, age=sync.STARTUP_AGE)
    except (OSError, ValueError) as error:
        print(f"track: no sync: {error}", file=sys.stderr)


def snapshot(store: Store) -> None:
    """The day's first run backs the database up; a failure never stops it."""
    from . import backup

    try:
        backup.daily(store)
    except (OSError, DatabaseError) as error:
        print(f"track: no snapshot today: {error}", file=sys.stderr)


def print_one(store: Store, name: str) -> None:
    """track NAME, piped: a project's detail, or a catch-all tab's lines."""
    from . import config
    from .live import catch_identity, lines_of

    cfg = config.load()
    catch = None
    if name not in store.projects():
        catch = catch_identity(cfg, name)
    if catch is not None:
        from . import tabs

        for line in lines_of(cfg, tabs.catch_groups(store, cfg, catch)):
            if line.ticket:
                key = line.where or line.ticket
                print(f"{line.glyph}  {key}  {line.text}")
    elif name in store.retired():
        print(retired_line(name))
    else:
        print(text.detail(store, store.load(name)))


def main(argv: list[str] | None = None, store: Store | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv and argv[0] in COMMANDS:
            COMMANDS[argv[0]](argv[1:])
            return
        run(argv, store)
    except (ValueError, OSError) as error:  # TrackError is a ValueError
        print(f"track: {error}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        pass


def run(argv: list[str], store: Store | None) -> None:
    parser = argparse.ArgumentParser(
        prog="track",
        description="Plans, decisions and handoffs in one sqlite file. In a "
        "terminal it opens the live view; piped, it prints terse text. Changes go "
        "through the live view or the track MCP server. Other commands: "
        + ", ".join(sorted(COMMANDS)),
    )
    parser.add_argument(
        "project",
        nargs="*",
        help="open these projects (or catch-all tabs) directly, together",
    )
    parser.add_argument(
        "--here",
        metavar="PATH",
        nargs="?",
        const="",
        help="print the project of the current (or given) folder, briefly",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--plain", action="store_true", help="text even in a terminal")
    parser.add_argument(
        "--buried",
        action="store_true",
        help="show buried items (the live view; piped, list them)",
    )
    parser.add_argument(
        "--refresh",
        type=refresh_interval,
        default=1.0,
        metavar="SECONDS",
        help="live view reload interval (default: 1)",
    )
    a = parser.parse_args(argv)
    store = store or Store()
    snapshot(store)
    if a.here is not None:
        kick(store)
        printed = here(store, a.here or None, a.json)
        if printed:
            print(printed)
        return
    wanted: list[str] = a.project
    a.project = wanted[0] if len(wanted) == 1 else None
    if a.project and a.project not in store.projects():
        from . import config, show
        from . import remote as rem

        found = rem.find(store, a.project)
        if found is not None:
            cfg = config.load()
            print(
                json.dumps(show.as_dict(store, cfg, found), ensure_ascii=False)
                if a.json
                else show.detail(store, cfg, found)
            )
            return
    names = wanted or store.projects()
    interactive = not a.plain and sys.stdin.isatty() and sys.stdout.isatty()
    if a.buried and not interactive and not a.json:
        from . import remote as rem

        graves = rem.buried(store)
        for row in store.items.live():
            if row["id"] in graves:
                print(f"{rem.name_of(row)}  {row['state']}  {row['title']}")
        return
    if a.json:
        print(text.as_json(store, names))
    elif interactive:
        from .live import live_view

        live_view(store, wanted, a.refresh, a.buried)
    elif wanted:
        from . import config
        from .live import catch_identity

        cfg = config.load()
        for name in wanted:
            if name not in store.projects() and catch_identity(cfg, name) is None:
                store.load(name)  # says there is no such project
        for at, name in enumerate(wanted):
            if at:
                print()
            print_one(store, name)
    elif not names:
        print("no projects yet")
    else:
        retired = store.retired()
        for name in names:
            if name in retired:
                print(retired_line(name))
            else:
                print(text.summary(store.load(name), store=store))
