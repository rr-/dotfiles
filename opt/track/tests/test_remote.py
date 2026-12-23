"""Remote items: the cache sync writes, links, burying and their states."""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess

import pytest

from support import StoreCase, seed
from track import changes, config, tree
from track import remote as rem
from track import state as states
from track.connectors import RemoteItem
from track.model import TrackError

CFG = config.parse(
    {
        "identity": {
            "nordhealth": {"short": "nh", "dirs": ["/tmp/nh"]},
            "private": {"short": "priv"},
        },
        "connector": {
            "nh-gitlab": {"identity": "nordhealth", "kind": "gitlab"},
            "nh-linear": {
                "identity": "nordhealth",
                "kind": "linear",
                "keys": r"(?:ENT|QA)-\d+",
            },
        },
    }
)
GITLAB = CFG.connectors["nh-gitlab"]
LINEAR = CFG.connectors["nh-linear"]


def mr(iid: int = 12, **fields: object) -> RemoteItem:
    data = {
        "state": "open",
        "pipeline": "success",
        "approvals": [0, 1],
        "approved": False,
        "threads_open": 0,
        "threads_on_me": 0,
        "head_sha": "abc",
        "source_branch": "ent-4391-fix",
        "reviewers": ["heikki"],
        "role": ["author"],
        "me": "laura",
        "author": "laura",
    }
    data.update(fields)
    return RemoteItem(
        "mr",
        f"group/repo!{iid}",
        "Fix the thing",
        f"https://gitlab.com/group/repo/-/merge_requests/{iid}",
        str(data["state"]),
        "2026-12-01T10:00:00Z",
        ref=f"repo!{iid}",
        mr=data,
    )


def ticket(key: str = "ENT-4391", **fields: object) -> RemoteItem:
    data = {
        "status": "In Progress",
        "status_type": "started",
        "assignee": "Laura",
        "mine": True,
    }
    data.update(fields)
    return RemoteItem(
        "ticket",
        key,
        "The thing",
        f"https://linear.app/x/issue/{key}",
        str(data["status"]),
        "2026-12-01T10:00:00Z",
        ticket=data,
    )


class WriteTests(StoreCase):
    def test_new_then_changed_then_same(self) -> None:
        item, what = rem.write(self.store, CFG, GITLAB, mr())
        self.assertEqual(what, "new")
        row = self.store.item(item)
        self.assertEqual(
            (row["project"], row["source"], row["identity"], row["kind"]),
            ("@nh-gitlab", "nh-gitlab", "nordhealth", "mr"),
        )
        self.assertEqual(rem.write(self.store, CFG, GITLAB, mr())[1], "same")
        _, what = rem.write(self.store, CFG, GITLAB, mr(pipeline="failed"))
        self.assertEqual(what, "changed")
        (observe,) = self.store.events.of(item, ("observe",))
        self.assertEqual(
            json.loads(observe["payload"])["changed"],
            {"pipeline": ["success", "failed"]},
        )
        self.assertEqual(self.store.projects(), [])

    def test_find_by_key_ref_short_url_and_legacy(self) -> None:
        item, _ = rem.write(self.store, CFG, GITLAB, mr(legacy="mr:1:12"))
        for key in (
            "group/repo!12",
            "repo!12",
            "!12",
            "https://gitlab.com/group/repo/-/merge_requests/12/",
            "mr:1:12",
        ):
            self.assertEqual(rem.find(self.store, key)["id"], item, key)
        rem.write(self.store, CFG, GITLAB, dataclasses.replace(mr(), ext_key="b!12"))
        with self.assertRaises(TrackError):
            rem.find(self.store, "!12")
        self.assertIsNone(rem.find(self.store, "!99"))

    def test_a_rows_connector_picks_between_two_with_one_key(self) -> None:
        # One pull request synced by two connectors crashed the live view.
        first, _ = rem.write(self.store, CFG, GITLAB, mr())
        twin = dataclasses.replace(GITLAB, name="other-gitlab")
        second, _ = rem.write(self.store, CFG, twin, mr())
        with self.assertRaises(TrackError):
            rem.find(self.store, "group/repo!12")
        self.assertEqual(
            rem.find(self.store, "group/repo!12", "@nh-gitlab")["id"], first
        )
        self.assertEqual(
            rem.find(self.store, "group/repo!12", "other-gitlab")["id"], second
        )


