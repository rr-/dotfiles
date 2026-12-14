"""The nordhealth rules: QA's move, reviewer routing, actions, the nudge gate."""

from __future__ import annotations

import datetime
import json

from test_remote import CFG, GITLAB, LINEAR, mr, ticket

from support import StoreCase, remote_now
from track import config
from track import remote as rem
from track.rules import nordhealth as nh
from track.rules import routing

NH = config.parse(
    {
        "identity": {"nordhealth": {"rules": "nordhealth", "weekend_pings": False}},
        "connector": {
            "nh-gitlab": {"identity": "nordhealth", "kind": "gitlab"},
            "nh-linear": {"identity": "nordhealth", "kind": "linear"},
        },
    }
)
ROTATION = "Code reviews: Heikki → Ian → Laura → Alekos"
POST = "https://nordhealth.slack.com/archives/C03TN1TFFA7/p1764000000000000"


class AdjustTests(StoreCase):
    def test_qa_holds_its_tickets(self) -> None:
        rem.write(self.store, NH, LINEAR, ticket("QA-7"))
        rem.write(self.store, NH, LINEAR, ticket("ENT-8", status="In QA"))
        rem.write(self.store, NH, LINEAR, ticket("ENT-9"))
        words = {k: s.word for k, s in remote_now(self.store, NH).items()}
        self.assertEqual(words, {"QA-7": "other", "ENT-8": "other", "ENT-9": "user"})
        # Without the rules, all three are the user's.
        plain = {k: s.word for k, s in remote_now(self.store, CFG).items()}
        self.assertEqual(set(plain.values()), {"user"})


class RoutingTests(StoreCase):
    def cache(self) -> None:
        now = datetime.datetime.now(datetime.UTC)
        with self.store.atomic():
            routing.cache_slack_observation(
                self.store.reviewers, ROTATION, POST, now.isoformat()
            )

    def test_code_owners_first_then_a_sticky_buddy(self) -> None:
        rem.write(
            self.store,
            NH,
            GITLAB,
            mr(
                codeowners=["ian.barker1"],
                me="laura.kurczewska",
                author="laura.kurczewska",
            ),
        )
        row = rem.need(self.store, "!12")
        self.assertEqual(nh.suggest_reviewers(self.store, row), ["ian.barker1"])
        rem.write(
            self.store,
            NH,
            GITLAB,
            mr(codeowners=[], me="laura.kurczewska", author="laura.kurczewska"),
        )
        row = rem.need(self.store, "!12")
        self.assertIn("Refresh the weekly", nh.route(self.store, row).error)
        self.cache()
        self.assertEqual(nh.suggest_reviewers(self.store, row)[0], "alekos.sotiriou")
        # The buddy stays for every MR of the sprint, whoever wrote it.
        rem.write(
            self.store,
            NH,
            GITLAB,
            mr(13, codeowners=[], author="heikki.peltola", role=["assignee"]),
        )
        other = rem.need(self.store, "!13")
        self.assertEqual(nh.suggest_reviewers(self.store, other)[0], "alekos.sotiriou")
        with self.store.atomic():
            routing.mark_unavailable(
                self.store.reviewers, "alekos.sotiriou", "vacation"
            )
        self.assertNotIn("alekos.sotiriou", nh.suggest_reviewers(self.store, other))

    def test_a_backend_only_mr_skips_frontend_reviewers(self) -> None:
        self.assertTrue(routing.is_backend_only(["a.py"]))
        self.assertFalse(routing.is_backend_only(["a.py", "b.vue"]))
        self.assertFalse(routing.is_backend_only([]))
        rotation = routing.Rotation(
            ("chris.lawes", "ian.barker1"), POST, datetime.datetime.now()
        )
        got = routing.select_route(
            [], "x", [], [], rotation, buddy="chris.lawes", backend_only=True
        )
        self.assertEqual(got.candidates, ("ian.barker1",))

    def test_the_rotation_needs_a_real_post(self) -> None:
        with self.assertRaises(ValueError):
            routing.cache_slack_observation(
                self.store.reviewers, ROTATION, "https://x", "2026-12-01T00:00:00+00:00"
            )
        self.assertEqual(
            routing.parse_rotation(ROTATION),
            ("heikki.peltola", "ian.barker1", "laura.kurczewska", "alekos.sotiriou"),
        )


