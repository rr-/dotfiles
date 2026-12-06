from __future__ import annotations

import io
import json
import re
from contextlib import redirect_stderr
from pathlib import Path

import pytest
from test_sessions import PLAN, claude, git

from support import seed
from track import inbox, messages, receipts, sessions, waiter


@pytest.fixture
def session(store, tmp_path, monkeypatch):  # type: ignore[no-untyped-def]
    """An idle Claude session c1 in demo's repository, with its transcript."""
    monkeypatch.setenv("TRACK_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("TRACK_AGENT", raising=False)
    monkeypatch.setattr(receipts, "check_later", lambda session: None)
    monkeypatch.setattr(sessions, "alive", lambda row: True)
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "f").write_text("x")
    git(repo, "add", "f")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "x")
    seed(store, "demo", PLAN, repos=[str(repo)])
    transcript = tmp_path / "c1.jsonl"
    transcript.write_text("")

    def hook(event: str = "UserPromptSubmit") -> str:
        payload = claude(event, repo, transcript_path=str(transcript))
        out = inbox.hook(store, json.dumps(payload), event)
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""

    hook("SessionStart")
    hook()
    sessions.set_status(store, "c1", "idle")
    return hook, transcript


def tag_of(text: str) -> str:
    found = re.search(r"\(track inbox #([0-9a-f]{6})", text)
    assert found, text
    return found[1]


def age(seen: Path, by: float) -> None:
    """Moves every noted delivery back in time by seconds."""
    path = receipts.sent_file(seen)
    entries = [json.loads(line) for line in path.read_text().splitlines()]
    path.write_text(
        "".join(json.dumps({**e, "at": e["at"] - by}) + "\n" for e in entries)
    )


def wake(store) -> tuple[int, str]:  # type: ignore[no-untyped-def]
    err = io.StringIO()
    with redirect_stderr(err):
        code = waiter.wait(store, "c1", 0, limit=5, sleep=lambda _: None)
    return code, err.getvalue()


def test_a_wake_claude_code_dropped_comes_back(store, session) -> None:
    # The waiter marked a review comment seen and printed it, Claude Code
    # never woke the agent, and the comment was lost.
    hook, transcript = session
    messages.post(store, store.item_id("demo", "a"), "start on a")
    code, err = wake(store)
    assert code == 2 and "start on a" in err
    seen = inbox.session_file("c1")
    receipts.check(seen, str(transcript))  # too soon to tell: kept
    age(seen, receipts.GRACE + 1)

    assert "start on a" in hook()  # not in the transcript: unread again


def test_a_wake_that_arrived_stays_read(store, session) -> None:
    hook, transcript = session
    messages.post(store, store.item_id("demo", "a"), "start on a")
    code, err = wake(store)
    assert code == 2
    transcript.write_text(json.dumps({"content": err}) + "\n")
    age(inbox.session_file("c1"), receipts.GRACE + 1)

    assert "start on a" not in hook()
    assert not receipts.sent_file(inbox.session_file("c1")).exists()


def test_lost_hook_context_comes_back_too(store, session) -> None:
    hook, transcript = session
    messages.post(store, store.item_id("demo", "a"), "start on a")
    first = hook()
    assert "start on a" in first
    tag_of(first)
    assert "start on a" not in hook()  # inside the grace: no repeat
    age(inbox.session_file("c1"), receipts.GRACE + 1)
    again = hook()
    assert "start on a" in again
    assert tag_of(again) != tag_of(first)


def test_settle_puts_back_what_never_arrived(store, session, tmp_path) -> None:
    _, transcript = session
    seen = inbox.session_file("c1")
    before = seen.read_bytes()
    seen.write_text(seen.read_text() + "review|1\nreview|2\n")
    receipts.note(seen, before, "abc123", at=0)
    receipts.note(seen, seen.read_bytes(), "def456", at=0)  # nothing new
    assert receipts.check(seen, str(transcript), now=100) == ["review|1", "review|2"]
    assert "review|1" not in seen.read_text()