class LinkTests(StoreCase):
    def test_branch_key_links_mr_to_ticket(self) -> None:
        mr_id, _ = rem.write(self.store, CFG, GITLAB, mr())
        ticket_id, _ = rem.write(self.store, CFG, LINEAR, ticket())
        self.assertEqual(rem.graph(self.store).of(mr_id), {ticket_id})
        self.assertEqual(rem.graph(self.store).of(ticket_id), {mr_id})

    def test_branch_keys_win_over_title_and_description(self) -> None:
        pattern = rem.key_pattern(CFG, "nordhealth")
        self.assertEqual(
            rem.extract_keys(pattern, "ent-1-x", "QA-2 fix", "ENT-3"), ["ENT-1"]
        )
        self.assertEqual(
            rem.extract_keys(pattern, "fix", "QA-2: x", "ENT-3 ENT-4"), ["QA-2"]
        )
        self.assertEqual(rem.extract_keys(pattern, "", "x", "ENT-3 ENT-4"), ["ENT-3"])
        self.assertEqual(rem.extract_keys(pattern, "utf-8", "x", ""), [])

    def test_a_remote_url_links(self) -> None:
        mr_id, _ = rem.write(self.store, CFG, GITLAB, mr(source_branch="other"))
        found = dataclasses.replace(
            ticket("ENT-9"),
            links=("https://gitlab.com/group/repo/-/merge_requests/12",),
        )
        ticket_id, _ = rem.write(self.store, CFG, LINEAR, found)
        self.assertEqual(rem.graph(self.store).of(ticket_id), {mr_id})

    def test_local_slug_links_and_names_the_branch(self) -> None:
        seed(
            self.store,
            "oth",
            "# oth\n\n| id | parent | item | size | status |\n|---|---|---|---|---|\n"
            "| stg-ecl | | E | M | wip |\n",
        )
        self.store.db.execute("UPDATE items SET identity = 'nordhealth'")
        mr_id, _ = rem.write(
            self.store, CFG, GITLAB, mr(source_branch="pr/stg-ecl", state="merged")
        )
        local = self.store.item_id("oth", "stg-ecl")
        self.assertEqual(rem.graph(self.store).of(mr_id), {local})
        branch = self.store.db.execute(
            "SELECT other FROM links WHERE item = ? AND via = 'branch'", (local,)
        ).fetchone()
        self.assertEqual(branch[0], "pr/stg-ecl")
        # A merged MR alone does not make it done: sync's landed does that
        # once the ticket's branch is all in (tests below).
        entries = board(self.store, CFG)
        self.assertIn("stg-ecl", [e.ticket for e in entries])

    def test_manual_link_and_unlink_that_sync_respects(self) -> None:
        mr_id, _ = rem.write(self.store, CFG, GITLAB, mr())
        ticket_id, _ = rem.write(self.store, CFG, LINEAR, ticket())
        other, _ = rem.write(self.store, CFG, LINEAR, ticket("ENT-7"))
        rem.unlink(self.store, "!12", "ENT-4391")
        rem.write(self.store, CFG, GITLAB, mr(pipeline="failed"))
        self.assertEqual(rem.graph(self.store).of(mr_id), set())
        rem.link(self.store, "ENT-7", "!12")
        self.assertEqual(rem.graph(self.store).of(mr_id), {other})
        rem.link(self.store, "!12", "ENT-4391")
        self.assertEqual(rem.graph(self.store).of(mr_id), {other, ticket_id})
        with self.assertRaises(TrackError):
            rem.link(self.store, "!12", "!12")


