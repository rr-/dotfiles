"""Recommended actions: the verbs a state implies, and running them."""

from __future__ import annotations

import dataclasses
import io
import json
import os
from typing import Any

import pytest
from rich.console import Console
from test_remote import mr as nh_mr

from support import seed
from track import actions, changes, config, messages
from track import remote as rem
from track import state as states
from track.adapters import gitlab
from track.connectors import RemoteItem
from track.live import now_lines, with_verb
from track.model import TrackError
from track.tui.app import Actions, App
from track.tui.model import NowLine, Ticket
from track.tui.render import PLAIN, NowTree, action_panel, task_table

CFG = config.parse(
    {
        "identity": {"private": {"short": "priv"}},
        "connector": {
            "priv-gitlab": {"identity": "private", "kind": "gitlab", "access": "write"},
            "priv-github": {"identity": "private", "kind": "github"},
        },
    }
)
GITLAB = CFG.connectors["priv-gitlab"]
GITHUB = CFG.connectors["priv-github"]
PLAN = """# demo

| id | parent | item | size | status |
|----|--------|------|------|--------|
| a  |        | Write the cases | M | todo |
"""


def mr(key: str = "group/repo!12", **facts: Any) -> RemoteItem:
    data = {
        "state": "open",
        "pipeline": "success",
        "pipeline_id": 77,
        "approved": True,
        "approved_by": ["ana"],
        "role": ["author"],
        "me": "dash",
        "author": "dash",
        "reviewers": ["ana"],
        "head_sha": "abc123",
        "target_branch": "main",
        "project_id": 5,
        "iid": 12,
        **facts,
    }
    url = "https://gitlab.com/group/repo/-/merge_requests/12"
    return RemoteItem("mr", key, "Add the cases", url, data["state"], "", mr=data)


def pr(**facts: Any) -> RemoteItem:
    data = {
        "state": "open",
        "pipeline": "success",
        "approved": True,
        "approved_by": ["ana"],
        "role": ["author"],
        "me": "dash",
        "author": "dash",
        "head_sha": "def456",
        **facts,
    }
    url = "https://github.com/Cirno-Labs/cases/pull/2"
    return RemoteItem("mr", "Cirno-Labs/cases#2", "Add", url, "open", "", mr=data)


def item(store, connector, found: RemoteItem):
    rem.write(store, CFG, connector, found)
    return rem.by_key(store, connector.name, found.ext_key)


def verbs(store, row) -> list[str]:
    return [c.verb for c in actions.of_item(store, CFG, row)]


class Fake:
    """A forge adapter's HTTP layer that answers and remembers; nothing
    reaches the network."""

    def __init__(self, answers: dict[tuple[str, str], Any] | None = None) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.answers = answers or {}

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, json.loads(body) if body else None))
        path = url.split("?")[0]
        return 200, {}, self.answers.get((method, path), {})


def test_each_red_state_has_its_verb_first(store) -> None:
    merge = item(store, GITLAB, mr())
    ci = item(store, GITLAB, mr("group/repo!13", pipeline="failed"))
    clash = item(store, GITLAB, mr("group/repo!14", conflicts=True))
    assert verbs(store, merge)[0] == "merge"
    assert verbs(store, ci)[:2] == ["retry", "fix ci"]
    assert verbs(store, clash)[0] == "rebase"
    # A forge item always opens in the browser, last.
    assert verbs(store, merge)[-1] == "browse"


def test_a_read_only_connector_cannot_merge(store) -> None:
    row = item(store, GITHUB, pr())
    merge = actions.of_item(store, CFG, row)[0]
    assert merge.verb == "merge" and not merge.ready
    assert "read access, not write" in merge.unavailable
    with pytest.raises(TrackError):
        actions.run(store, CFG, merge, adapter=lambda c: pytest.fail("no forge"))


def test_github_cannot_retry_a_pipeline(store) -> None:
    cfg = config.parse(
        {
            "identity": {"private": {"short": "priv"}},
            "connector": {
                "priv-github": {
                    "identity": "private",
                    "kind": "github",
                    "access": "write",
                }
            },
        }
    )
    rem.write(store, cfg, cfg.connectors["priv-github"], pr(pipeline="failed"))
    row = rem.by_key(store, "priv-github", "Cirno-Labs/cases#2")
    retry = actions.of_item(store, cfg, row)[0]
    assert retry.verb == "retry"
    assert retry.unavailable == "github can't retry"


