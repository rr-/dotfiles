"""Proof that news reached a Claude session, or it goes back to unread.

The inbox marks lines seen as it prints them, but printing is not
delivering: Claude Code has dropped a Stop hook's wake (asyncRewake) now
and then, and a hook's context can be lost too, and the marked lines were
then never seen by anyone. So each delivery carries a tag, `#` and six hex
digits, in its head line, and is noted here with the keys it marked. Once
GRACE has passed, the tag must be in the session's transcript; when it is
not, the keys go back to unread and the session's next look prints them
again.

Codex sessions are not checked: codex queue says whether it delivered.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

GRACE = 20.0  # seconds a delivery has to show up in the transcript
TAIL = 8 << 20  # bytes of the transcript searched, from its end


def tag() -> str:
    return secrets.token_hex(3)


def tagged(head: str, mark: str) -> str:
    """The head line naming its delivery: (track inbox #a1b2c3)."""
    return head.replace("(track inbox", f"(track inbox #{mark}", 1)


def sent_file(seen: Path) -> Path:
    return seen.with_suffix(".sent")


def note(seen: Path, before: bytes, mark: str, at: float | None = None) -> None:
    """Notes a delivery: the keys the seen file gained since before."""
    old = set(before.decode().split("\n"))
    keys = [k for k in seen.read_text().split("\n") if k and k not in old]
    if not keys:
        return
    entry = {"at": time.time() if at is None else at, "tag": mark, "keys": keys}
    with sent_file(seen).open("a") as out:
        out.write(json.dumps(entry) + "\n")


def delivered(transcript: str, mark: str) -> bool:
    """Whether the transcript holds the tag; an unreadable one counts as
    delivered, since there is nothing to check against."""
    try:
        with open(transcript, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - TAIL))
            return f"#{mark}".encode() in handle.read()
    except OSError:
        return True


def check(seen: Path, transcript: str, now: float | None = None) -> list[str]:
    """Settles the deliveries older than GRACE: those missing from the
    transcript put their keys back to unread. Gives the keys put back.
    The caller holds the session's delivery lock."""
    path = sent_file(seen)
    if not path.exists():
        return []
    now = time.time() if now is None else now
    keep, lost = [], []
    for line in path.read_text().splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if now - entry["at"] < GRACE:
            keep.append(line)
        elif transcript and not delivered(transcript, entry["tag"]):
            lost += entry["keys"]
    if lost and seen.exists():
        gone = set(lost)
        left = [k for k in seen.read_text().split("\n") if k and k not in gone]
        seen.write_text("".join(f"{k}\n" for k in left))
    if keep:
        path.write_text("".join(f"{line}\n" for line in keep))
    else:
        path.unlink(missing_ok=True)
    return lost


def check_later(session: str, delay: float = GRACE + 5) -> None:
    """Starts a process that settles the session's deliveries after delay,
    for a wake: the waiter has exited, and an idle session looks again
    only at the user's next prompt."""
    root = str(Path(__file__).resolve().parent.parent)
    code = (
        "import sys, time; time.sleep(float(sys.argv[2]));"
        " from track import receipts; receipts.settle(sys.argv[1])"
    )
    with open(os.devnull, "rb") as null_in, open(os.devnull, "wb") as null_out:
        subprocess.Popen(
            [sys.executable, "-c", code, session, str(delay)],
            stdin=null_in,
            stdout=null_out,
            stderr=null_out,
            start_new_session=True,
            env={**os.environ, "PYTHONPATH": root},
        )


def settle(session: str) -> None:
    """check for one session, from its row; a lost wake is logged."""
    from . import inbox, sessions
    from .bus import log
    from .store import Store

    store = Store(actor="track")
    try:
        row = sessions.get(store, session)
        if row is None or row["harness"] != "claude":
            return
        seen = inbox.session_file(session)
        with inbox.delivery_lock(session):
            lost = check(seen, str(row["transcript"] or ""))
        if lost:
            forget(store, session)
            log(f"wait: {session}: {len(lost)} lines never arrived; unread again")
    finally:
        store.close()


def forget(store, session: str) -> None:  # type: ignore[no-untyped-def]
    """The session looks at every event again: lines put back to unread
    would otherwise wait behind news()'s gate for the next event."""
    store.db.execute("UPDATE sessions SET last_event = 0 WHERE id = ?", (session,))
