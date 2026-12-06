"""The sessions strip at the end of NOW: what each agent session does,
where, since when, what it hears about, and what looks wrong."""

from __future__ import annotations

import datetime
import io
import json
import subprocess
import time
from pathlib import Path

from rich.console import Console

from track import bus, inbox, sessions
from track.tabs import Tab
from track.tui.app import App, Sessions, Tabs
from track.tui.model import NowLine, Snapshot
from track.tui.render import PLAIN


def claude(cwd: Path, session: str, **more: object) -> dict:
    return {
        "session_id": session,
        "transcript_path": f"/home/x/.claude/projects/p/{session}.jsonl",
        "cwd": str(cwd),
        "hook_event_name": "PostToolUse",
        **more,
    }


def test_doing_names_the_tool_call_in_one_line(tmp_path: Path) -> None:
    def doing(**more: object) -> str:
        return sessions.doing_of(claude(tmp_path, "s", **more))

    assert doing(tool_name="Bash", tool_input={"command": "pytest -q"}) == (
        "Bash: pytest -q"
    )
    edited = {"file_path": str(tmp_path / "track/x.py")}
    assert doing(tool_name="Edit", tool_input=edited) == "Edit track/x.py"
    assert doing(tool_name="shell", tool_input={"command": ["git", "status"]}) == (
        "shell: git status"
    )
    assert doing(prompt="fix the strip\nand more") == "“fix the strip”"
    assert (
        doing(tool_name="mcp__track__track_set", tool_input={"id": "a"})
        == "track.track_set a"
    )
    assert len(doing(tool_name="Bash", tool_input={"command": "x" * 500})) == 100
    assert doing() == ""


def test_the_tool_hook_sets_doing_at_most_every_30_seconds(store, tmp_path) -> None:
    session = f"doing-{time.time_ns()}"
    first = claude(tmp_path, session, tool_name="Bash", tool_input={"command": "ls"})
    bus.news(first, store.path)
    assert sessions.get(store, session)["doing"] == "Bash: ls"
    second = claude(tmp_path, session, tool_name="Bash", tool_input={"command": "pwd"})
    bus.news(second, store.path)
    assert sessions.get(store, session)["doing"] == "Bash: ls"
    sessions.moved(session, time.time() - 31)
    bus.news(second, store.path)
    assert sessions.get(store, session)["doing"] == "Bash: pwd"


def test_a_prompt_sets_doing_at_once(store, tmp_path) -> None:
    session = f"prompt-{time.time_ns()}"
    payload = claude(tmp_path, session, hook_event_name="UserPromptSubmit")
    sessions.moved(session)  # a tool call just now does not hold a prompt back
    inbox.hook(store, json.dumps(payload | {"prompt": "retire th04"}))
    assert sessions.get(store, session)["doing"] == "“retire th04”"


def stamp(minutes_ago: float) -> str:
    then = datetime.datetime.now() - datetime.timedelta(minutes=minutes_ago)
    return then.isoformat(timespec="seconds")


def put(store, id: str, cwd: Path, minutes: float, **more: object) -> None:
    """A session row as the hooks leave it, last active minutes ago."""
    row = {
        "id": id,
        "harness": "claude",
        "agent": "kuu",
        "pid": None,
        "cwd": str(cwd),
        "pane": "%3",
        "status": "working",
        "doing": "",
        "started": stamp(minutes),
        "last_active": stamp(minutes),
        **more,
    }
    names = ", ".join(row)
    marks = ", ".join("?" * len(row))
    store.db.execute(
        f"INSERT INTO sessions ({names}) VALUES ({marks})", tuple(row.values())
    )


