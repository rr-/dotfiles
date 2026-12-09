"""The GitLab, GitHub and Linear adapters against canned answers; no network."""

from __future__ import annotations

import json
import tomllib
import unittest
import urllib.parse
from typing import Any

from support import ROOT
from track import config, connectors
from track.adapters import github, gitlab, linear
from track.adapters.http import Client
from track.model import TrackError


class Fake:
    """Answers requests from a table of (method, path prefix) → answer."""

    def __init__(self, answers: dict[tuple[str, str], Any]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str, dict, Any]] = []

    def __call__(
        self, method: str, url: str, headers: dict, body: bytes | None, timeout: float
    ) -> tuple[int, dict, Any]:
        parts = urllib.parse.urlsplit(url)
        query = dict(urllib.parse.parse_qsl(parts.query))
        payload = json.loads(body) if body else None
        self.calls.append((method, parts.path, query, payload))
        for (want_method, prefix), answer in self.answers.items():
            if method == want_method and parts.path == prefix:
                if callable(answer):
                    answer = answer(query, payload)
                if isinstance(answer, tuple):
                    return answer
                return 200, {}, answer
        return 404, {}, None


def connector(kind: str, **options: Any) -> config.Connector:
    return config.Connector("c", "nordhealth", kind, options=options)


API = "/api/v4"
MR = {
    "project_id": 7,
    "iid": 12,
    "title": "ENT-4391: fix it",
    "description": "See QA-1",
    "state": "opened",
    "draft": False,
    "web_url": "https://gitlab.com/group/repo/-/merge_requests/12",
    "references": {"full": "group/repo!12"},
    "sha": "abc",
    "source_branch": "ent-4391-fix",
    "target_branch": "main",
    "author": {"username": "laura"},
    "assignees": [],
    "reviewers": [{"username": "heikki"}],
    "has_conflicts": False,
    "detailed_merge_status": "mergeable",
    "merge_when_pipeline_succeeds": False,
    "updated_at": "2026-12-01T10:00:00Z",
}
DISCUSSIONS = [
    {
        "id": "d1",
        "resolvable": True,
        "resolved": False,
        "notes": [
            {"author": {"username": "laura"}, "body": "@heikki look", "system": False},
            {"author": {"username": "heikki"}, "body": "why?", "system": False},
        ],
    },
    {
        "id": "d2",
        "resolvable": True,
        "resolved": False,
        "notes": [{"author": {"username": "laura"}, "body": "note to self"}],
    },
    {"id": "d3", "resolvable": False, "notes": [{"author": {}, "system": True}]},
]


def gitlab_answers(over: dict | None = None) -> dict[tuple[str, str], Any]:
    answers: dict[tuple[str, str], Any] = {
        ("GET", f"{API}/user"): {"username": "laura", "id": 27056451},
        ("GET", f"{API}/merge_requests"): [MR],
        ("GET", f"{API}/projects/7"): {"archived": False},
        ("GET", f"{API}/projects/7/merge_requests/12/pipelines"): [
            {"id": 99, "status": "manual"}
        ],
        ("GET", f"{API}/projects/7/merge_requests/12/approvals"): {
            "approvals_required": 1,
            "approvals_left": 0,
            "approved_by": [{"user": {"username": "heikki"}}],
        },
        ("GET", f"{API}/projects/7/merge_requests/12/discussions"): DISCUSSIONS,
        ("GET", f"{API}/projects/7/pipelines/99/jobs"): [
            {"name": "start-review-app", "status": "manual", "allow_failure": True},
            {"name": "deploy", "status": "manual", "allow_failure": True},
            {"name": "gate", "status": "manual", "allow_failure": False},
        ],
        ("GET", f"{API}/projects/group%2Frepo/merge_requests/12"): MR,
        ("GET", f"{API}/projects/group/repo/merge_requests/12"): MR,
    }
    answers.update(over or {})
    return answers


