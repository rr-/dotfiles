"""track wait: tells an idle agent the news that should wake it.

The Stop hook starts it every time a turn ends; no model starts or re-arms
anything. It polls cheaply (the newest event id, then the session's unread
lines that wake, sessions.wakes) and stops when the session is active
again (last_active moved: a prompt or a tool call), when it ended
(SessionEnd), when a newer waiter took its place, or when the session is
gone: a Claude session's pid, a Codex rollout untouched for a day (Codex
hooks may run under its shared daemon, so its pid says nothing). A Claude
waiter also stops at its hook's timeout; a Codex one has none.

Before it delivers it takes the session's delivery lock, which the prompt
and tool hooks also take, and looks at last_active again, so a wake never
lands on a turn that has started.

- Claude Code (an async Stop hook with asyncRewake): the lines go to
  stderr and it exits 2, which wakes the agent with them.
- Codex (its Stop hook runs `track wait --detach`): it runs `codex queue`
  into the session's thread, with the session's CODEX_HOME, and exits.

Lines that ride along stay unread for the next turn.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from . import inbox, paths, receipts, sessions
from .store import Store

POLL = 2.0  # seconds between looks
LIMIT = 86000.0  # under the Stop hook's 86400 s timeout; idle longer is deaf
WAKE = "News for you from track while you were idle (track inbox):"


def waiter_file(session: str) -> Path:
    return inbox.session_file(session).with_suffix(".wait")


def claim(session: str) -> str:
    """This waiter replaces any older one of the session."""
    path = waiter_file(session)
    path.parent.mkdir(parents=True, exist_ok=True)
    mine = f"{os.getpid()} {time.time_ns()}"
    partial = path.with_name(path.name + f".{os.getpid()}")
    partial.write_text(mine)
    partial.replace(path)
    return mine


def still_mine(session: str, mine: str) -> bool:
    try:
        return waiter_file(session).read_text() == mine
    except OSError:
        return False


def queue(row: sqlite3.Row, text: str) -> bool:
    """Puts the news into the Codex thread; False when it could not."""
    if not row["thread"]:
        inbox_log(f"wait: {row['id']}: no Codex thread, cannot wake it")
        return False
    env = dict(os.environ, CODEX_HOME=row["codex_home"])
    args = [
        "codex",
        "-c",
        'cli_auth_credentials_store="file"',
        "queue",
        "--thread",
        row["thread"],
        "--message",
        text,
    ]
    try:
        done = subprocess.run(args, env=env, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        inbox_log(f"wait: codex queue: {error}")
        return False
    if done.returncode != 0:
        inbox_log(f"wait: codex queue: {done.stderr.strip()[:300]}")
    return done.returncode == 0


def inbox_log(line: str) -> None:
    from .bus import log

    log(line)


def wait(
    store: Store,
    session: str,
    poll: float = POLL,
    limit: float | None = None,
    deliver: Callable[[sqlite3.Row, str], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Waits for news that wakes the idle session; the exit code: 2 when
    it printed a Claude session's news to stderr, else 0."""
    row = sessions.get(store, session)
    seen = inbox.session_file(session)
    if row is None or row["status"] == "ended" or not seen.exists():
        return 0
    mine = claim(session)
    active = row["last_active"]
    keep = sessions.scope(store, row).keep
    checked = -1
    if limit is None:  # Codex: no hook timeout; its rollout's age ends it
        limit = LIMIT if row["harness"] == "claude" else float("inf")
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if not still_mine(session, mine):
            return 0
        row = sessions.get(store, session)
        if row is None or row["status"] == "ended" or row["last_active"] != active:
            return 0
        if not sessions.alive(row):
            sessions.set_status(store, session, "ended")
            return 0
        top = sessions.newest(store)
        if top != checked:
            checked = top
            with inbox.delivery_lock(session):
                row = sessions.get(store, session)
                if row is None or row["last_active"] != active:
                    return 0
                row = inbox.settled(store, row, seen)
                before = seen.read_bytes()
                lines = inbox.unseen(
                    store,
                    seen,
                    keep=lambda line: keep(line) and sessions.wakes(line),
                    since=row["started"],
                    fits=(cut := inbox.Cut(WAKE)),
                )
                if lines:
                    mark = receipts.tag()
                    text = inbox.context(lines, receipts.tagged(WAKE, mark), cut.left)
                    if row["harness"] == "claude" and deliver is None:
                        # A wake Claude Code drops goes back to unread.
                        receipts.note(seen, before, mark)
                        receipts.check_later(session)
                        print(text, file=sys.stderr)
                        return 2
                    if (deliver or queue)(row, text):
                        return 0
                    seen.write_bytes(before)  # not delivered: still unread
                    return 0
        sleep(poll)
    return 0


def detach(session: str) -> None:
    """Starts `track wait --session` on its own, for Codex's Stop hook,
    which must return at once."""
    root = Path(__file__).resolve().parents[1]
    log = paths.home() / "sync.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a") as out:
        subprocess.Popen(
            [sys.executable, str(root / "bin" / "track"), "wait", "--session", session],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
            start_new_session=True,
            close_fds=True,
        )


def main(argv: list[str] | None = None, store: Store | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="track wait",
        description="Wait for news that should wake an idle agent session and "
        "deliver it: Claude's on stderr with exit 2 (asyncRewake), Codex's "
        "with codex queue. Without --session it is a Stop hook (the hook's "
        "JSON on stdin) and marks the session idle first.",
    )
    parser.add_argument("--session", metavar="ID", help="the session to wake")
    parser.add_argument(
        "--detach", action="store_true", help="return at once, waiting on its own"
    )
    parser.add_argument("--poll", type=float, default=POLL, help="seconds")
    parser.add_argument(
        "--timeout",
        type=float,
        help=f"seconds (default: {LIMIT:.0f} for Claude, none for Codex)",
    )
    a = parser.parse_args(argv)
    store = store or Store()
    session = a.session
    if session is None:
        try:
            payload = inbox.payload_of(sys.stdin.read())
            inbox.session_file(str(payload.get("session_id") or ""))
        except ValueError:
            return
        with inbox.delivery_lock(str(payload["session_id"])):
            row = sessions.register(store, payload, status="idle", full=False)
        if row is None:
            return
        session = row["id"]
    if a.detach:
        detach(session)
        return
    sys.exit(wait(store, session, a.poll, a.timeout))