def board(store, cfg, identity=None, buried=False) -> list[tree.Node]:
    """NOW's rows, flat."""
    return [n for g in tree.groups(store, cfg, identity, buried) for n in g.nodes]


class BuryTests(StoreCase):
    def test_buried_until_a_remote_change(self) -> None:
        item, _ = rem.write(self.store, CFG, GITLAB, mr(reviewers=[]))
        self.assertIn("group/repo!12", [e.ticket for e in board(self.store, CFG)])
        rem.bury(self.store, "!12", "not mine to chase")
        self.assertIsNotNone(rem.burial(self.store, item))
        self.assertNotIn("group/repo!12", [e.ticket for e in board(self.store, CFG)])
        shown = board(self.store, CFG, buried=True)
        self.assertTrue([e for e in shown if e.ticket == "group/repo!12"][0].buried)
        # A title edit is no reason to resurface; a new commit is.
        rem.write(
            self.store, CFG, GITLAB, dataclasses.replace(mr(reviewers=[]), title="t")
        )
        self.assertIsNotNone(rem.burial(self.store, item))
        _, what = rem.write(self.store, CFG, GITLAB, mr(reviewers=[], head_sha="def"))
        self.assertEqual(what, "resurfaced")
        self.assertIsNone(rem.burial(self.store, item))
        (back,) = self.store.events.of(item, ("resurface",))
        self.assertEqual(
            json.loads(back["payload"])["changed"], {"head_sha": ["abc", "def"]}
        )

    def test_approved_review_hides_until_it_needs_the_user(self) -> None:
        def keys(buried: bool = False) -> list[str]:
            return [e.ticket for e in board(self.store, CFG, buried=buried)]

        reviewing = {"role": ["reviewer"], "author": "heikki", "reviewers": ["laura"]}
        rem.write(self.store, CFG, GITLAB, mr(**reviewing))
        self.assertIn("group/repo!12", keys())  # not yet approved: shown
        rem.write(self.store, CFG, GITLAB, mr(**reviewing, approved_by=["laura"]))
        self.assertNotIn("group/repo!12", keys())
        shown = board(self.store, CFG, buried=True)
        self.assertTrue([e for e in shown if e.ticket == "group/repo!12"][0].buried)
        # Others' approvals, the pipeline and a merge bring nothing back.
        rem.write(
            self.store,
            CFG,
            GITLAB,
            mr(**reviewing, approved_by=["laura", "ian"], pipeline="failed"),
        )
        self.assertNotIn("group/repo!12", keys())
        # A push that resets the approval does.
        rem.write(self.store, CFG, GITLAB, mr(**reviewing, head_sha="def"))
        self.assertIn("group/repo!12", keys())
        # So does a thread on the user, approved or not.
        rem.write(
            self.store,
            CFG,
            GITLAB,
            mr(**reviewing, approved_by=["laura"], threads_on_me=1),
        )
        self.assertIn("group/repo!12", keys())
        rem.write(
            self.store,
            CFG,
            GITLAB,
            mr(**reviewing, approved_by=["laura"], state="merged"),
        )
        self.assertNotIn("group/repo!12", keys(buried=True))

    def test_approving_your_own_mr_hides_nothing(self) -> None:
        rem.write(self.store, CFG, GITLAB, mr(13, approved_by=["laura"], reviewers=[]))
        rem.write(
            self.store,
            CFG,
            GITLAB,
            mr(
                14,
                role=["assignee", "reviewer"],
                author="heikki",
                approved_by=["laura"],
                reviewers=[],
            ),
        )
        shown = [e.ticket for e in board(self.store, CFG)]
        self.assertIn("group/repo!13", shown)
        self.assertIn("group/repo!14", shown)

    def test_unbury(self) -> None:
        item, _ = rem.write(self.store, CFG, GITLAB, mr())
        rem.bury(self.store, "!12")
        self.assertIn("unburied", rem.unbury(self.store, "!12"))
        self.assertIsNone(rem.burial(self.store, item))
        self.assertIn("not buried", rem.unbury(self.store, "!12"))