class GitLabTests(unittest.TestCase):
    def test_discovery_normalises_an_mr(self) -> None:
        fake = Fake(gitlab_answers())
        adapter = gitlab.Adapter(connector("gitlab"), "secret", fake)
        (item,) = list(adapter.fetch(None))
        self.assertEqual(
            (item.kind, item.ext_key, item.ref), ("mr", "group/repo!12", "repo!12")
        )
        self.assertEqual(item.state, "open")
        mr = item.mr
        self.assertEqual(mr["pipeline"], "manual")
        self.assertEqual(mr["manual_jobs"], ["start-review-app", "gate"])
        self.assertEqual((mr["approvals"], mr["approved"]), ([1, 1], True))
        self.assertEqual((mr["threads_open"], mr["threads_on_me"]), (2, 1))
        self.assertEqual(mr["mentioned"], ["heikki"])
        self.assertEqual(mr["role"], ["author"])
        self.assertEqual(mr["legacy"], "mr:7:12")
        self.assertEqual(item.body, "See QA-1")
        # authored and assigned, open only, the token in a header and nowhere else
        lists = [c for c in fake.calls if c[1] == f"{API}/merge_requests"]
        self.assertEqual(
            [c[2]["scope"] for c in lists], ["created_by_me", "assigned_to_me"]
        )
        self.assertTrue(all(c[2]["state"] == "opened" for c in lists))
        self.assertFalse(any("secret" in json.dumps(c) for c in fake.calls))

    def test_incremental_fetch_takes_every_state_since(self) -> None:
        fake = Fake(gitlab_answers())
        adapter = gitlab.Adapter(
            connector("gitlab", discover=["review_requested"]), "t", fake
        )
        list(adapter.fetch("2026-12-01T00:00:00+00:00"))
        (listing,) = [c for c in fake.calls if c[1] == f"{API}/merge_requests"]
        self.assertEqual(listing[2]["updated_after"], "2026-12-01T00:00:00+00:00")
        self.assertNotIn("state", listing[2])
        self.assertEqual(listing[2]["reviewer_id"], "27056451")

    def test_archived_projects_are_left_out(self) -> None:
        fake = Fake(gitlab_answers({("GET", f"{API}/projects/7"): {"archived": True}}))
        self.assertEqual(
            list(gitlab.Adapter(connector("gitlab"), "t", fake).fetch(None)), []
        )

    def test_refresh_by_key_url_and_legacy(self) -> None:
        adapter = gitlab.Adapter(connector("gitlab"), "t", Fake(gitlab_answers()))
        for key in (
            "group/repo!12",
            "https://gitlab.com/group/repo/-/merge_requests/12",
        ):
            self.assertEqual(adapter.refresh(key).ext_key, "group/repo!12", key)
        self.assertIsNone(adapter.refresh("ENT-1"))
        self.assertTrue(adapter.owns("!12"))
        self.assertFalse(adapter.owns("ENT-1"))

    def test_routing_fetches_codeowners_and_paths(self) -> None:
        answers = gitlab_answers(
            {
                ("GET", f"{API}/projects/7/merge_requests/12/approval_state"): {
                    "rules": [
                        {
                            "rule_type": "code_owner",
                            "approvals_required": 1,
                            "approved": False,
                            "eligible_approvers": [{"username": "ian"}],
                        }
                    ]
                },
                ("GET", f"{API}/projects/7/merge_requests/12/diffs"): [
                    {"new_path": "a.py", "old_path": "a.py"}
                ],
            }
        )
        adapter = gitlab.Adapter(connector("gitlab", routing=True), "t", Fake(answers))
        (item,) = list(adapter.fetch(None))
        self.assertEqual((item.mr["codeowners"], item.mr["paths"]), (["ian"], ["a.py"]))

    def test_an_expired_token_says_so(self) -> None:
        fake = Fake({("GET", f"{API}/user"): (401, {}, None)})
        with self.assertRaisesRegex(TrackError, "expired"):
            list(gitlab.Adapter(connector("gitlab"), "t", fake).fetch(None))

    def test_the_deadline_stops_calls(self) -> None:
        client = Client({}, Fake({}), deadline=0)
        with self.assertRaisesRegex(TrackError, "out of time"):
            client.get("https://x/y")


