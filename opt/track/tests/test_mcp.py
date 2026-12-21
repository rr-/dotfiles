"""The MCP tools end to end; skipped where the mcp package is missing
(run with: uv run --no-project --with mcp==1.30.0 python -m unittest)."""

from __future__ import annotations

import asyncio
import os
import unittest
import unittest.mock

from support import seed

try:
    from mcp.server.fastmcp.exceptions import ToolError

    from track import mcp
except ImportError:  # pragma: no cover
    mcp = None  # type: ignore[assignment]
    ToolError = Exception  # type: ignore[assignment,misc]

PLAN = """# demo

| id | parent | item | size | status |
|----|--------|------|------|--------|
| a  |        | A    | M    | wip    |
| b  |        | B    | M    | todo   |
"""


@unittest.skipIf(mcp is None, "needs the mcp package")
class McpTests(unittest.TestCase):
    def setUp(self) -> None:
        assert mcp is not None
        self.store = mcp.store
        self.assertTrue(str(self.store.path).startswith(os.environ["TRACK_HOME"]))
        for name in self.store.projects():
            self.store.remove(name)
        seed(self.store, "demo", PLAN)

    def test_one_bulk_regroups_done_tickets_under_new_groups(self) -> None:
        assert mcp is not None
        mcp.track_set("a", "done", project="demo")
        mcp.track_set("b", "done", project="demo")
        said = mcp.track_bulk(
            {"a": {"under": "history"}, "b": {"under": "older"}},
            project="demo",
            add=[
                {"id": "history", "item": "History"},
                {"id": "older", "item": "Older", "under": "history"},
            ],
        )
        self.assertIn("history: added", said)
        plan = self.store.load("demo")
        self.assertEqual(
            [(r["id"], d) for r, d in plan.tree()],
            [("history", 0), ("a", 1), ("older", 1), ("b", 2)],
        )
        self.assertEqual(plan.states()["history"], "done")
        mcp.track_move("b", under="-", project="demo")
        self.assertEqual(self.store.load("demo").row("b")["parent"], "")

    def test_same_tools_as_track_plus_handoff(self) -> None:
        assert mcp is not None
        tools = {t.name for t in asyncio.run(mcp.server.list_tools())}
        for name in (
            "track_projects track_list track_show track_next track_set "
            "track_note track_decision_ask track_decisions "
            "track_decision_answer track_decision_reply track_decision_withdraw "
            "track_add track_split track_update track_move track_delete "
            "track_bulk track_new track_owner track_rename_project "
            "track_delete_project track_handoff"
        ).split():
            self.assertIn(name, tools)

    def test_a_call_is_events_and_errors_change_nothing(self) -> None:
        assert mcp is not None
        self.assertIn(
            "b: todo → agent·work (wip is now agent·work)",
            mcp.track_set("b", "wip", project="demo"),
        )
        events = self.store.db.execute(
            "SELECT kind, actor FROM events ORDER BY id DESC LIMIT 2"
        ).fetchall()
        self.assertEqual(
            [tuple(e) for e in events], [("change", "agent"), ("status", "agent")]
        )
        with self.assertRaisesRegex(ValueError, "track_handoff"):
            mcp.track_note("x", "a", "handoff", project="demo")  # type: ignore[arg-type]

    def test_handoff_moves_the_state_with_the_note(self) -> None:
        assert mcp is not None
        said = mcp.track_handoff(
            "a", "- PR #3 open", "review", branch="pr/a", project="demo"
        )
        self.assertIn("next review", said)
        self.assertEqual(self.store.load("demo").row("a")["status"], "user")
        self.assertIn("PR #3 open", mcp.track_show("a", project="demo"))

    def test_tickets_take_links_and_track_link_any_url(self) -> None:
        assert mcp is not None
        from track import links

        doc = "https://example.com/spec"
        mcp.track_add("c", "S", "C", project="demo", links=[doc])
        said = mcp.track_update("c", {"id": "d"}, project="demo", links=[])
        self.assertIn("d", said)
        run = "https://github.com/a/b/actions/runs/9"
        self.assertIn(
            "linked",
            str(
                asyncio.run(
                    mcp.server.call_tool(
                        "track_link", {"a": "demo/d", "b": run, "title": "CI run"}
                    )
                )
            ),
        )
        got = links.of(self.store, self.store.item_id("demo", "d"))
        self.assertEqual([link.line() for link in got], [doc, f"CI run  {run}"])