class StateTests(StoreCase):
    def state_of(self, **fields: object) -> states.State:
        data = mr(**fields)
        return states.resolve_mr(data.mr, data.state, [])

    def test_mr_marks(self) -> None:
        cases = [
            ({"state": "merged"}, ("done", "merged")),
            ({"threads_on_me": 2}, ("user", "reply")),
            ({"pipeline": "failed"}, ("user", "ci")),
            ({"conflicts": True}, ("user", "conflict")),
            ({"merge_queued": True}, ("agent", "merging")),
            ({"pipeline": "running"}, ("agent", "ci")),
            ({"approved": True, "approved_by": ["heikki"]}, ("user", "merge")),
            # The forge requires none: track still wants a human approval.
            ({"approved": True}, ("other", "review")),
            ({"approved": True, "reviewers": []}, ("user", "reviewer")),
            ({"approved": True, "approved_by": ["laura"]}, ("other", "review")),
            (
                {"approved": True, "approved_by": ["project_42_bot_3f9a1c"]},
                ("other", "review"),
            ),
            (
                {"approved": True, "approved_by": ["renovate"], "bots": ["renovate"]},
                ("other", "review"),
            ),
            ({"state": "draft", "reviewers": []}, ("user", "draft")),
            ({}, ("other", "review")),
            ({"reviewers": []}, ("user", "reviewer")),
            ({"role": ["reviewer"], "author": "heikki"}, ("user", "review")),
            (
                {"role": ["reviewer"], "author": "heikki", "approved_by": ["laura"]},
                ("other", "reviewed"),
            ),
            (
                {
                    "role": ["reviewer"],
                    "author": "heikki",
                    "approved_by": ["laura"],
                    "requested": ["laura"],
                },
                ("user", "review"),
            ),
            (
                {
                    "role": ["reviewer"],
                    "author": "heikki",
                    "approved_by": ["laura"],
                    "mentioned": ["laura"],
                },
                ("other", "author"),
            ),
            (
                {"role": ["reviewer"], "author": "heikki", "threads_on_me": 1},
                ("user", "reply"),
            ),
            # Found only through a link: someone else's, not the user's.
            (
                {"role": [], "author": "heikki", "pipeline": "failed"},
                ("none", "linked"),
            ),
            ({"role": [], "author": "heikki", "threads_on_me": 1}, ("user", "reply")),
        ]
        for fields, want in cases:
            got = self.state_of(**fields)
            self.assertEqual((got.word, got.reason), want, fields)

    def test_no_human_approval_never_merges(self) -> None:
        got = self.state_of(approved=True, approvals_left=0, approved_by=[])
        self.assertEqual(got.why, "waiting on @heikki to review")
        self.assertEqual(states.actions_of(got), ())
        got = self.state_of(
            approved=True, reviewers=[], approved_by=["dependabot[bot]"]
        )
        self.assertEqual(got.why, "no reviewer yet: ask someone")
        self.assertNotIn("merge", [a.verb for a in states.actions_of(got)])

    def test_events_nudge_task_and_addressing(self) -> None:
        data = mr(reviewers=[])
        nudged = [{"kind": "nudged", "waiting_for": "ian", "at": "2026-12-01T10:00"}]
        got = states.resolve_mr(data.mr, "open", nudged)
        self.assertEqual((got.word, got.why), ("other", "waiting on @ian, nudged"))
        cleared = nudged + [
            {"kind": "nudge_cleared", "waiting_for": "ian", "at": "2026-12-01T11:00"}
        ]
        self.assertEqual(states.resolve_mr(data.mr, "open", cleared).word, "user")
        task = [
            {
                "kind": "task_flagged",
                "task_id": "t1",
                "summary": "verify QA",
                "at": "2026-12-01T10:00",
            }
        ]
        got = states.resolve_mr(mr().mr, "open", task)
        self.assertEqual((got.word, got.reason, got.why), ("user", "task", "verify QA"))
        done = task + [{"kind": "task_resolved", "task_id": "t1", "at": "x"}]
        self.assertEqual(states.resolve_mr(mr().mr, "open", done).word, "other")
        on = [{"kind": "addressing_started", "at": rem.local_time("2999-01-01")}]
        self.assertEqual(states.resolve_mr(mr().mr, "open", on).word, "agent")
        stale = [{"kind": "addressing_started", "at": "2000-01-01T00:00:00"}]
        self.assertEqual(states.resolve_mr(mr().mr, "open", stale).word, "other")

    def test_tickets(self) -> None:
        def got(children: list[states.State] = (), **fields: object) -> states.State:
            data = ticket(**fields)
            return states.resolve_ticket(data.ticket, data.state, [], list(children))

        self.assertEqual(got(status="Done", status_type="completed").word, "done")
        self.assertEqual(got(status="QA passed").word, "done")
        self.assertEqual(got(status_type="backlog").word, "todo")
        self.assertEqual(got(mine=False).word, "other")
        self.assertEqual(
            (got().word, got().reason, got().counted), ("user", "work", True)
        )
        # With open work of the user's under it: their roll-up, never counted.
        child = states.State("user", "ci", "pipeline failed")
        rolled = got([states.State("other", "review"), child])
        self.assertEqual(
            (rolled.word, rolled.own, rolled.counted), ("user", False, False)
        )
        self.assertEqual(rolled.glyph(), "⭕")
        self.assertEqual(got([states.State("agent", "ci")]).glyph(), "🔵")

    def test_a_ticket_with_open_mrs_rolls_them_up(self) -> None:
        rem.write(self.store, CFG, GITLAB, mr(pipeline="failed"))
        rem.write(self.store, CFG, LINEAR, ticket())
        rem.write(self.store, CFG, LINEAR, ticket("ENT-5"))
        entries = board(self.store, CFG)
        self.assertEqual(
            [(e.label, e.state.glyph(), e.state.counted) for e in entries],
            [
                ("ENT-4391", "⭕", False),
                ("repo!12", "🔴✗", True),
                ("ENT-5", "🔴!", True),
            ],
        )
        self.assertEqual(board(self.store, CFG, "private"), [])