PR = {
    "number": 5,
    "title": "Add it",
    "url": "https://github.com/rr-/oth/pull/5",
    "state": "OPEN",
    "isDraft": False,
    "mergeable": "MERGEABLE",
    "updatedAt": "2026-12-01T10:00:00Z",
    "body": "",
    "headRefName": "pr/stg-ecl",
    "baseRefName": "main",
    "headRefOid": "abc",
    "reviewDecision": None,
    "author": {"login": "rr-"},
    "repository": {"nameWithOwner": "rr-/oth"},
    "assignees": {"nodes": []},
    "reviewRequests": {"nodes": []},
    "latestReviews": {"nodes": []},
    "mergeQueueEntry": None,
    "autoMergeRequest": None,
    "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "SUCCESS"}}}]},
    "comments": {"totalCount": 1},
    "reviewThreads": {
        "nodes": [
            {
                "isResolved": False,
                "path": "a.py",
                "comments": {
                    "totalCount": 1,
                    "nodes": [{"author": {"login": "bot"}, "body": "nit"}],
                },
            }
        ]
    },
}


class GitHubTests(unittest.TestCase):
    def search(self, query: dict, payload: dict) -> dict:
        self.queries.append(payload["variables"].get("q"))
        return {
            "data": {
                "viewer": {"login": "rr-"},
                "search": {"pageInfo": {"hasNextPage": False}, "nodes": [PR, {}]},
            }
        }

    def test_search_and_normalise(self) -> None:
        self.queries: list[str] = []
        fake = Fake({("POST", "/graphql"): self.search})
        adapter = github.Adapter(connector("github", org="nh"), "t", fake)
        (item,) = list(adapter.fetch(None))  # three searches, one PR
        self.assertEqual(
            self.queries,
            [
                "is:pr author:@me is:open org:nh",
                "is:pr assignee:@me is:open org:nh",
                "is:pr review-requested:@me is:open org:nh",
            ],
        )
        self.assertEqual(
            (item.ext_key, item.ref, item.state), ("rr-/oth#5", "oth#5", "open")
        )
        mr = item.mr
        self.assertEqual(
            (mr["pipeline"], mr["approved"], mr["threads_on_me"]), ("success", True, 1)
        )
        self.assertEqual((mr["source_branch"], mr["notes"]), ("pr/stg-ecl", 2))
        list(adapter.fetch("2026-12-01T00:00:00Z"))
        self.assertIn(
            "is:pr author:@me updated:>=2026-12-01T00:00:00Z org:nh", self.queries
        )

    def test_states_and_reviews(self) -> None:
        merged = github.normalise({**PR, "state": "MERGED"}, "rr-")
        self.assertEqual(merged.state, "merged")
        asked = github.normalise(
            {
                **PR,
                "author": {"login": "other"},
                "reviewDecision": "REVIEW_REQUIRED",
                "reviewRequests": {"nodes": [{"requestedReviewer": {"login": "rr-"}}]},
                "mergeQueueEntry": {"state": "QUEUED"},
            },
            "rr-",
        )
        self.assertEqual(asked.mr["role"], ["reviewer"])
        self.assertEqual(asked.mr["requested"], ["rr-"])
        bot = github.normalise(
            {
                **PR,
                "latestReviews": {
                    "nodes": [
                        {
                            "author": {"login": "app", "__typename": "Bot"},
                            "state": "APPROVED",
                        },
                        {"author": {"login": "ana"}, "state": "APPROVED"},
                    ]
                },
            },
            "rr-",
            frozenset({"ana"}),
        )
        self.assertEqual(bot.mr["bots"], ["ana", "app"])
        self.assertEqual(
            (asked.mr["approved"], asked.mr["merge_queued"]), (False, True)
        )
        self.assertEqual(asked.mr["threads_on_me"], 0)

    def test_only_maintainers_merge(self) -> None:
        from track import state

        upstream = github.normalise(
            {
                **PR,
                "repository": {
                    "nameWithOwner": "llvm/llvm",
                    "viewerPermission": "READ",
                },
            },
            "rr-",
        )
        self.assertEqual(
            (upstream.mr["approved"], upstream.mr["can_merge"]), (False, False)
        )
        got = state.resolve_mr({**upstream.mr, "threads_on_me": 0}, "open", [])
        self.assertEqual((got.word, got.why), ("other", "waiting on the maintainers"))

    def test_errors_and_refresh(self) -> None:
        fake = Fake(
            {("POST", "/graphql"): {"errors": [{"message": "Bad credentials"}]}}
        )
        with self.assertRaisesRegex(TrackError, "Bad credentials"):
            list(github.Adapter(connector("github"), "t", fake).fetch(None))
        fake = Fake(
            {
                ("POST", "/graphql"): {
                    "data": {
                        "viewer": {"login": "rr-"},
                        "repository": {"pullRequest": PR},
                    }
                }
            }
        )
        adapter = github.Adapter(connector("github"), "t", fake)
        self.assertEqual(
            adapter.refresh("https://github.com/rr-/oth/pull/5").ext_key, "rr-/oth#5"
        )
        self.assertEqual(
            fake.calls[0][3]["variables"], {"owner": "rr-", "name": "oth", "number": 5}
        )