def test_the_strip_says_what_each_session_does_and_what_looks_wrong(
    store, tmp_path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    store.create("refactors", [str(repo)], owner="kuu")
    put(store, "busy", repo, 2, doing="Bash: pytest -q")
    put(store, "stuck", repo, 45)
    put(store, "lost", tmp_path, 5, status="idle")
    put(store, "koko", repo, 1, harness="codex", agent="koko", status="idle")
    put(store, "over", repo, 10, status="ended")
    put(store, "long-over", repo, 90, status="ended")
    found = {line.id: line for line in sessions.strip(store)}
    assert list(found) == ["busy", "stuck", "koko", "lost", "over"]
    busy = found["busy"]
    assert (busy.status, busy.minutes, busy.doing) == ("working", 2, "Bash: pytest -q")
    assert busy.scope == ("refactors",)
    assert busy.warnings == ()
    assert found["stuck"].warnings == ("no tool call for 45m",)
    assert found["lost"].warnings == ("no scope",)
    assert "no thread: cannot be woken" in found["koko"].warnings
    assert found["over"].status == "gone"
    assert busy.label() == "🔵 kuu working 2m"


def test_a_dead_process_makes_the_session_gone(store, tmp_path) -> None:
    dead = subprocess.Popen(["true"])
    dead.wait()
    put(store, "dead", tmp_path, 3, pid=dead.pid)
    assert [line.status for line in sessions.strip(store)] == ["gone"]


def strip_app(went: list[str]) -> App:
    console = Console(theme=PLAIN, file=io.StringIO(), width=120, height=20)
    snapshots = {"mine": Snapshot("mine", [], 0, 0, identity="private")}
    lines = [NowLine("🔴", "priv", "mine", "a", "review it", "3h", True)]
    found = [
        sessions.Strip(
            "s1", "kuu", "claude", "%3", "working", 2, "Bash: pytest -q", ("mine",)
        ),
        sessions.Strip(
            "s2",
            "koko",
            "codex",
            "%7",
            "idle",
            75,
            "",
            (),
            ("no scope", "no thread: cannot be woken"),
            window="2:koko",
        ),
    ]
    listed = [
        Tab("NOW", "now", count=1),
        Tab("mine", "project", "private", "kuu", ("mine",), agent=found[0].label()),
    ]

    def goto(line: sessions.Strip) -> str:
        went.append(line.pane)
        return f"went to {line.agent}"

    app = App(
        console,
        1,
        lambda: [],
        snapshots.__getitem__,
        lambda project, ticket: "",
        None,
        None,
        now=lambda identity: list(lines),
        tabs=Tabs(
            lambda: list(listed),
            lambda tab: [],
            lambda tab: snapshots[tab.name],
            lambda project, ticket: project,
        ),
        sessions=Sessions(lambda: list(found), goto),
    )
    app.reload_if_due()
    return app


def render(app: App) -> str:
    app.console.file = io.StringIO()
    app.console.print(app.layout())
    return app.console.file.getvalue()  # type: ignore[attr-defined]


def test_now_ends_with_the_sessions_strip(tmp_path) -> None:
    screen = render(strip_app([]))
    assert "── SESSIONS" in screen
    assert "🔵 kuu  %3     working  2m  mine  Bash: pytest -q" in screen
    assert "⚪ koko 2:koko idle     1h  —  ⚠ no scope; no thread: cannot be woken" in (
        screen
    )


def test_enter_or_gw_on_a_session_line_selects_its_window() -> None:
    went: list[str] = []
    app = strip_app(went)
    app.key("j")
    app.key("enter")
    assert went == ["%3"]
    assert app.message == "went to kuu"
    app.key("j")
    app.key("g")
    app.key("w")
    assert went == ["%3", "%7"]


def test_g_stays_a_prefix_on_a_session_line() -> None:
    went: list[str] = []
    app = strip_app(went)
    app.key("G")
    assert app.chosen_strip() is not None
    app.key("g")
    app.key("g")
    assert app.chosen == 0 and went == []
    app.key("G")
    app.key("g")
    app.key("t")
    assert app.tab_at == 1 and went == []


def test_the_tab_header_shows_its_owners_session() -> None:
    app = strip_app([])
    assert "mine kuu" in render(app)
    app.key("tab")
    screen = render(app)
    assert "mine 🔵 kuu working 2m" in screen
    assert "SESSIONS" not in screen


def test_the_owners_session_is_the_one_that_hears_about_the_tab() -> None:
    def line(id: str, agent: str, scope: tuple[str, ...]) -> sessions.Strip:
        return sessions.Strip(id, agent, "claude", "", "idle", 4, "", scope)

    found = [line("a", "koko", ("th04",)), line("b", "kuu", ("other",))]
    assert sessions.owner_line(found, "kuu", ("th04",)) == ""
    found.append(line("c", "kuu", ("th04",)))
    assert sessions.owner_line(found, "kuu", ("th04", "tr05")) == "⚪ kuu idle 4m"
