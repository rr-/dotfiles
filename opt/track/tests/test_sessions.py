"""Sessions, their scope, the news they are told and the waiter that wakes
an idle one. The payloads are shaped as the harnesses send them: Claude
Code's (session_id, transcript_path, cwd, hook_event_name) and Codex's
(recorded from Codex 0.174.0: a thread UUID as session_id, a turn_id, a
rollout under CODEX_HOME as transcript_path)."""

from __future__ import annotations

import dataclasses
import io
import json
import os
import subprocess
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from test_messages import GITHUB, pr
from test_remote import CFG

from support import StoreCase, seed
from track import bus, changes, inbox, messages, receipts, sessions, waiter
from track import remote as rem
from track.store import SCHEMA_VERSION

PLAN = """# demo

| id | parent | item | size | status |
|----|--------|------|------|--------|
| a  |        | A    | M    | review |
| b  |        | B    | M    | landing |
"""
OTHER = PLAN.replace("# demo", "# other")
THREAD = "01a24aa9-b4eb-7eb3-8e98-1d450163922a"
CODEX_HOME = "/home/x/.codex-web"


def git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def claude(event: str, cwd: Path, session: str = "c1", **more: object) -> dict:
    return {
        "session_id": session,
        "transcript_path": f"/home/x/.claude/projects/p/{session}.jsonl",
        "cwd": str(cwd),
        "permission_mode": "default",
        "hook_event_name": event,
        **more,
    }


def codex(event: str, cwd: Path, **more: object) -> dict:
    return {
        "session_id": THREAD,
        "turn_id": "01a24aaa-6f7a-7c01-bcb7-0cc9dea5c4f4",
        "transcript_path": f"{CODEX_HOME}/sessions/2026/12/06/rollout-{THREAD}.jsonl",
        "cwd": str(cwd),
        "hook_event_name": event,
        "permission_mode": "bypassPermissions",
        "model": "gpt-5.5",
        **more,
    }


def merged():  # type: ignore[no-untyped-def]
    found = pr()
    mr = found.mr | {"state": "merged", "conflicts": False}
    return dataclasses.replace(found, state="merged", mr=mr)


class SessionCase(StoreCase):
    def setUp(self) -> None:
        super().setUp()
        self.env = patch.dict(os.environ, {"TRACK_HOME": str(self.root / "home")})
        self.env.start()
        self.addCleanup(self.env.stop)
        later = patch.object(receipts, "check_later")
        later.start()
        self.addCleanup(later.stop)
        os.environ.pop("TRACK_AGENT", None)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "f").write_text("x")
        git(self.repo, "add", "f")
        git(self.repo, "-c", "commit.gpgsign=false", "commit", "-qm", "x")
        seed(self.store, "demo", PLAN, repos=[str(self.repo)])

    def hook(self, payload: dict, event: str = "UserPromptSubmit") -> str:
        out = inbox.hook(self.store, json.dumps(payload), event)
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""

    def move(self, project: str, ticket: str, state: str) -> None:
        """A state move the user makes in the live view."""
        changes.set_status(self.store, self.store.load(project), ticket, state)