ISSUE = {
    "identifier": "ENT-4391",
    "title": "The thing",
    "url": "https://linear.app/nh/issue/ENT-4391/the-thing",
    "updatedAt": "2026-12-01T10:00:00Z",
    "state": {"name": "In Progress", "type": "started"},
    "assignee": {"name": "Piotr", "isMe": False},
    "creator": {"isMe": False},
    "labels": {"nodes": [{"name": "DRI: Laura"}]},
    "project": {"name": "VepaLabs"},
    "attachments": {
        "nodes": [
            {"url": "https://gitlab.com/g/r/-/merge_requests/3"},
            {"url": "https://example.com/doc"},
        ]
    },
}


class LinearTests(unittest.TestCase):
    def test_discovery_with_labels_counts_as_mine(self) -> None:
        filters: list[dict] = []

        def answer(query: dict, payload: dict) -> dict:
            filters.append(payload["variables"]["filter"])
            page = {"pageInfo": {"hasNextPage": False}, "nodes": [ISSUE]}
            if "issues(" in payload["query"]:
                return {"data": {"issues": page}}
            return {"data": {"viewer": {"assignedIssues": page}}}

        fake = Fake({("POST", "/graphql"): answer})
        adapter = linear.Adapter(
            connector("linear", discover=["assigned", "label:DRI: Laura"]), "t", fake
        )
        (item,) = list(adapter.fetch(None))
        self.assertEqual(
            (item.ext_key, item.state, item.parent_key),
            ("ENT-4391", "In Progress", "VepaLabs"),
        )
        self.assertTrue(item.ticket["mine"])
        self.assertEqual(item.links, ("https://gitlab.com/g/r/-/merge_requests/3",))
        self.assertEqual(filters[1]["labels"], {"name": {"eq": "DRI: Laura"}})
        self.assertIn("nin", json.dumps(filters[0]))
        list(adapter.fetch("2026-12-01T00:00:00Z"))
        self.assertEqual(filters[2], {"updatedAt": {"gt": "2026-12-01T00:00:00Z"}})
        self.assertEqual(
            fake.calls[0][3] and "Authorization" not in json.dumps(fake.calls[0][3]),
            True,
        )

    def test_refresh_by_url(self) -> None:
        fake = Fake({("POST", "/graphql"): {"data": {"issue": ISSUE}}})
        adapter = linear.Adapter(connector("linear"), "t", fake)
        self.assertFalse(adapter.refresh(ISSUE["url"]).ticket["mine"])
        self.assertEqual(fake.calls[0][3]["variables"], {"id": "ENT-4391"})