def test_merge_runs_through_the_adapter_at_the_seen_head(store) -> None:
    row = item(store, GITLAB, mr())
    fake = Fake({("PUT", "https://gitlab.com/api/v4/projects/5/merge_requests/12/merge"): {"state": "merged"}})  # fmt: skip
    merge = actions.of_item(store, CFG, row)[0]
    said = actions.run(
        store, CFG, merge, adapter=lambda c: gitlab.Adapter(c, "t", request=fake)
    )
    assert said == "group/repo!12: merged"
    assert fake.calls == [
        (
            "PUT",
            "https://gitlab.com/api/v4/projects/5/merge_requests/12/merge",
            {"sha": "abc123"},
        )
    ]
    event = store.events.of(row["id"], ("action",))[-1]
    assert json.loads(event["payload"])["verb"] == "merge"


def test_retry_posts_to_the_newest_pipeline(store) -> None:
    row = item(store, GITLAB, mr(pipeline="failed"))
    fake = Fake()
    retry = actions.of_item(store, CFG, row)[0]
    said = actions.run(
        store, CFG, retry, adapter=lambda c: gitlab.Adapter(c, "t", request=fake)
    )
    assert said.endswith("pipeline 77 retried")
    assert fake.calls[0][:2] == (
        "POST",
        "https://gitlab.com/api/v4/projects/5/pipelines/77/retry",
    )


def test_a_reviewer_needs_a_suggestion(store) -> None:
    row = item(store, GITLAB, mr(reviewers=[], approved=False))
    found = actions.of_item(store, CFG, row)[0]
    assert found.verb == "reviewer"
    assert found.unavailable == "no reviewer to suggest"


def register(store, agent: str, status: str) -> None:
    with store.atomic():
        store.db.execute(
            "INSERT INTO sessions (id, harness, agent, pid, status, started,"
            " last_active) VALUES (?, 'claude', ?, ?, ?, '2026-12-06', '2026-12-06')",
            (f"s-{agent}-{status}", agent, os.getpid(), status),
        )


def test_dispatch_hands_the_rebase_to_the_owner(store) -> None:
    seed(store, "demo", PLAN)
    with store.atomic():
        changes.set_owner(store, "demo", "koko")
    row = item(store, GITLAB, mr(conflicts=True))
    rem.link(store, "group/repo!12", "demo/a")
    rebase = actions.of_item(store, CFG, row)[0]
    said = actions.run(store, CFG, rebase)
    assert said.endswith("for koko · koko: no session")
    thread = messages.waiting(store)[row["id"]]
    assert "conflicts with main" in thread["messages"][0]["text"]
    assert states.of_row(store, CFG, row).word == "agent"
    assert states.of_row(store, CFG, row).reason == "reply"


def test_dispatch_names_a_live_owner(store) -> None:
    seed(store, "demo", PLAN)
    with store.atomic():
        changes.set_owner(store, "demo", "koko")
    register(store, "koko", "idle")
    row = store.item(store.item_id("demo", "a"))
    implement = actions.of_item(store, CFG, row)[0]
    assert implement.verb == "implement"
    said = actions.run(store, CFG, implement)
    assert said.endswith("on demo/a for koko")
    assert actions.state_of(store, CFG, row).reason == "reply"


def test_implement_only_while_the_owner_is_free(store) -> None:
    seed(store, "demo", PLAN)
    row = store.item(store.item_id("demo", "a"))
    assert verbs(store, row) == []  # the user's own project: nobody to hand it
    with store.atomic():
        changes.set_owner(store, "demo", "koko")
    register(store, "koko", "working")
    assert verbs(store, row) == []


def test_a_draft_asks_for_a_reply_and_does_not_post(store) -> None:
    row = item(store, GITLAB, mr(threads_on_me=1))
    draft = actions.of_item(store, CFG, row)[0]
    assert (draft.verb, draft.action.executor) == ("draft", "draft")
    said = actions.run(store, CFG, draft)
    assert said.endswith("posting the draft: not yet")
    text = messages.waiting(store)[row["id"]]["messages"][0]["text"]
    assert text.startswith("Draft a reply to the open thread on group/repo!12")


def test_a_question_opens_the_decision_panel(store) -> None:
    seed(store, "demo", PLAN)
    with store.atomic():
        changes.ask(store, store.load("demo"), "Which way?", ticket="a")
    row = store.item(store.item_id("demo", "a"))
    first = actions.of_item(store, CFG, row)[0]
    assert (first.verb, first.action.how) == ("answer", "?")


def test_a_review_needs_a_range(store) -> None:
    seed(store, "demo", PLAN)
    with store.atomic():
        changes.set_status(store, store.load("demo"), "a", "user", "review")
    row = store.item(store.item_id("demo", "a"))
    review = actions.of_item(store, CFG, row)[0]
    assert review.verb == "review"
    assert review.unavailable == "no range or branch to review"
    assert actions.top(store, CFG, "demo", "a", actions.state_of(store, CFG, row)) == ""


# The live view: the verb on the row, a and A.