class RowTests(SessionCase):
    def test_the_table_comes_with_its_own_version(self) -> None:
        self.assertGreaterEqual(SCHEMA_VERSION, 6)
        columns = {r[1] for r in self.store.db.execute("PRAGMA table_info(sessions)")}
        self.assertIn("last_event", columns)

    def test_a_claude_session(self) -> None:
        git(self.repo, "switch", "-qc", "pr/a")
        row = sessions.register(
            self.store, claude("SessionStart", self.repo, source="startup"), {}
        )
        assert row is not None
        self.assertEqual((row["harness"], row["agent"]), ("claude", "kuu"))
        self.assertEqual((row["thread"], row["branch"]), ("", "pr/a"))
        self.assertEqual(row["item"], self.store.item_id("demo", "a"))

    def test_a_codex_session_keeps_its_thread_and_home(self) -> None:
        env = {"CODEX_HOME": CODEX_HOME, "TRACK_AGENT": "koko", "TMUX_PANE": "%3"}
        row = sessions.register(self.store, codex("SessionStart", self.repo), env)
        assert row is not None
        self.assertEqual((row["harness"], row["agent"]), ("codex", "koko"))
        self.assertEqual((row["thread"], row["codex_home"]), (THREAD, CODEX_HOME))
        self.assertEqual((row["pane"], row["item"]), ("%3", None))
        # its hooks may run under the shared daemon: no pid, the rollout instead
        self.assertIsNone(row["pid"])
        self.assertTrue(row["transcript"].startswith(f"{CODEX_HOME}/sessions/"))

    def test_a_thread_is_found_from_its_rollout_or_not_at_all(self) -> None:
        home = self.root / "codex"
        day = home / "sessions" / "2026" / "12" / "06"
        day.mkdir(parents=True)
        meta = {"id": THREAD, "cwd": "/w", "timestamp": "2026-12-06T10:00:00Z"}
        line = json.dumps({"type": "session_meta", "payload": meta})
        (day / "rollout-1.jsonl").write_text(line + "\n")
        at = "2026-12-06T10:01:00+00:00"
        self.assertEqual(sessions.find_thread(str(home), "/w", at), THREAD)
        self.assertEqual(sessions.find_thread(str(home), "/elsewhere", at), "")
        other = meta | {"id": "02" + THREAD[2:]}
        (day / "rollout-2.jsonl").write_text(
            json.dumps({"type": "session_meta", "payload": other}) + "\n"
        )
        self.assertEqual(sessions.find_thread(str(home), "/w", at), "")  # two

    def test_a_tool_call_only_moves_last_active(self) -> None:
        sessions.register(self.store, claude("UserPromptSubmit", self.repo), {})
        sessions.set_status(self.store, "c1", "idle")
        with patch.object(sessions, "listing") as listing:
            row = sessions.register(
                self.store, claude("PostToolUse", self.repo), {}, full=False
            )
        listing.assert_not_called()
        assert row is not None
        self.assertEqual(row["status"], "working")


class ScopeTests(SessionCase):
    def scope(self, cwd: Path, agent: str = "kuu") -> sessions.Scope:
        row = sessions.register(
            self.store, claude("x", cwd), {"TRACK_AGENT": agent}, pid=0
        )
        assert row is not None
        return sessions.scope(self.store, row)

    def test_the_branchs_item_decides(self) -> None:
        seed(self.store, "other", OTHER, repos=[str(self.repo)])
        git(self.repo, "switch", "-qc", "pr/a")
        found = self.scope(self.repo)
        self.assertEqual((found.projects, found.why), ({"demo"}, "branch"))

    def test_one_project_listing_the_repository(self) -> None:
        self.assertEqual(self.scope(self.repo).projects, {"demo"})

    def test_two_projects_and_no_owner_hear_nothing(self) -> None:
        seed(self.store, "other", OTHER, repos=[str(self.repo)])
        found = self.scope(self.repo)
        self.assertEqual((found.projects, found.forges), (frozenset(), frozenset()))
        self.assertFalse(found.keep({"project": "demo"}))

    def test_the_owner_picks_once_projects_have_one(self) -> None:
        seed(self.store, "other", OTHER, repos=[str(self.repo)])
        self.store.set_owner("other", "koko")
        self.assertEqual(self.scope(self.repo, "koko").projects, {"other"})
        self.assertEqual(self.scope(self.repo, "kuu").projects, {"demo"})

    def test_a_project_owned_by_another_agent_is_not_heard(self) -> None:
        self.store.set_owner("demo", "koko")
        found = self.scope(self.repo, "kuu")
        self.assertEqual((found.projects, found.why), (frozenset(), "owned by others"))
        git(self.repo, "switch", "-qc", "pr/a")
        self.assertEqual(self.scope(self.repo, "kuu").projects, frozenset())
        self.assertEqual(self.scope(self.repo, "koko").projects, {"demo"})

    def test_an_unlisted_repository_keeps_its_forge_remotes(self) -> None:
        clone = self.root / "clone"
        clone.mkdir()
        git(clone, "init", "-q", "-b", "main")
        git(clone, "remote", "add", "origin", "git@github.com:o/r.git")
        found = self.scope(clone)
        self.assertEqual(found.forges, {"github.com/o/r"})
        self.assertTrue(found.keep({"repos": ["github.com/o/r"]}))
        self.assertFalse(found.keep({"project": "demo", "repos": []}))