class LiveTests(StoreCase):
    def test_remote_lines_open_bury_and_show_sync_state(self) -> None:
        import io

        from rich.console import Console

        from track import live
        from track.tui.app import App
        from track.tui.render import PLAIN

        rem.write(self.store, CFG, GITLAB, mr(pipeline="failed"))
        with self.store.atomic():
            self.store.db.execute(
                "INSERT INTO sync_state (connector, last_error) VALUES (?, ?)",
                ("nh-linear", "linear: HTTP 401, the token is expired"),
            )
        remote = live.Remote(self.store, CFG)
        console = Console(theme=PLAIN, file=io.StringIO(), width=140, height=30)
        app = App(
            console,
            1,
            list,
            lambda name: None,  # type: ignore[arg-type,return-value]
            lambda project, ticket: f"notes of {project}/{ticket}",
            None,
            None,
            now=lambda identity: live.now_lines(
                self.store, CFG, identity, remote.buried
            ),
            act=remote.act,
            status_line=lambda: live.sync_line(self.store, CFG, None),
        )
        app.reload_if_due()
        (line,) = app.now_lines
        self.assertEqual(
            (line.place, line.glyph, line.remote), ("repo!12", "🔴✗", True)
        )
        console.print(app.layout())
        screen = console.file.getvalue()  # type: ignore[attr-defined]
        self.assertIn("never synced · nh-linear: linear: HTTP 401", screen)
        self.assertIn("notes of @nh-gitlab/group/repo!12", screen)
        app.key("enter")
        self.assertIsNone(app.project)
        app.key("b")
        self.assertIn("buried repo!12", app.message)
        app.reload_if_due()
        self.assertEqual(app.now_lines, [])
        app.key("C-b")
        app.reload_if_due()
        self.assertTrue(app.now_lines[0].buried)
        app.key("b")
        self.assertIn("unburied", app.message)


