"""The Stop hook's context rule: write status before auto-compaction."""

from __future__ import annotations

import datetime
import json
import subprocess
from pathlib import Path

import pytest

from support import Store, seed
from track import changes, config, stophook

PLAN = """# demo

| id | parent | item | size | status |
|----|--------|------|------|--------|
| a  |        | A    | M    | wip    |
"""

BIG = stophook.CONTEXT_NOTE_AT + 10_000
SMALL = stophook.CONTEXT_NOTE_AT - 100_000


def utc(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture
def repo(tmp_path: Path, store: Store) -> Path:
    """A git repository on the ticket's branch, tracked as project demo."""
    path = tmp_path / "work" / "repo"
    path.mkdir(parents=True)
    subprocess.run(["git", "-C", str(path), "init", "-q", "-b", "pr/a"], check=True)
    seed(store, "demo", PLAN, repos=[str(path)])
    return path


@pytest.fixture
def cfg(tmp_path: Path) -> config.Config:
    return config.parse({"identity": {"private": {"dirs": [str(tmp_path)]}}})


def transcript(
    path: Path, contexts: list[int], start: datetime.datetime | None = None
) -> Path:
    """A session that read these contexts, one request a minute from start
    (by default so that the last was a moment ago), after the user wrote."""
    if start is None:
        start = datetime.datetime.now().astimezone() - datetime.timedelta(
            minutes=len(contexts)
        )
    lines = [{"type": "user", "timestamp": utc(start), "message": {"content": "go"}}]
    for n, tokens in enumerate(contexts):
        lines.append(
            {
                "type": "assistant",
                "timestamp": utc(start + datetime.timedelta(minutes=n, seconds=30)),
                "message": {
                    "usage": {
                        "input_tokens": 5,
                        "cache_creation_input_tokens": 1_000,
                        "cache_read_input_tokens": tokens - 1_005,
                    }
                },
            }
        )
    file = path / "session.jsonl"
    file.write_text("".join(json.dumps(line) + "\n" for line in lines))
    return file


def verdict(store: Store, cfg: config.Config, repo: Path, file: Path) -> str | None:
    event = {"cwd": str(repo), "transcript_path": str(file)}
    return stophook.verdict(event, store, cfg)


def test_a_full_context_asks_for_status_once(
    tmp_path: Path, store: Store, cfg: config.Config, repo: Path
) -> None:
    file = transcript(tmp_path, [SMALL, BIG, BIG])
    reason = verdict(store, cfg, repo, file) or ""
    assert f"context is at {BIG // 1000}k" in reason
    assert "a's status with track_note kind=status" in reason
    event = {"cwd": str(repo), "transcript_path": str(file), "stop_hook_active": True}
    assert stophook.verdict(event, store, cfg) is None


def test_status_written_after_the_context_filled_lets_it_stop(
    tmp_path: Path, store: Store, cfg: config.Config, repo: Path
) -> None:
    file = transcript(tmp_path, [SMALL, BIG])
    with store.atomic():
        changes.note(store, store.load("demo"), "a", "at the tests", "status")
    assert verdict(store, cfg, repo, file) is None


def test_a_context_below_the_mark_lets_it_stop(
    tmp_path: Path, store: Store, cfg: config.Config, repo: Path
) -> None:
    assert verdict(store, cfg, repo, transcript(tmp_path, [SMALL, SMALL])) is None


def test_a_compaction_starts_the_count_again(
    tmp_path: Path, store: Store, cfg: config.Config, repo: Path
) -> None:
    file = transcript(tmp_path, [BIG, SMALL])
    assert verdict(store, cfg, repo, file) is None
    size, since = stophook.filled(
        [json.loads(line) for line in file.read_text().splitlines()]
    )
    assert (size, since) == (SMALL, None)


def test_status_from_before_the_context_filled_does_not_count(
    tmp_path: Path, store: Store, cfg: config.Config, repo: Path
) -> None:
    with store.atomic():
        changes.note(store, store.load("demo"), "a", "old", "status")
    later = datetime.datetime.now().astimezone() + datetime.timedelta(seconds=1)
    file = transcript(tmp_path, [SMALL, BIG], start=later)
    assert verdict(store, cfg, repo, file) is not None