def app_with(found: list, ran: list):
    console = Console(file=io.StringIO(), color_system=None, width=140, height=40)
    app = App(
        console,
        1,
        lambda: [],
        lambda name: None,  # type: ignore[arg-type,return-value]
        lambda name, ticket: "",
        None,
        None,
        actions=Actions(lambda name, ticket: found, lambda c: ran.append(c) or "done"),
    )
    app.now_lines = [
        NowLine("🔴⇥", "priv", "@priv-gitlab", "group/repo!12", "t", "1h", True)
    ]
    app.next_refresh = 1e18
    return app


MERGE = states.ACTIONS[("user", "merge")][0]
RETRY, FIX = states.ACTIONS[("user", "ci")]


def test_a_asks_then_y_runs_the_first_ready_action() -> None:
    ran: list = []
    blocked = actions.Choice(RETRY, 1, "read-only")
    app = app_with([blocked, actions.Choice(FIX, 1)], ran)
    app.key("a")
    assert app.message.startswith("fix ci group/repo!12: hand the failed job")
    assert ran == []
    app.key("y")
    assert [c.verb for c in ran] == ["fix ci"]
    assert app.message == "done"
    app.key("a")
    app.key("n")
    assert app.message == "No action taken." and len(ran) == 1


def test_capital_a_lists_them_and_runs_the_one_picked() -> None:
    ran: list = []
    app = app_with([actions.Choice(RETRY, 1, "read-only"), actions.Choice(FIX, 1)], ran)
    app.key("A")
    listed = app.note_now()
    assert "**Which action?**" in listed
    assert "1. **›** retry: retry the pipeline (run) — unavailable: read-only" in listed
    app.key("1")
    assert app.message == "retry: read-only" and app.confirming is None
    app.key("A")
    app.key("j")
    app.key("enter")
    app.key("y")
    assert [c.verb for c in ran] == ["fix ci"]


def test_an_open_action_presses_its_key() -> None:
    ran: list = []
    answer = states.ACTIONS[("user", "ask")][0]
    app = app_with([actions.Choice(answer, 1)], ran)
    app.key("a")
    app.key("y")
    assert app.deciding and ran == []


def test_now_shows_the_verb_at_the_end_of_a_red_row(store) -> None:
    item(store, GITLAB, mr())
    lines = now_lines(store, CFG, None)
    found = [ln for ln in lines if ln.ticket == "group/repo!12"]
    assert found and found[0].verb == "merge"
    console = Console(file=io.StringIO(), color_system=None, width=120)
    console.print(NowTree([], lines, 0, 20))
    row = next(r for r in console.file.getvalue().splitlines() if "repo!12" in r)
    assert row.rstrip().endswith("merge")
    console = Console(file=io.StringIO(), color_system=None, width=60, theme=PLAIN)
    console.print(action_panel(found[0]))
    assert "a: merge (A: the others)" in console.file.getvalue()


def test_a_tab_row_shows_its_verb(store) -> None:
    seed(store, "demo", PLAN)
    with store.atomic():
        changes.ask(store, store.load("demo"), "Which way?", ticket="a")
    leaf = Ticket("a", "", 0, "todo", "Write the cases", "M", True, False, 0, 1)
    whose = actions.state_of(store, CFG, store.item(store.item_id("demo", "a")))
    shown = with_verb(store, CFG, "demo", dataclasses.replace(leaf, whose=whose))
    assert shown.verb == "answer"
    console = Console(file=io.StringIO(), color_system=None, width=100)
    console.print(task_table([shown]))
    assert console.file.getvalue().splitlines()[0].rstrip().endswith("answer")


def test_nordhealth_starts_the_review_app(store) -> None:
    nh = config.parse(
        {
            "identity": {"nordhealth": {"rules": "nordhealth"}},
            "connector": {
                "nh-gitlab": {
                    "identity": "nordhealth",
                    "kind": "gitlab",
                    "access": "write",
                }
            },
        }
    )
    jobs = ["start-review-app", "deploy"]
    found = nh_mr(pipeline="manual", pipeline_id=8, project_id=5, manual_jobs=jobs)
    rem.write(store, nh, nh.connectors["nh-gitlab"], found)
    row = rem.by_key(store, "nh-gitlab", "group/repo!12")
    choice = next(c for c in actions.of_item(store, nh, row) if c.verb == "review app")
    assert choice.ready and choice.arg == "start-review-app"
    fake = Fake(
        {
            ("GET", "https://gitlab.com/api/v4/projects/5/pipelines/8/jobs"): [
                {"id": 31, "name": "start-review-app", "status": "manual"}
            ]
        }
    )
    said = actions.run(
        store, nh, choice, adapter=lambda c: gitlab.Adapter(c, "t", request=fake)
    )
    assert said == "repo!12: start-review-app started"
    assert fake.calls[-1][:2] == (
        "POST",
        "https://gitlab.com/api/v4/projects/5/jobs/31/play",
    )