class ActionTests(StoreCase):
    def kinds(self, ready_only: bool = False) -> list[tuple[str, str]]:
        return [
            (a.key, a.kind)
            for a in nh.work_actions(self.store, NH, ready_only=ready_only)
        ]

    def test_actions_in_dashgpts_order(self) -> None:
        rem.write(self.store, NH, GITLAB, mr(1, pipeline="failed", source_branch="a"))
        rem.write(
            self.store,
            NH,
            GITLAB,
            mr(
                2,
                pipeline="manual",
                source_branch="b",
                manual_jobs=["start-review-app", "gate", "stop-x"],
            ),
        )
        rem.write(
            self.store,
            NH,
            GITLAB,
            mr(
                3,
                approved=True,
                approvals_left=0,
                approved_by=["heikki"],
                source_branch="c",
            ),
        )
        rem.write(
            self.store,
            NH,
            GITLAB,
            mr(4, codeowners=["ian"], source_branch="d", reviewers=[]),
        )
        old = "2026-11-01T10:00:00Z"
        rem.write(
            self.store,
            NH,
            GITLAB,
            mr(
                5, codeowners=["ian"], source_branch="e", reviewers=["ian"], created=old
            ),
        )
        rem.write(
            self.store,
            NH,
            GITLAB,
            mr(
                6,
                codeowners=["ian"],
                source_branch="f",
                reviewers=["ian"],
                created=old,
                mentioned=["ian"],
            ),
        )
        rem.write(
            self.store,
            NH,
            GITLAB,
            mr(7, role=["reviewer"], author="ian", source_branch="g"),
        )
        rem.write(self.store, NH, LINEAR, ticket("ENT-1"))
        self.assertEqual(
            self.kinds(),
            [
                ("group/repo!1", "check_pipeline"),
                ("group/repo!2", "run_gate"),
                ("group/repo!2", "start_review_app"),
                ("group/repo!3", "merge_mr"),
                ("group/repo!7", "review_mr"),
                ("ENT-1", "work_ticket"),
                ("group/repo!4", "assign_reviewer"),
                ("group/repo!5", "chase_reviewer"),
            ],
        )

    def test_an_approved_review_has_no_actions(self) -> None:
        reviewing = {"role": ["reviewer"], "author": "ian", "pipeline": "failed"}
        rem.write(self.store, NH, GITLAB, mr(1, **reviewing, approved_by=["laura"]))
        self.assertEqual(self.kinds(), [])
        rem.write(self.store, NH, GITLAB, mr(1, **reviewing, head_sha="def"))
        self.assertEqual(self.kinds(), [("group/repo!1", "review_mr")])

    def test_no_merge_without_a_human_approval(self) -> None:
        zero = {"approved": True, "approvals_left": 0, "approvals": [0, 0]}
        rem.write(self.store, NH, GITLAB, mr(1, **zero, approved_by=["laura"]))
        self.assertNotIn(("group/repo!1", "merge_mr"), self.kinds())
        rem.write(self.store, NH, GITLAB, mr(1, **zero, approved_by=["heikki"]))
        self.assertEqual(self.kinds(), [("group/repo!1", "merge_mr")])

    def test_tasks_and_the_ledger(self) -> None:
        item, _ = rem.write(
            self.store, NH, LINEAR, ticket("QA-1", status_type="started")
        )
        with self.store.atomic():
            self.store.event(
                item,
                "task_flagged",
                {
                    "task_id": "QA-1:verify",
                    "summary": "verify",
                    "task_kind": "verify_qa",
                },
            )
        self.assertIn(("QA-1", "task_flagged"), self.kinds())
        ledger = nh.task_ledger(self.store)
        self.assertEqual(ledger["QA-1:verify"]["status"], "proposed")
        with self.store.atomic():
            self.store.event(
                item, "task_resolved", {"task_id": "QA-1:verify", "status": "done"}
            )
            self.store.event(
                item, "task_flagged", {"task_id": "QA-1:verify", "summary": "again"}
            )
        self.assertEqual(nh.task_ledger(self.store)["QA-1:verify"]["status"], "done")
        self.assertNotIn(("QA-1", "task_flagged"), self.kinds())


class NudgeTests(StoreCase):
    def test_the_gate(self) -> None:
        rem.write(self.store, NH, GITLAB, mr(pipeline="running"))
        friday = datetime.datetime(2026, 12, 4, 12, 0)
        with self.store.atomic():
            self.store.db.execute(
                "UPDATE items SET synced_at = ?", (friday.isoformat(),)
            )
        said = nh.may_nudge(self.store, NH, ["!12"], at=friday)
        self.assertEqual(said["problems"]["!12"], ["pipeline is 'running'"])
        rem.write(self.store, NH, GITLAB, mr())
        with self.store.atomic():
            self.store.db.execute(
                "UPDATE items SET synced_at = ?", (friday.isoformat(),)
            )
        self.assertEqual(nh.may_nudge(self.store, NH, ["!12"], at=friday), {"ok": True})
        later = friday + datetime.timedelta(hours=1)
        self.assertIn(
            "stale",
            nh.may_nudge(self.store, NH, ["!12"], at=later)["problems"]["!12"][0],
        )
        saturday = friday + datetime.timedelta(days=1)
        with self.store.atomic():
            self.store.db.execute(
                "UPDATE items SET synced_at = ?", (saturday.isoformat(),)
            )
        problems = nh.may_nudge(self.store, NH, ["!12"], at=saturday)["problems"]["!12"]
        self.assertIn("weekend", problems[0])

    def test_merge_check(self) -> None:
        rem.write(self.store, NH, GITLAB, mr(approved=True))
        self.assertIn(
            "no approval from a human reviewer yet",
            nh.merge_check(rem.need(self.store, "!12")),
        )
        rem.write(self.store, NH, GITLAB, mr(approved=True, approved_by=["heikki"]))
        reasons = nh.merge_check(rem.need(self.store, "!12"))
        self.assertEqual(len(reasons), 1)
        self.assertIn("Conventional Commits", reasons[0])
        found = rem.need(self.store, "!12")
        with self.store.atomic():
            self.store.db.execute(
                "UPDATE items SET title = 'fix(x): do it' WHERE id = ?", (found["id"],)
            )
        self.assertEqual(nh.merge_check(rem.need(self.store, "!12")), [])
        self.assertEqual(
            json.loads(json.dumps(nh.not_green({"threads_open": 2}))),
            ["2 unresolved review thread(s)"],
        )