class ConfigTests(unittest.TestCase):
    def test_the_template_parses_and_every_kind_has_an_adapter(self) -> None:
        cfg = config.parse(tomllib.loads((ROOT / "config.laura.toml").read_text()))
        self.assertEqual(
            sorted(cfg.connectors),
            ["nh-github", "nh-gitlab", "nh-linear", "priv-github"],
        )
        self.assertEqual(cfg.identity("nordhealth").rules, "nordhealth")
        for kind in config.KINDS:
            self.assertTrue(connectors.adapter_class(kind))


def test_an_org_or_repos_connector_owns_only_its_own() -> None:
    # nh-github (org nordhealth-veterinary) claimed a private pull request,
    # so it was synced twice.
    org = github.Adapter(connector("github", org="nh"), "t", None)
    assert org.owns("nh/app#3")
    assert org.owns("https://github.com/NH/app/pull/3")
    assert not org.owns("Cirno-Labs/opentouhou#441")
    assert not org.owns("https://github.com/Cirno-Labs/opentouhou/pull/441")
    repos = github.Adapter(connector("github", repos=["a/b"]), "t", None)
    assert repos.owns("a/b#1")
    assert not repos.owns("a/c#1")
    anything = github.Adapter(connector("github"), "t", None)
    assert anything.owns("Cirno-Labs/opentouhou#441")
    assert not anything.owns("ENT-1")


# Writes, behind the live view's run actions: only fakes answer them.


def test_gitlab_merges_at_the_seen_head_and_retries_the_pipeline() -> None:
    path = f"{API}/projects/5/merge_requests/12"
    fake = Fake(
        {
            ("PUT", f"{path}/merge"): {"state": "merged"},
            ("POST", f"{API}/projects/5/pipelines/77/retry"): {"id": 77},
        }
    )
    lab = gitlab.Adapter(connector("gitlab"), "t", request=fake)
    remote = {"project_id": 5, "iid": 12, "head_sha": "abc", "pipeline_id": 77}
    assert lab.merge("group/repo!12", remote) == "merged"
    assert lab.retry("group/repo!12", remote) == "pipeline 77 retried"
    assert [c[:2] for c in fake.calls] == [
        ("PUT", f"{path}/merge"),
        ("POST", f"{API}/projects/5/pipelines/77/retry"),
    ]
    assert fake.calls[0][3] == {"sha": "abc"}
    try:
        lab.retry("group/repo!12", {"project_id": 5})
    except TrackError as error:
        assert "no pipeline" in str(error)
    else:
        raise AssertionError("retried without a pipeline")


def test_gitlab_adds_a_reviewer_to_those_there() -> None:
    path = f"{API}/projects/5/merge_requests/12"
    fake = Fake(
        {
            ("GET", f"{API}/users"): [{"id": 9}],
            ("GET", path): {"reviewers": [{"id": 4}]},
            ("PUT", path): {},
        }
    )
    lab = gitlab.Adapter(connector("gitlab"), "t", request=fake)
    said = lab.add_reviewer("group/repo!12", {"project_id": 5, "iid": 12}, "ana")
    assert said == "@ana asked to review"
    assert fake.calls[0][2]["username"] == "ana"
    assert fake.calls[-1] == ("PUT", path, {}, {"reviewer_ids": [4, 9]})


def test_github_merges_and_asks_for_a_review() -> None:
    pull = "/repos/o/r/pulls/3"
    fake = Fake(
        {
            ("PUT", f"{pull}/merge"): {"merged": True},
            ("POST", f"{pull}/requested_reviewers"): {},
        }
    )
    hub = github.Adapter(connector("github"), "t", request=fake)
    assert hub.merge("o/r#3", {"head_sha": "s"}) == "merged"
    assert hub.add_reviewer("o/r#3", {}, "ana") == "@ana asked to review"
    assert fake.calls == [
        ("PUT", f"{pull}/merge", {}, {"sha": "s"}),
        ("POST", f"{pull}/requested_reviewers", {}, {"reviewers": ["ana"]}),
    ]
    assert not hasattr(hub, "retry")
