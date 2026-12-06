"""Retiring a project: its tab, its items in NOW and its sessions' news
go, nothing is deleted, and reviving brings it back as it was."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path

import pytest
from test_strip import put

from support import seed
from track import changes, cli, config, sessions, tabs, tree
from track.model import TrackError

PLAN = """# th04

| id | parent | item | size | status |
|----|--------|------|------|--------|
| a  |        | A    | M    | review |
| b  |        | B    | M    | todo   |
"""


def project(store, repo: Path | None = None) -> None:
    seed(store, "th04", PLAN, repos=[str(repo)] if repo else None)
    store.db.execute(
        "UPDATE items SET owner = 'koko', state = 'hold', reason = 'wait',"
        " why = 'after th03' WHERE kind = 'project'"
    )


def in_now(store) -> bool:
    groups = tree.groups(store, config.DEFAULT)
    return any(n.project == "th04" for g in groups for n in g.nodes)


def claim(store) -> tuple:
    row = store.project_row("th04")
    return row["state"], row["reason"], row["why"]


def test_retiring_takes_the_tab_and_now_items_and_revive_brings_them_back(
    store,
) -> None:
    project(store)
    names = [t.name for t in tabs.tabs(store, config.DEFAULT)]
    assert "th04" in names
    assert tabs.tabs(store, config.DEFAULT)[0].count == 1
    assert in_now(store)

    said = changes.retire(store, "th04")
    assert said.startswith("th04: retired")
    assert claim(store) == ("none", "retired", "")
    listed = tabs.tabs(store, config.DEFAULT)
    assert "th04" not in [t.name for t in listed]
    assert listed[0].count == 0  # never counts in "need you now"
    assert not in_now(store)
    assert [r["slug"] for r in store.ticket_rows("th04")] == ["a", "b"]

    assert changes.revive(store, "th04") == "th04: revived, back as it was"
    assert claim(store) == ("hold", "wait", "after th03")
    assert "th04" in [t.name for t in tabs.tabs(store, config.DEFAULT)]
    assert changes.revive(store, "th04") == "th04: not retired"


def test_a_project_under_a_retired_one_is_retired_too(store) -> None:
    project(store)
    store.create("th04-qa", [], under="th04")
    changes.retire(store, "th04")
    assert store.retired() == {"th04", "th04-qa"}
    with pytest.raises(TrackError, match="revive th04"):
        changes.revive(store, "th04-qa")


def test_a_retired_projects_sessions_hear_nothing(store, tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    project(store, repo)
    put(store, "k", repo, 1, agent="koko")
    row = sessions.get(store, "k")
    assert sessions.scope(store, row).projects == {"th04"}
    changes.retire(store, "th04")
    found = sessions.scope(store, row)
    assert found.projects == frozenset() and not found.forges
    assert found.why == "retired: th04"
    changes.revive(store, "th04")
    assert sessions.scope(store, row).projects == {"th04"}


def test_plain_and_here_print_one_line_for_a_retired_project(
    store, tmp_path, monkeypatch
) -> None:
    repo = tmp_path / "priv" / "repo"
    repo.mkdir(parents=True)
    project(store, repo)
    (tmp_path / "config.toml").write_text(
        f'[identity.private]\nshort = "priv"\ndirs = ["{tmp_path / "priv"}"]\n'
    )
    monkeypatch.setenv("TRACK_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setattr(cli, "kick", lambda store: None)
    changes.retire(store, "th04")

    def run(*argv: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main([*argv], store)
        return out.getvalue()

    line = "th04: retired (track_revive brings it back)\n"
    assert run("--plain") == line
    assert run("th04", "--plain") == line
    assert run("--here", str(repo)) == line


def test_a_retired_projects_pull_requests_go_to_the_catch_all(store) -> None:
    from test_tabs import CFG

    store.create("trx", [])
    pull = {"source": "priv-github", "ext_key": "LostArtefacts/TRX#12", "id": 0}
    assert tabs.Router(store, CFG).project(pull) == "trx"
    changes.retire(store, "trx")
    router = tabs.Router(store, CFG)
    assert router.project(pull) is None
    assert router.tab(pull | {"identity": "private"}) == "misc"
    assert "trx" not in [t.name for t in tabs.tabs(store, CFG)]


def test_the_tools_retire_revive_and_say_a_write_landed_on_a_retired_project() -> None:
    mcp = pytest.importorskip("track.mcp")
    for name in mcp.store.projects():
        mcp.store.remove(name)
    seed(mcp.store, "th04", PLAN)
    assert mcp.track_retire("th04").startswith("th04: retired")
    assert mcp.track_projects() == "th04: retired"
    said = mcp.track_set("b", "done", project="th04")
    assert said.endswith("(note: th04 is retired; track_revive brings it back)")
    assert mcp.store.ticket_rows("th04")[1]["state"] == "done"
    assert mcp.track_revive("th04") == "th04: revived, back as it was"
    assert "retired" not in mcp.track_set("b", "todo", project="th04")