if __name__ == "__main__":
    unittest.main()


@unittest.skipIf(mcp is None, "needs the mcp package")
class RemoteToolTests(unittest.TestCase):
    def setUp(self) -> None:
        from test_remote import CFG, GITLAB, mr

        from track import remote as rem

        assert mcp is not None
        self.store = mcp.store
        self.store.db.execute("DELETE FROM links")
        self.store.db.execute(
            "UPDATE items SET deleted = 'x' WHERE kind IN ('ticket', 'mr')"
        )
        rem.write(self.store, CFG, GITLAB, mr(pipeline="failed"))
        patcher = unittest.mock.patch("track.config.load", lambda: CFG)
        patcher.start()
        self.addCleanup(patcher.stop)
        spawn = unittest.mock.patch("track.sync.detach", lambda args: None)
        spawn.start()
        self.addCleanup(spawn.stop)

    def call(self, name: str, **args: object) -> object:
        assert mcp is not None
        result = asyncio.run(mcp.server.call_tool(name, args))
        return result[1] if isinstance(result, tuple) else result

    def test_track_actions_lists_what_can_be_actioned(self) -> None:
        one = str(self.call("track_actions", id="!12"))
        self.assertIn("🔴✗ repo!12  pipeline failed", one)
        self.assertIn(
            "1. retry: retry the pipeline (run) — unavailable: nh-gitlab has read"
            " access, not write",
            one,
        )
        self.assertIn("2. fix ci: hand the failed job to the agent (dispatch)", one)
        self.assertIn("2. fix ci", str(self.call("track_actions")))
        # Listing never runs one: nothing waits on an agent.
        self.assertNotIn("m1", str(self.call("track_now", everything=True)))

    def test_reads_bury_and_sync(self) -> None:
        text = self.call("track_now")
        self.assertIn("🔴✗ nh    repo!12  pipeline failed", str(text))
        elsewhere = self.call("track_now", project="no-such-project")
        self.assertNotIn("repo!12", str(elsewhere))
        item = self.call("track_item", key="!12")
        self.assertEqual(item["whose"]["reason"], "ci")  # type: ignore[index]
        items = self.call("track_items", kind="mr")
        self.assertEqual(items["total"], 1)  # type: ignore[index]
        self.assertIn("buried", str(self.call("track_bury", key="!12")))
        self.assertEqual(self.call("track_items")["total"], 0)  # type: ignore[index]
        said = self.call("track_sync")
        self.assertTrue(said.get("started") or said.get("already_running"))  # type: ignore[union-attr]


@unittest.skipIf(mcp is None, "needs the mcp package")
class NordhealthToolTests(RemoteToolTests):
    test_reads_bury_and_sync = None  # type: ignore[assignment]

    def setUp(self) -> None:
        super().setUp()
        from test_nordhealth import NH

        patcher = unittest.mock.patch("track.config.load", lambda: NH)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_tasks_nudges_and_work(self) -> None:
        said = self.call(
            "track_action_propose",
            action_id="t1",
            kind="verify_qa",
            keys=["!12"],
            detail={"summary": "verify it"},
        )
        self.assertEqual(said["status"], "proposed")  # type: ignore[index]
        work = self.call("track_work_actions")
        kinds = [a["kind"] for a in work["actions"]]  # type: ignore[index]
        self.assertIn("task_flagged", kinds)
        self.assertIn("check_pipeline", kinds)
        self.call("track_action_status", action_id="t1", status="done")
        self.assertEqual(self.call("track_tasks")["total"], 0)  # type: ignore[index]
        with self.assertRaises(ToolError):
            self.call("track_nudge", keys=["!12"], waiting_for="ian")
        cleared = self.call(
            "track_nudge", keys=["!12"], waiting_for="ian", cleared=True
        )
        self.assertEqual(cleared["keys"][0]["kind"], "nudge_cleared")  # type: ignore[index]
        self.assertIn("problems", self.call("track_may_nudge", keys=["!12"]))  # type: ignore[arg-type]