LANDING_PLAN = (
    "# oth\n\n| id | parent | item | size | status | reason |\n"
    "|---|---|---|---|---|---|\n| t | | T | M | agent | land |\n"
)


def landing(store, *mrs):  # type: ignore[no-untyped-def]
    """oth/t at agent·land, on branch pr/t, with these MRs linked."""
    seed(store, "oth", LANDING_PLAN, ["/repo"])
    store.db.execute("UPDATE items SET identity = 'nordhealth'")
    for iid, state in mrs:
        rem.write(store, CFG, GITLAB, mr(iid, source_branch="pr/t", state=state))
    return lambda: store.load("oth").row("t")["status"]


def test_landed_when_every_mr_merged_and_the_branch_is_in(store) -> None:
    status = landing(store, (1, "merged"), (2, "merged"))
    assert rem.landed(store, cherry=lambda repo, branch, target: 0) == ["oth/t"]
    assert status() == "done"


def test_landed_looks_in_a_repo_listed_with_a_tilde(store) -> None:
    # A project created with ~/work/x: git -C does not expand ~ itself.
    seed(store, "oth", LANDING_PLAN, ["~/repo"])
    store.db.execute("UPDATE items SET identity = 'nordhealth'")
    rem.write(store, CFG, GITLAB, mr(1, source_branch="pr/t", state="merged"))
    looked: list[str] = []

    def cherry(repo: str, branch: str, target: str) -> int:
        looked.append(repo)
        return 0

    assert rem.landed(store, cherry=cherry) == ["oth/t"]
    assert looked == [os.path.expanduser("~/repo")]


def test_a_chain_landing_one_pr_at_a_time_stays_until_the_last(store) -> None:
    # land/x:7 opens the next PR only once the last merged: every linked
    # MR is merged, yet the branch still holds commits main lacks.
    status = landing(store, (1, "merged"))
    assert rem.landed(store, cherry=lambda repo, branch, target: 5) == []
    assert status() == "agent"


def test_an_open_mr_or_an_unsure_git_keeps_it(store) -> None:
    status = landing(store, (1, "merged"), (2, "open"))
    assert rem.landed(store, cherry=lambda repo, branch, target: 0) == []
    assert status() == "agent"
    store.db.execute("UPDATE items SET state = 'merged' WHERE kind = 'mr'")
    assert rem.landed(store, cherry=lambda repo, branch, target: None) == []
    assert status() == "agent"


def test_a_stacked_pr_lands_when_the_branch_is_its_merged_head(store) -> None:
    # pr/th01-names merged into pr/th01-state-views, not main, and the
    # local origin/main was behind: git cherry found 9 commits left.
    seed(store, "oth", LANDING_PLAN, ["/repo"])
    store.db.execute("UPDATE items SET identity = 'nordhealth'")
    stacked = mr(1, source_branch="pr/t", state="merged", head_sha="h1")
    stacked.mr["target_branch"] = "pr/base"
    rem.write(store, CFG, GITLAB, stacked)
    looked: list[tuple[str, str]] = []

    def inside(repo: str, branch: str, sha: str) -> bool:
        looked.append((branch, sha))
        return sha == "h1"

    moved = rem.landed(store, cherry=lambda repo, branch, target: 9, inside=inside)
    assert moved == ["oth/t"]
    assert looked == [("pr/t", "h1")]


def test_a_branch_past_its_merged_head_waits(store) -> None:
    status = landing(store, (1, "merged"))
    assert (
        rem.landed(
            store,
            cherry=lambda repo, branch, target: 2,
            inside=lambda repo, branch, sha: False,
        )
        == []
    )
    assert status() == "agent"


