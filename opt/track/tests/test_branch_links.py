"""A PR's branch names tickets only in projects that hold the PR's repo.

screeninfo's pr/release linked shot's release ticket: both projects belong
to one identity, and the branch's last part matched a slug in each.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from support import Store, seed
from track import config
from track import remote as rem
from track.connectors import RemoteItem

CFG = config.parse(
    {
        "identity": {"private": {"short": "priv"}},
        "connector": {"gh": {"identity": "private", "kind": "github"}},
    }
)
GITHUB = CFG.connectors["gh"]
PLAN = "| id | parent | item | size | status |\n|---|---|---|---|---|\n"


def pr(repo: str, branch: str) -> RemoteItem:
    return RemoteItem(
        "mr",
        f"{repo}#115",
        "Release 0.9.0",
        f"https://github.com/{repo}/pull/115",
        "merged",
        "2026-12-17T10:00:00Z",
        ref=f"{repo.split('/')[-1]}#115",
        mr={"state": "merged", "source_branch": branch, "target_branch": "main"},
    )


def clone(root: Path, name: str, remote: str) -> str:
    path = root / name
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(
        ["git", "-C", str(path), "remote", "add", "origin", remote], check=True
    )
    return str(path)


@pytest.fixture
def projects(store: Store, tmp_path: Path) -> Store:
    rem.repo_forges.cache_clear()
    seed(
        store,
        "screeninfo",
        "# screeninfo\n\n" + PLAN + "| release | | Release 0.9.0 | S | done |\n",
        [clone(tmp_path, "screeninfo", "git@github.com:rr-/screeninfo.git")],
    )
    seed(
        store,
        "shot",
        "# shot\n\n" + PLAN + "| release | | Release 2.2 | S | todo |\n",
        [clone(tmp_path, "shot", "https://github.com/rr-/shot")],
    )
    seed(store, "loose", "# loose\n\n" + PLAN + "| release | | R | S | todo |\n")
    store.db.execute("UPDATE items SET identity = 'private'")
    return store


def linked(store: Store, item: int) -> set[str]:
    return {
        f"{store.item(i)['project']}/{store.item(i)['slug']}"
        for i in rem.graph(store).of(item)
    }


def test_the_branch_links_only_the_project_holding_the_repo(projects: Store) -> None:
    item, _ = rem.write(projects, CFG, GITHUB, pr("rr-/screeninfo", "pr/release"))
    # loose has no repos, so nothing rules it out.
    assert linked(projects, item) == {"screeninfo/release", "loose/release"}


def test_a_pr_of_another_repo_links_no_project_with_repos(projects: Store) -> None:
    item, _ = rem.write(projects, CFG, GITHUB, pr("rr-/other", "pr/release"))
    assert linked(projects, item) == {"loose/release"}