class NewsTests(SessionCase):
    def test_the_users_own_moves_ride_along(self) -> None:
        self.assertEqual(
            self.hook(claude("SessionStart", self.repo), "SessionStart")[:7], "Waiting"
        )
        self.move("demo", "a", "done")
        text = self.hook(claude("UserPromptSubmit", self.repo))
        self.assertIn("the user moved demo/a from user·review to done", text)
        self.assertEqual(self.hook(claude("UserPromptSubmit", self.repo)), "")

    def test_the_previous_owner_hears_once_that_a_project_left(self) -> None:
        self.store.set_owner("demo", "kuu")
        with patch.dict(os.environ, {"TRACK_AGENT": "kuu"}):
            self.hook(claude("SessionStart", self.repo), "SessionStart")
            changes.set_owner(self.store, "demo", "koko")
            self.move("demo", "a", "done")
            text = self.hook(claude("UserPromptSubmit", self.repo))
            self.assertIn("demo moved from kuu to koko; its news goes to koko", text)
            self.assertNotIn("demo/a", text)
            self.assertEqual(self.hook(claude("UserPromptSubmit", self.repo)), "")

    def test_a_session_started_after_a_move_does_not_hear_it_again(self) -> None:
        self.move("demo", "a", "done")
        first = self.hook(claude("SessionStart", self.repo), "SessionStart")
        self.assertNotIn("demo/a", first)
        self.assertIn("demo/b is agent·land: it waits on you", first)
        self.assertEqual(self.hook(claude("UserPromptSubmit", self.repo)), "")

    def test_the_gate_stops_after_one_query(self) -> None:
        self.hook(claude("SessionStart", self.repo), "SessionStart")
        with patch.object(inbox, "unseen") as unseen:
            self.assertEqual(self.hook(claude("UserPromptSubmit", self.repo)), "")
        unseen.assert_not_called()

    def test_forge_facts_reach_the_repository_of_the_change(self) -> None:
        clone = self.root / "clone"
        clone.mkdir()
        git(clone, "init", "-q", "-b", "main")
        git(
            clone,
            "remote",
            "add",
            "origin",
            "git@github.com:Cirno-Labs/opentouhou-cases.git",
        )
        rem.write(self.store, CFG, GITHUB, pr())
        self.hook(claude("SessionStart", clone), "SessionStart")
        rem.write(self.store, CFG, GITHUB, merged())
        text = self.hook(claude("UserPromptSubmit", clone))
        self.assertIn('opentouhou-cases#2: state "open" → "merged"', text)
        self.hook(claude("SessionStart", self.repo, "c2"), "SessionStart")
        rem.write(self.store, CFG, GITHUB, pr())
        self.assertEqual(self.hook(claude("UserPromptSubmit", self.repo, "c2")), "")
        self.assertIn('"merged" → "open"', self.hook(claude("UserPromptSubmit", clone)))

    def test_which_lines_wake(self) -> None:
        self.assertTrue(sessions.wakes({"type": "item_message"}))
        self.assertTrue(sessions.wakes({"type": "answer"}))
        self.assertTrue(
            sessions.wakes(
                {
                    "type": "state",
                    "from": "user",
                    "from_reason": "review",
                    "to": "agent",
                    "to_reason": "land",
                }
            )
        )
        self.assertTrue(
            sessions.wakes(
                {
                    "type": "state",
                    "from": "agent",
                    "from_reason": "work",
                    "to": "agent",
                    "to_reason": "reply",
                }
            )
        )
        self.assertFalse(
            sessions.wakes({"type": "state", "from": "agent", "to": "done"})
        )
        self.assertTrue(
            sessions.wakes({"type": "forge", "changed": {"state": ["open", "merged"]}})
        )
        self.assertFalse(
            sessions.wakes({"type": "forge", "changed": {"pipeline": ["a", "failed"]}})
        )
        # A git review comment wakes: the user is reading, waiting on an
        # answer. A commit's verdict only rides along.
        self.assertTrue(sessions.wakes({"type": "review", "record": {"id": "c1"}}))
        self.assertFalse(
            sessions.wakes({"type": "review", "record": {"type": "approval"}})
        )

    def test_the_tool_hook_adds_unread_news(self) -> None:
        payload = codex(
            "PostToolUse", self.repo, tool_name="Bash", tool_input={"command": "ls"}
        )
        self.assertEqual(bus.news(payload, self.store.path), "")  # no first look yet
        self.hook(codex("SessionStart", self.repo), "SessionStart")
        messages.post(self.store, self.store.item_id("demo", "a"), "rebase it")
        out = json.loads(bus.news(payload, self.store.path))["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "PostToolUse")
        self.assertIn('message on demo/a: "rebase it"', out["additionalContext"])
        self.assertEqual(bus.news(payload, self.store.path), "")

    def test_lines_past_the_cap_stay_unread(self) -> None:
        self.hook(claude("SessionStart", self.repo), "SessionStart")
        item = self.store.item_id("demo", "a")
        for n in range(6):
            messages.post(self.store, item, f"m{n} " + "x" * 2500)
        first = self.hook(claude("UserPromptSubmit", self.repo))
        self.assertIn("m2 ", first)
        self.assertNotIn("m3 ", first)
        self.assertIn("3 more, still unread", first)
        # no event since, but the gate stays open while lines wait
        second = self.hook(claude("UserPromptSubmit", self.repo))
        self.assertIn("m3 ", second)
        self.assertIn("m5 ", second)
        self.assertNotIn("more", second)
        self.assertEqual(self.hook(claude("UserPromptSubmit", self.repo)), "")

    def test_session_end(self) -> None:
        self.hook(claude("SessionStart", self.repo), "SessionStart")
        inbox.ended(self.store, json.dumps(claude("SessionEnd", self.repo)))
        self.assertEqual(sessions.get(self.store, "c1")["status"], "ended")


class WaiterTests(SessionCase):
    def setUp(self) -> None:
        super().setUp()
        self.hook(claude("SessionStart", self.repo), "SessionStart")
        self.hook(claude("UserPromptSubmit", self.repo))
        sessions.set_status(self.store, "c1", "idle")

    def wait(self, then, deliver=None) -> tuple[int, str]:  # type: ignore[no-untyped-def]
        calls = iter(then)

        def sleep(_: float) -> None:
            next(calls, lambda: None)()

        err = io.StringIO()
        with redirect_stderr(err), patch.object(sessions, "alive", return_value=True):
            code = waiter.wait(
                self.store, "c1", 0, limit=5, deliver=deliver, sleep=sleep
            )
        return code, err.getvalue()

    def message(self) -> None:
        messages.post(self.store, self.store.item_id("demo", "a"), "start on a")

    def test_a_message_wakes_claude_and_a_move_rides_along(self) -> None:
        code, err = self.wait([lambda: self.move("demo", "a", "done"), self.message])
        self.assertEqual(code, 2)
        self.assertIn('message on demo/a: "start on a"', err)
        self.assertNotIn("moved", err)
        text = self.hook(claude("UserPromptSubmit", self.repo))
        self.assertIn("the user moved demo/a", text)
        self.assertNotIn("start on a", text)

    def test_it_stops_when_the_session_is_active_again(self) -> None:
        def prompt() -> None:
            self.hook(claude("UserPromptSubmit", self.repo))
            self.message()

        self.assertEqual(self.wait([prompt]), (0, ""))
        self.assertIn("start on a", self.hook(claude("UserPromptSubmit", self.repo)))

    def test_it_stops_when_a_newer_waiter_comes(self) -> None:
        self.assertEqual(self.wait([lambda: waiter.claim("c1"), self.message]), (0, ""))

    def test_it_stops_when_the_pid_is_gone(self) -> None:
        self.store.db.execute("UPDATE sessions SET pid = 2147483646")
        self.assertEqual(
            waiter.wait(self.store, "c1", 0, limit=5, sleep=lambda _: None), 0
        )
        self.assertEqual(sessions.get(self.store, "c1")["status"], "ended")

    def test_codex_is_queued_into_its_thread(self) -> None:
        self.store.db.execute(
            "UPDATE sessions SET harness = 'codex', thread = ?, codex_home = ?",
            (THREAD, CODEX_HOME),
        )
        done = subprocess.CompletedProcess([], 0, "", "")
        with patch.object(waiter.subprocess, "run", return_value=done) as run:
            code, _ = self.wait([self.message])
        self.assertEqual(code, 0)
        args, kwargs = run.call_args
        self.assertEqual(
            args[0][:6],
            [
                "codex",
                "-c",
                'cli_auth_credentials_store="file"',
                "queue",
                "--thread",
                THREAD,
            ],
        )
        self.assertIn("start on a", args[0][7])
        self.assertEqual(kwargs["env"]["CODEX_HOME"], CODEX_HOME)

    def test_news_that_could_not_be_queued_stays_unread(self) -> None:
        self.store.db.execute("UPDATE sessions SET harness = 'codex'")
        code, _ = self.wait([self.message], deliver=lambda row, text: False)
        self.assertEqual(code, 0)
        self.assertIn("start on a", self.hook(claude("UserPromptSubmit", self.repo)))

    def test_the_stop_hook_marks_it_idle(self) -> None:
        sessions.set_status(self.store, "c1", "working")
        stdin = io.StringIO(json.dumps(claude("Stop", self.repo)))
        with (
            patch("sys.stdin", stdin),
            patch.object(waiter, "wait", return_value=0) as wait,
            self.assertRaises(SystemExit),
            redirect_stdout(io.StringIO()),
        ):
            waiter.main([], self.store)
        self.assertEqual(sessions.get(self.store, "c1")["status"], "idle")
        self.assertEqual(wait.call_args[0][1], "c1")


class CodexWaiterTests(SessionCase):
    def setUp(self) -> None:
        super().setUp()
        self.rollout = self.root / "rollout.jsonl"
        self.rollout.write_text("{}\n")
        payload = codex("SessionStart", self.repo, transcript_path=str(self.rollout))
        self.hook(payload, "SessionStart")
        sessions.set_status(self.store, THREAD, "idle")

    def wait(self, then) -> int:  # type: ignore[no-untyped-def]
        calls = iter(then)
        sent: list[str] = []

        def deliver(row, text) -> bool:  # type: ignore[no-untyped-def]
            sent.append(text)
            return True

        def sleep(_: float) -> None:
            next(calls, lambda: None)()

        with patch.object(waiter, "LIMIT", 0.0):  # Codex has no timeout
            code = waiter.wait(self.store, THREAD, 0, deliver=deliver, sleep=sleep)
        self.sent = sent
        return code

    def test_a_rollout_quiet_for_a_day_ends_it(self) -> None:
        def quiet() -> None:
            old = time.time() - sessions.QUIET - 60
            os.utime(self.rollout, (old, old))

        self.assertEqual(self.wait([lambda: None, quiet]), 0)
        self.assertEqual(sessions.get(self.store, THREAD)["status"], "ended")
        self.assertEqual(self.sent, [])

    def test_a_live_rollout_keeps_it_waiting_for_news(self) -> None:
        def message() -> None:
            messages.post(self.store, self.store.item_id("demo", "a"), "go")

        self.assertEqual(self.wait([lambda: None, lambda: None, message]), 0)
        self.assertIn('"go"', self.sent[0])

    def test_session_end_stops_it(self) -> None:
        def end() -> None:
            inbox.ended(self.store, json.dumps(codex("SessionEnd", self.repo)))

        self.assertEqual(self.wait([end]), 0)
        self.assertEqual(self.sent, [])

    def test_a_tool_call_stops_it(self) -> None:
        payload = codex("PostToolUse", self.repo, transcript_path=str(self.rollout))

        def busy() -> None:
            bus.news(payload, self.store.path)

        self.assertEqual(self.wait([busy]), 0)
        self.assertEqual(self.sent, [])


class HoldTests(SessionCase):
    """Rule 4: a ticket that one live session acted on is its alone."""

    def register(self, session: str, cwd: Path | None = None):  # type: ignore[no-untyped-def]
        row = sessions.register(
            self.store, claude("x", cwd or self.repo, session), {}, pid=0
        )
        assert row is not None
        return row

    def act(self, session: str, tool: str, **given: object) -> None:
        payload = claude("PostToolUse", self.repo, session)
        payload |= {"tool_name": f"mcp__track__{tool}", "tool_input": given}
        bus.acted_on(self.store, self.register(session), payload)

    def hears(self, session: str, ticket: str) -> bool:
        found = sessions.scope(self.store, self.register(session))
        return found.keep({"project": "demo", "ticket": ticket})

    def test_the_session_that_acted_hears_its_ticket_alone(self) -> None:
        self.register("c2")
        self.act("c1", "track_handoff", id="a", next="continue")
        self.assertTrue(self.hears("c1", "a"))
        self.assertFalse(self.hears("c2", "a"))
        self.assertTrue(self.hears("c2", "b"))  # nobody holds b

    def test_the_latest_session_to_act_takes_the_ticket(self) -> None:
        self.act("c1", "track_note", id="a", project="demo", text="x")
        self.act("c2", "track_set", id="a", state="done")
        self.assertEqual(sessions.holder(self.store, "demo", "a"), "c2")
        self.assertFalse(self.hears("c1", "a"))
        self.assertTrue(self.hears("c2", "a"))

    def test_reading_a_ticket_holds_nothing(self) -> None:
        self.act("c1", "track_show", id="a")
        self.assertEqual(sessions.holder(self.store, "demo", "a"), "")

    def test_an_ended_holder_lets_go(self) -> None:
        self.act("c1", "track_handoff", id="a", next="continue")
        sessions.set_status(self.store, "c1", "ended")
        self.assertTrue(self.hears("c2", "a"))

    def test_a_quiet_holder_lets_go(self) -> None:
        self.act("c1", "track_handoff", id="a", next="continue")
        self.store.db.execute(
            "UPDATE sessions SET last_active = '2000-01-01T00:00:00' WHERE id = 'c1'"
        )
        self.assertTrue(self.hears("c2", "a"))

    def test_the_branchs_ticket_is_held(self) -> None:
        git(self.repo, "switch", "-qc", "pr/a")
        self.act("c1", "track_show", id="b")
        git(self.repo, "switch", "-q", "main")
        self.assertEqual(sessions.holder(self.store, "demo", "a"), "c1")
        self.assertFalse(self.hears("c2", "a"))

    def test_release_lets_go_of_one_ticket(self) -> None:
        self.act("c1", "track_handoff", id="a", next="continue")
        self.act("c1", "track_note", id="b", text="x")
        self.act("c1", "track_release", id="a")
        self.assertEqual(sessions.holder(self.store, "demo", "a"), "")
        self.assertEqual(sessions.holder(self.store, "demo", "b"), "c1")
        self.assertTrue(self.hears("c2", "a"))

    def test_release_without_an_id_lets_go_of_everything(self) -> None:
        self.act("c1", "track_handoff", id="a", next="continue")
        self.act("c1", "track_note", id="b", text="x")
        self.act("c2", "track_release")  # another session's release
        self.assertEqual(sessions.holder(self.store, "demo", "a"), "c1")
        self.act("c1", "track_release")
        self.assertEqual(sessions.holder(self.store, "demo", "a"), "")
        self.assertEqual(sessions.holder(self.store, "demo", "b"), "")