GROUP_PLAN = (
    "# oth\n\n| id | parent | item | size | status | reason |\n"
    "|---|---|---|---|---|---|\n| g | | G | M | todo | |\n"
    "| t | g | T | M | agent | land |\n| u | g | U | M | agent | land |\n"
)


def test_a_group_on_a_merged_pr_never_stops_its_leaves_landing(store) -> None:
    # th09/characters, a group, shared pr/characters with #645: since
    # v11 stores a group's derived state it was taken for a ticket to
    # land, set_status refused it, and no ticket after it landed.
    seed(store, "oth", GROUP_PLAN, ["/repo"])
    store.db.execute("UPDATE items SET identity = 'nordhealth'")
    for iid, branch in ((1, "pr/g"), (2, "pr/t"), (3, "pr/u")):
        rem.write(store, CFG, GITLAB, mr(iid, source_branch=branch, state="merged"))
    assert rem.landed(store, cherry=lambda repo, branch, target: 0) == [
        "oth/t",
        "oth/u",
    ]
    plan = store.load("oth")
    assert [plan.row(t)["status"] for t in ("t", "u")] == ["done", "done"]


def test_one_ticket_that_cannot_land_never_keeps_the_rest(store, monkeypatch) -> None:
    seed(store, "oth", GROUP_PLAN, ["/repo"])
    store.db.execute("UPDATE items SET identity = 'nordhealth'")
    for iid, branch in ((2, "pr/t"), (3, "pr/u")):
        rem.write(store, CFG, GITLAB, mr(iid, source_branch=branch, state="merged"))
    set_status = changes.set_status

    def refuse_t(store, plan, ticket, *rest):  # type: ignore[no-untyped-def]
        if ticket == "t":
            raise TrackError("t: refused")
        return set_status(store, plan, ticket, *rest)

    monkeypatch.setattr(changes, "set_status", refuse_t)
    with pytest.raises(
        TrackError, match=r"landed oth/u; not landed: oth/t: t: refused"
    ):
        rem.landed(store, cherry=lambda repo, branch, target: 0)
    plan = store.load("oth")
    assert [plan.row(t)["status"] for t in ("t", "u")] == ["agent", "done"]


def test_within_asks_git_whether_the_branch_is_behind_the_head(tmp_path) -> None:
    import subprocess

    def git(*args: str) -> str:
        return subprocess.run(
            [
                "git",
                "-C",
                str(tmp_path),
                "-c",
                "commit.gpgsign=false",
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                *args,
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "a")
    git("switch", "-qc", "pr/t")
    git("commit", "-q", "--allow-empty", "-m", "b")
    head = git("rev-parse", "HEAD")
    assert rem.within(str(tmp_path), "pr/t", head)
    git("commit", "-q", "--allow-empty", "-m", "c")  # pushed after the merge
    assert not rem.within(str(tmp_path), "pr/t", head)
    assert not rem.within(str(tmp_path), "pr/t", "")


def test_unmerged_counts_a_deleted_branch_as_in(tmp_path) -> None:
    def git(*args: str) -> str:
        return subprocess.run(
            [
                "git",
                "-C",
                str(tmp_path),
                "-c",
                "commit.gpgsign=false",
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                *args,
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "a")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("switch", "-qc", "pr/t")
    (tmp_path / "f").write_text("f\n")
    git("add", "f")
    git("commit", "-q", "-m", "b")
    assert rem.unmerged(str(tmp_path), "pr/t", "main") == 1
    git("switch", "-q", "main")
    git("branch", "-qD", "pr/t")  # merged on the forge, deleted here
    assert rem.unmerged(str(tmp_path), "pr/t", "main") == 0
    # Without the target, or the repository, git cannot tell.
    assert rem.unmerged(str(tmp_path), "pr/t", "trunk") is None
    assert rem.unmerged(str(tmp_path / "missing"), "pr/t", "main") is None
