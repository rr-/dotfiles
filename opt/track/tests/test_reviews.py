from __future__ import annotations

import datetime
import io
import json
import os
import sqlite3
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from support import StoreCase, seed
from track import changes, inbox, reviews, sessions
from track.config import Config, parse
from track.model import TrackError
from track.store import SCHEMA_VERSION, SqliteStore

PLAN = """# demo

| id | parent | item | size | status |
|----|--------|------|------|--------|
| a  |        | A    | M    | wip    |
| b  |        | B    | M    | wip    |
"""

COMMENT = {
    "id": "c1",
    "author": "me",
    "text": "why?",
    "created": "2026-12-05T10:00:00Z",
    "reply_to": None,
    "status": "open",
    "branch": "pr/a",
    "commit_title": "Add a",
    "path": "a.txt",
    "side": "new",
    "line_text": "a",
    "before": [],
    "after": [],
    "hunk": "",
    "line": 1,
}
REPLY = {
    "id": "r1",
    "author": "claude",
    "text": "because",
    "created": "2026-12-05T10:01:00Z",
    "reply_to": "c1",
}
APPROVAL = {
    "type": "approval",
    "commit_title": "Add a",
    "approved": True,
    "changes_requested": False,
}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "HOME": "/nonexistent",
            "PATH": "/usr/bin:/bin",
        },
    ).stdout


class ReviewCase(StoreCase):
    def setUp(self) -> None:
        super().setUp()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("base\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "Base")
        git(self.repo, "switch", "-qc", "pr/a")
        (self.repo / "a.txt").write_text("a\n")
        git(self.repo, "commit", "-qam", "Add a")
        seed(self.store, "demo", PLAN, repos=[str(self.repo)])
        self.ctx = self.context("pr/a")

    def context(self, branch: str | None) -> str:
        return json.dumps(
            {
                "git_dir": str(self.repo / ".git"),
                "worktree": str(self.repo),
                "branch": branch,
            }
        )

    def call(self, op: str, stdin: str = "", ctx: str | None = None) -> str:
        out = io.StringIO()
        with patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(out):
            reviews.store_main([op, ctx or self.ctx], self.store)
        return out.getvalue()

    def put(self, *records: dict, ctx: str | None = None) -> None:
        for rec in records:
            self.call("append", json.dumps(rec) + "\n", ctx)

    def load(self) -> list[dict]:
        return [json.loads(line) for line in self.call("load").splitlines()]

    def item(self, ticket: str) -> int:
        return self.store.item_id("demo", ticket)


class StoreProtocolTests(ReviewCase):
    def test_records_round_trip_as_threads_messages_and_events(self) -> None:
        self.put(COMMENT, REPLY, APPROVAL, {"id": "c1", "status": "resolved"})
        loaded = self.load()
        self.assertEqual(loaded[0], COMMENT | {"status": "resolved"})
        self.assertEqual(loaded[1], REPLY)
        self.assertEqual(loaded[2], APPROVAL)
        thread = self.store.db.execute(
            "SELECT * FROM threads WHERE kind = 'code'"
        ).fetchone()
        self.assertEqual(thread["item"], self.item("a"))
        self.assertEqual(thread["status"], "resolved")
        self.assertEqual(thread["question"], "why?")
        anchor = json.loads(thread["anchor"])
        self.assertEqual(anchor["repo"], str(self.repo.resolve()))
        self.assertEqual(anchor["branch"], "pr/a")
        self.assertEqual(anchor["line_text"], "a")
        kinds = [e["kind"] for e in self.store.events.of(self.item("a"))]
        self.assertEqual(
            kinds[-4:],
            ["review_comment", "review_reply", "review_verdict", "review_update"],
        )
        # decisions never see code threads
        self.assertEqual(self.store.decisions("demo"), [])

    def test_a_branch_no_item_claims_keeps_its_thread_until_one_does(self) -> None:
        self.put(COMMENT | {"id": "x1", "branch": "pr/zz"}, ctx=self.context("pr/zz"))
        self.assertEqual(self.load()[0]["id"], "x1")
        row = self.store.db.execute("SELECT item FROM threads").fetchone()
        self.assertIsNone(row["item"])
        self.store.links.add(self.item("b"), "pr/zz", "branch")
        self.put(APPROVAL, ctx=self.context("pr/zz"))
        row = self.store.db.execute("SELECT item FROM threads").fetchone()
        self.assertEqual(row["item"], self.item("b"))

    def test_drop_forgets_landed_threads_and_verdicts(self) -> None:
        self.put(COMMENT, REPLY, APPROVAL)
        before = self.call("version")
        self.call("drop", json.dumps({"ids": ["c1", "r1"], "titles": ["Add a"]}))
        self.assertEqual(self.load(), [])
        self.assertNotEqual(self.call("version"), before)
        # git review may hand out a dropped id again
        self.put(COMMENT | {"text": "again"})
        self.assertEqual([r["text"] for r in self.load()], ["again"])

    def test_version_moves_and_watch_names_the_stamp(self) -> None:
        first = self.call("version")
        self.put(COMMENT)
        self.assertNotEqual(self.call("version"), first)
        stamp = Path(self.call("watch").strip())
        self.assertEqual(stamp, reviews.stamp_file(self.store.path))
        self.assertTrue(stamp.exists())

    def test_other_repositories_stay_apart(self) -> None:
        self.put(COMMENT)
        other = json.dumps({"git_dir": str(self.root / "other/.git")})
        out = io.StringIO()
        with redirect_stdout(out):
            reviews.store_main(["load", other], self.store)
        self.assertEqual(out.getvalue(), "")


class InboxTests(ReviewCase):
    def test_the_inbox_carries_the_users_review(self) -> None:
        seen = self.root / "seen"
        inbox.unseen(self.store, seen)
        file_verdict = APPROVAL | {"path": "a.txt"}
        self.put(COMMENT, REPLY, file_verdict, APPROVAL)
        lines = [json.loads(x) for x in inbox.unseen(self.store, seen)]
        self.assertEqual([x["record"].get("id") for x in lines], ["c1", None])
        self.assertEqual(lines[0]["type"], "review")
        self.assertEqual((lines[0]["project"], lines[0]["ticket"]), ("demo", "a"))
        self.assertEqual(lines[1]["record"], APPROVAL)
        self.assertEqual(inbox.unseen(self.store, seen), [])


class SessionInboxTests(ReviewCase):
    def hook(self, cwd: Path, session: str = "s1") -> str:
        payload = json.dumps({"session_id": session, "cwd": str(cwd)})
        with patch.dict("os.environ", {"TRACK_HOME": str(self.root / "home")}):
            return inbox.hook(self.store, payload)

    def test_first_prompt_marks_then_news_for_the_repo_only(self) -> None:
        self.put(COMMENT)
        self.assertEqual(self.hook(self.repo), "")  # first prompt: marks seen
        self.put(COMMENT | {"id": "c2", "text": "and this?"})
        out = json.loads(self.hook(self.repo))["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "UserPromptSubmit")
        self.assertIn("and this?", out["additionalContext"])
        self.assertNotIn("why?", out["additionalContext"])
        self.assertEqual(self.hook(self.repo), "")
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        self.assertEqual(self.hook(elsewhere, "s2"), "")
        self.put(COMMENT | {"id": "c3"})
        self.assertEqual(self.hook(elsewhere, "s2"), "")

    def test_the_context_stays_under_the_cap(self) -> None:
        lines = [json.dumps({"text": "x" * 600})] * 40
        text = inbox.context(lines)
        self.assertLess(len(text), inbox.CONTEXT_LIMIT + 100)
        self.assertIn("more, still unread", text)


class ReplyTests(ReviewCase):
    def test_an_agent_replies_without_resolving(self) -> None:
        self.put(COMMENT)
        done = reviews.reply(self.store, "c1", "fixed in abc123")
        self.assertEqual((done["reply_to"], done["author"]), ("c1", "claude"))
        loaded = self.load()
        self.assertEqual(loaded[0]["status"], "open")
        self.assertEqual(loaded[1]["text"], "fixed in abc123")
        threads = reviews.code_threads(self.store)
        self.assertEqual(threads[0]["replies"][0]["author"], "claude")
        self.assertEqual(threads[0]["path"], "a.txt")
        # an agent's reply is not news for the agent inbox
        seen = self.root / "seen"
        self.assertEqual(len(inbox.unseen(self.store, seen)), 1)
        reviews.reply(self.store, done["id"], "and a follow-up", str(self.repo))
        self.assertEqual(len(self.load()), 3)
        with self.assertRaises(TrackError):
            reviews.reply(self.store, "nope", "x")


COVERED = {
    "covered": True,
    "commits": [{"sha": "1", "title": "Add a", "verdict": "approved", "open": 0}],
}
NOT_YET = {
    "covered": False,
    "commits": [{"sha": "1", "title": "Add a", "verdict": "", "open": 0}],
}


class CloseTests(ReviewCase):
    def setUp(self) -> None:
        super().setUp()
        changes.handoff(
            self.store,
            self.store.load("demo"),
            "a",
            "done",
            next="review",
            range="main..pr/a",
            branch="pr/a",
        )

    def status(self) -> tuple[str, str, str]:
        row = self.store.load("demo").row("a")
        return str(row["status"]), row.get("reason", ""), row.get("why", "")

    def open(self, pid: int = 4242) -> None:
        self.call("open", json.dumps({"pid": pid, "range": "main..pr/a"}))

    def close(self, status: dict, pid: int = 4242) -> None:
        self.call("close", json.dumps({"pid": pid, "range": "main..pr/a", **status}))

    def closed(self) -> dict:
        found = self.store.events.of(self.item("a"), ("review_closed",))
        return json.loads(found[-1]["payload"])

    def session_on(self, status: str) -> None:
        with self.store.atomic():
            self.store.db.execute(
                "INSERT INTO sessions (id, harness, agent, status, started,"
                " last_active, item) VALUES ('s1', 'claude', 'kuu', ?, 'x', 'x', ?)",
                (status, self.item("a")),
            )

    def test_comments_reach_the_agent_live_and_the_close_sums_up(self) -> None:
        # The user talks with the agent while reviewing: a comment goes out
        # and wakes the agent at once, not when git review closes.
        self.open()
        self.put(COMMENT, APPROVAL)
        seen = self.root / "seen"
        live = [json.loads(x) for x in inbox.unseen(self.store, seen)]
        self.assertEqual([x["type"] for x in live], ["review"])
        self.assertTrue(sessions.wakes(live[0]))
        said, _ = inbox.describe(live[0])
        self.assertIn("#c1 on Add a a.txt:1: why?", said)
        self.assertIn("track_review_reply", said)
        self.close(COVERED)
        self.assertEqual(self.status(), ("agent", "reply", "1 comment"))
        closed = self.closed()
        self.assertEqual(closed["outcome"], "reply")
        self.assertEqual(closed["comments"][0]["text"], "why?")
        lines = [json.loads(x) for x in inbox.unseen(self.store, seen)]
        self.assertEqual([x["type"] for x in lines], ["review_closed"])
        self.assertTrue(sessions.wakes(lines[0]))
        said, _ = inbox.describe(lines[0])
        self.assertIn("agent·reply", said)
        self.assertIn("#c1 came to you as they were left", said)
        self.assertNotIn("why?", said)  # not sent twice
        # The move is the review's, so no second line says the user moved it.
        moves = self.store.events.of(self.item("a"), ("status",))
        self.assertEqual(moves[-1]["actor"], "review")

    def test_nothing_moves_while_the_review_is_open(self) -> None:
        self.open()
        self.put(COMMENT)
        self.assertEqual(self.status()[:2], ("user", "review"))
        lines = [json.loads(x) for x in inbox.unseen(self.store, self.root / "seen")]
        self.assertEqual([x["type"] for x in lines], ["review"])  # the comment

    def test_covered_and_nobody_on_it_lands(self) -> None:
        self.open()
        self.put(APPROVAL)
        self.close(COVERED)
        self.assertEqual(self.status(), ("agent", "land", "1 commit approved"))
        self.assertEqual(
            self.closed()["verdicts"], [{"title": "Add a", "verdict": "approved"}]
        )

    def test_an_approval_under_a_working_agent_only_records(self) -> None:
        with self.store.atomic():
            changes.set_status(
                self.store, self.store.load("demo"), "a", "agent", "work"
            )
        self.session_on("idle")
        self.open()
        self.close(COVERED)
        self.assertEqual(self.status()[:2], ("agent", "work"))
        closed = self.closed()
        self.assertEqual(closed["outcome"], "approved")
        self.assertEqual(
            closed["said"], "1 commit approved; not landing while you work"
        )

    def test_a_busy_session_in_the_worktree_does_not_hold_a_review(self) -> None:
        # corpus-divergences-5: the session that handed the ticket to review
        # still sat in its worktree, mid-turn, so the approval only recorded.
        self.session_on("working")
        self.open()
        self.close(COVERED)
        self.assertEqual(self.status(), ("agent", "land", "1 commit approved"))

    def test_a_stale_agent_work_with_no_session_lands(self) -> None:
        with self.store.atomic():
            changes.set_status(
                self.store, self.store.load("demo"), "a", "agent", "work"
            )
        self.session_on("ended")
        self.open()
        self.close(COVERED)
        self.assertEqual(self.status()[:2], ("agent", "land"))

    def test_not_covered_moves_nothing_and_says_what_is_left(self) -> None:
        self.open()
        self.close(NOT_YET)
        self.assertEqual(self.status()[:2], ("user", "review"))
        self.assertEqual(
            self.closed()["said"], "0 of 1 commits approved; not yet: Add a"
        )

    def test_a_dead_review_is_closed_from_git_review_list(self) -> None:
        dead = subprocess.Popen(["true"])
        dead.wait()
        self.open(dead.pid)
        self.open(os.getpid())  # alive: left open
        asked = []

        def lister(store, worktree, rng):
            asked.append((Path(worktree), rng))
            return COVERED

        said = reviews.reap(self.store, lister)
        self.assertEqual(said, ["a: 1 commit approved"])
        self.assertEqual(asked, [(self.repo, "main..pr/a")])
        self.assertEqual(len(reviews.still_open(self.store)), 1)
        self.assertEqual(self.status()[:2], ("agent", "land"))

    def test_launch_says_what_the_close_said(self) -> None:
        def run(args: list[str], cwd: str, env: dict, check: bool) -> None:
            self.assertEqual(args[-1], "main..pr/a")
            self.assertIn("review-store", args[2])
            self.assertEqual(Path(cwd), self.repo)
            self.open()
            self.put(COMMENT)
            self.close(NOT_YET)

        target = reviews.target_for(self.store, "demo", "a")
        said = reviews.launch(self.store, target, run)
        self.assertEqual(said, "a: 1 comment")
        self.assertEqual(self.status()[:2], ("agent", "reply"))

    def test_target_comes_from_the_review_handoff(self) -> None:
        target = reviews.target_for(self.store, "demo", "a")
        self.assertEqual(target.range, "main..pr/a")
        self.assertEqual(Path(target.worktree), self.repo)


class HandoffTests(ReviewCase):
    def handoff(self, review: dict | None) -> str:
        changes.handoff(
            self.store,
            self.store.load("demo"),
            "a",
            "done",
            next="review",
            range="main..pr/a",
            branch="pr/a",
            review=review,
        )
        row = self.store.load("demo").row("a")
        return f"{row['status']}·{row.get('reason', '')} {row.get('why', '')}".strip()

    def test_all_approved_earlier_lands_at_once(self) -> None:
        said = self.handoff(COVERED)
        self.assertEqual(said, "agent·land approved earlier, nothing new")

    def test_partly_approved_says_what_is_new(self) -> None:
        two = {
            "covered": False,
            "commits": [
                {"title": "Add a", "verdict": "approved"},
                {"title": "Add b", "verdict": ""},
            ],
        }
        said = self.handoff(two)
        self.assertEqual(said, "user·review 1 of 2 commits approved; 1 new or changed")
        self.assertEqual(self.handoff(None), "user·review")

    def test_the_status_comes_from_the_items_repo(self) -> None:
        asked = []

        def lister(store, worktree, rng):
            asked.append((Path(worktree), rng))
            return COVERED

        got = reviews.review_status(
            self.store, "demo", "a", "main..pr/a", "pr/a", lister
        )
        self.assertEqual(got, COVERED)
        self.assertEqual(asked, [(self.repo, "main..pr/a")])
        got = reviews.review_status(self.store, "demo", "a", "", "nope", lister)
        self.assertIsNone(got)


class EnlistTests(ReviewCase):
    def test_adoption_is_off_unless_configured(self) -> None:
        self.assertFalse(parse({}).adopts(str(self.repo)))
        self.assertTrue(parse({"reviews": {"adopt": True}}).adopts("/x"))
        cfg = parse({"reviews": {"adopt": [str(self.repo)]}})
        self.assertTrue(cfg.adopts(str(self.repo)))
        self.assertFalse(cfg.adopts("/elsewhere"))

    def test_a_reused_pid_is_not_the_review(self) -> None:
        me = os.getpid()
        self.assertTrue(reviews.alive(me, reviews.started_at(me)))
        self.assertTrue(reviews.alive(me))
        self.assertFalse(reviews.alive(me, "1"))

    def test_imports_once_then_sets_the_store(self) -> None:
        (self.repo / ".git" / "review.jsonl").write_text(json.dumps(COMMENT) + "\n")
        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": "/dev/null"}):
            self.assertEqual(reviews.enlist(self.store, Config({})), [])
            cfg = Config({}, adopt=(str(self.repo),))
            said = reviews.enlist(self.store, cfg)
            again = reviews.enlist(self.store, cfg)
        self.assertEqual(len(said), 1)
        self.assertIn("1 imported", said[0])
        self.assertEqual(again, [])
        command = git(self.repo, "config", "--get", "review.store").strip()
        self.assertTrue(command.endswith("bin/track review-store"))
        self.assertEqual(self.load()[0]["id"], "c1")


class ImportTests(ReviewCase):
    def test_import_is_idempotent_and_dry_run_writes_nothing(self) -> None:
        lines = [COMMENT, REPLY, APPROVAL, {"id": "c1", "status": "resolved"}]
        text = "".join(json.dumps(r) + "\n" for r in lines) + "not json\n"
        (self.repo / ".git/review.jsonl").write_text(text)
        self.assertEqual(reviews.import_repo(self.store, str(self.repo)), (4, 0, 1))
        self.assertEqual(reviews.import_repo(self.store, str(self.repo)), (0, 4, 1))
        self.assertEqual(self.load()[0]["status"], "resolved")
        # imported history is not news for the inbox
        self.assertEqual(inbox.unseen(self.store, self.root / "seen"), [])

    def test_dry_run_leaves_the_database(self) -> None:
        (self.repo / ".git/review.jsonl").write_text(json.dumps(COMMENT) + "\n")
        self.store.close()
        with (
            patch.dict("os.environ", {"TRACK_DB": str(self.store.path)}),
            redirect_stdout(io.StringIO()) as out,
        ):
            reviews.import_main([str(self.repo), "--dry-run"])
        self.assertIn("1 records imported", out.getvalue())
        self.store = SqliteStore(self.store.path)
        self.addCleanup(self.store.close)
        self.assertEqual(self.load(), [])


class MigrationTests(unittest.TestCase):
    def test_a_version_1_database_keeps_its_decisions(self) -> None:
        import tempfile

        from track.store import SCHEMA

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.sqlite"
            db = sqlite3.connect(path)
            db.executescript(SCHEMA)
            db.execute(
                "INSERT INTO items (kind, project, slug, created, updated)"
                " VALUES ('project', 'p', 'p', 'x', 'x')"
            )
            db.execute(
                "INSERT INTO threads (num, item, question, created) VALUES"
                " (7, 1, 'keep?', 'x')"
            )
            db.execute(
                "INSERT INTO messages (thread, author, text, at) VALUES (1, 'user', 'hi', 'x')"
            )
            db.execute("PRAGMA user_version=1")
            db.commit()
            db.close()
            store = SqliteStore(path)
            try:
                (d,) = store.decisions("p")
                self.assertEqual((d.id, d.question), ("q7", "keep?"))
                self.assertEqual(d.thread[0].text, "hi")
                self.assertEqual(
                    store.db.execute("PRAGMA user_version").fetchone()[0],
                    SCHEMA_VERSION,
                )
                self.assertEqual(
                    store.db.execute("PRAGMA foreign_key_check").fetchall(), []
                )
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()


def ticket_state(store, ticket: str):  # type: ignore[no-untyped-def]
    from track import state

    leaves = state.project_states(store, "demo")[1]
    return next(leaf.state for leaf in leaves if leaf.slug == ticket)


def test_an_agents_review_reply_is_the_users_to_read(store, tmp_path) -> None:
    # The ticket stayed blue while the agent worked, with nothing to say
    # a reply to the user's review comment waited for them.
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("base\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Base")
    git(repo, "switch", "-qc", "pr/a")
    seed(store, "demo", PLAN, repos=[str(repo)])
    changes.handoff(
        store,
        store.load("demo"),
        "a",
        "done",
        next="review",
        branch="pr/a",
        range="main..pr/a",
    )
    ctx = reviews.Context(str(repo), str(repo), "pr/a")
    reviews.append(store, ctx, COMMENT)
    changes.set_status(store, store.load("demo"), "a", "agent", "work")
    assert ticket_state(store, "a").word == "agent"

    done = reviews.reply(store, "c1", "because")
    found = ticket_state(store, "a")
    assert (found.word, found.reason) == ("user", "read")
    assert found.glyph() == "🔴↩"
    assert found.why == "a review reply to read in git review"
    # Local and naive like every since: a UTC one crashed the live view's age.
    assert datetime.datetime.fromisoformat(found.since).tzinfo is None

    # Opening and closing the review is not reading the reply.
    item = store.item_id("demo", "a")
    store.event(item, "review_opened", {"repo": str(repo)})
    store.event(item, "review_closed", {"repo": str(repo)})
    assert ticket_state(store, "a").reason == "read"
    # git review marks it seen once it drew it on screen.
    reviews.append(store, ctx, {"id": done["id"], "seen": "2026-12-06T14:00:00Z"})
    assert ticket_state(store, "a").word == "agent"

    reviews.reply(store, done["id"], "and more")
    assert ticket_state(store, "a").reason == "read"
    # Resolving the thread deals with it, as answering does.
    reviews.append(store, ctx, {"id": "c1", "status": "resolved"})
    assert ticket_state(store, "a").word == "agent"
    reviews.append(store, ctx, {"id": "c1", "status": "open"})
    assert ticket_state(store, "a").reason == "read"
    reviews.append(
        store,
        ctx,
        {**REPLY, "id": "u2", "author": "me", "created": "2999-01-01T00:00:00Z"},
    )
    assert ticket_state(store, "a").word == "agent"


def test_a_review_handoff_outranks_unread_replies(store, tmp_path) -> None:
    # Replies on older threads showed the ticket as only "read", and the
    # user waited an hour without knowing the review was ready.
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("base\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Base")
    git(repo, "switch", "-qc", "pr/a")
    seed(store, "demo", PLAN, repos=[str(repo)])
    ctx = reviews.Context(str(repo), str(repo), "pr/a")
    reviews.append(store, ctx, COMMENT)
    reviews.reply(store, "c1", "because")
    reviews.reply(store, "c1", "and more")
    changes.handoff(
        store,
        store.load("demo"),
        "a",
        "done",
        next="review",
        branch="pr/a",
        range="main..pr/a",
    )
    found = ticket_state(store, "a")
    assert (found.word, found.reason) == ("user", "review")
    assert found.glyph() == "👁"
    assert found.why == "ready for your review, and a review reply to read"


def test_approving_every_commit_settles_replies_before_it(store, tmp_path) -> None:
    # A thread on a commit dropped from the branch has no page in git
    # review: its reply could never be seen, and stayed unread after the
    # user approved everything.
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    seed(store, "demo", PLAN, repos=[str(repo)])
    changes.handoff(
        store,
        store.load("demo"),
        "a",
        "done",
        next="review",
        branch="pr/a",
        range="main..pr/a",
    )
    ctx = reviews.Context(str(repo), str(repo), "pr/a")
    reviews.append(store, ctx, {**COMMENT, "created": "2026-12-05T10:00:00Z"})
    reviews.append(store, ctx, {**REPLY, "created": "2026-12-05T10:01:00Z"})
    changes.set_status(store, store.load("demo"), "a", "agent", "work")
    assert ticket_state(store, "a").reason == "read"
    item = store.item_id("demo", "a")
    store.event(item, "review_closed", {"repo": str(repo), "outcome": "reply"})
    assert ticket_state(store, "a").reason == "read"  # not every commit
    store.event(item, "review_closed", {"repo": str(repo), "outcome": "land"})
    assert ticket_state(store, "a").reason != "read"
    reviews.append(store, ctx, {**REPLY, "id": "r2", "created": "2999-01-01T00:00:00Z"})
    assert ticket_state(store, "a").reason == "read"  # a reply after it counts


def test_a_thread_whose_commit_left_the_page_is_not_unread(store, tmp_path) -> None:
    # The branch was rewritten and the thread's commit renamed: git review
    # cannot show the thread, so its reply stayed unread for good.
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    seed(store, "demo", PLAN, repos=[str(repo)])
    changes.handoff(
        store,
        store.load("demo"),
        "a",
        "done",
        next="review",
        branch="pr/a",
        range="main..pr/a",
    )
    ctx = reviews.Context(str(repo), str(repo), "pr/a")
    reviews.append(store, ctx, {**COMMENT, "created": "2026-12-05T10:00:00Z"})
    reviews.append(store, ctx, {**REPLY, "created": "2026-12-05T10:01:00Z"})
    changes.set_status(store, store.load("demo"), "a", "agent", "work")
    item = store.item_id("demo", "a")
    page = [{"title": "Add a", "verdict": ""}]
    store.event(item, "review_closed", {"repo": str(repo), "verdicts": page})
    assert ticket_state(store, "a").reason == "read"  # on the page, unseen
    renamed = [{"title": "Add a, renamed", "verdict": ""}]
    store.event(item, "review_closed", {"repo": str(repo), "verdicts": renamed})
    assert ticket_state(store, "a").reason != "read"
    reviews.append(store, ctx, {**REPLY, "id": "r2", "created": "2999-01-01T00:00:00Z"})
    assert ticket_state(store, "a").reason == "read"  # a reply after it counts


GROUPED = """# demo

| id | parent | item | size | status |
|----|--------|------|------|--------|
| g  |        | G    | L    | wip    |
| c  | g      | C    | M    | wip    |
"""


def test_a_review_of_a_leaf_on_its_groups_branch_closes(store, tmp_path) -> None:
    # pr/g names the group g, but the leaf c was handed off with the
    # range: the review went to the group, whose state cannot move, and
    # the whole close failed; nothing landed and nobody heard of it.
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    seed(store, "demo", GROUPED, repos=[str(repo)])
    changes.handoff(
        store, store.load("demo"), "c", "done", next="review", range="pr/base..pr/g"
    )
    ctx = json.dumps(
        {"git_dir": str(repo / ".git"), "worktree": str(repo), "branch": "pr/g"}
    )

    def call(op: str, body: dict) -> None:
        with (
            patch("sys.stdin", io.StringIO(json.dumps(body))),
            redirect_stdout(io.StringIO()),
        ):
            reviews.store_main([op, ctx], store)

    call("open", {"pid": 4242, "range": "pr/base..pr/g"})
    (opened,) = store.events.of(store.item_id("demo", "c"), ("review_opened",))
    call("close", {"pid": 4242, "range": "pr/base..pr/g", **COVERED})
    row = store.load("demo").row("c")
    assert (row["status"], row.get("reason")) == ("agent", "land")
    assert store.events.of(store.item_id("demo", "c"), ("review_closed",))


def test_a_dead_review_on_a_group_closes_on_its_ranged_leaf(store, tmp_path) -> None:
    # The reviews already opened on the group close at the next sync.
    repo = tmp_path / "repo"
    repo.mkdir()
    seed(store, "demo", GROUPED, repos=[str(repo)])
    changes.handoff(
        store, store.load("demo"), "c", "done", next="review", range="pr/base..pr/g"
    )
    group = store.item_id("demo", "g")
    store.event(
        group,
        "review_opened",
        {
            "repo": str(repo),
            "worktree": str(repo),
            "branch": "pr/g",
            "pid": 1,
            "started": "x",
            "range": "pr/base..pr/g",
        },
    )
    said = reviews.reap(store, lister=lambda store, where, rng: COVERED)
    assert said and "error" not in said[0]
    row = store.load("demo").row("c")
    assert (row["status"], row.get("reason")) == ("agent", "land")


SHARED = """# two

| id | parent | item | size | status |
|----|--------|------|------|--------|
| t  |        | T    | M    | wip    |
"""


def shared_repo(store, tmp_path):  # type: ignore[no-untyped-def]
    """Projects one and two list one repository; the review is of two's."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    seed(store, "one", PLAN.replace("# demo", "# one"), repos=[str(repo)])
    seed(store, "two", SHARED, repos=[str(repo)])
    assert store.project_here(str(repo)) == "one"
    ctx = json.dumps(
        {"git_dir": str(repo / ".git"), "worktree": str(repo), "branch": "pr/t"}
    )

    def call(op: str, body: dict) -> None:
        with (
            patch("sys.stdin", io.StringIO(json.dumps(body))),
            redirect_stdout(io.StringIO()),
        ):
            reviews.store_main([op, ctx], store)

    return call


def test_a_review_reaches_a_ticket_of_another_project_on_the_repo(
    store, tmp_path
) -> None:
    # th04-text-weight: opentouhou resolves to oth-refactors, so the
    # review of th04's range found no ticket and the approval went nowhere.
    call = shared_repo(store, tmp_path)
    changes.handoff(
        store, store.load("two"), "t", "done", next="review", range="main..pr/t"
    )
    call("open", {"pid": 4242, "range": "main..pr/t"})
    call("close", {"pid": 4242, "range": "main..pr/t", **COVERED})
    row = store.load("two").row("t")
    assert (row["status"], row.get("reason")) == ("agent", "land")


def test_a_branch_names_a_ticket_of_another_project_on_the_repo(
    store, tmp_path
) -> None:
    call = shared_repo(store, tmp_path)
    call("open", {"pid": 4242, "range": "main..pr/t"})
    assert store.events.of(store.item_id("two", "t"), ("review_opened",))


def test_a_review_from_a_worktree_outside_the_repo_finds_its_ticket(
    store, tmp_path
) -> None:
    # stg-changelog-audio: git review ran in drip-chain's worktree under
    # ~/.cache, which no project lists, so the approval reached no ticket.
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    seed(store, "two", SHARED, repos=[str(repo)])
    elsewhere = tmp_path / "cache" / "drip"
    elsewhere.mkdir(parents=True)
    ctx = json.dumps(
        {"git_dir": str(repo / ".git"), "worktree": str(elsewhere), "branch": "pr/t"}
    )
    changes.handoff(
        store, store.load("two"), "t", "done", next="review", range="main..pr/t"
    )
    for op, body in (
        ("open", {"pid": 4242, "range": "main..pr/t"}),
        ("close", {"pid": 4242, "range": "main..pr/t", **COVERED}),
    ):
        with (
            patch("sys.stdin", io.StringIO(json.dumps(body))),
            redirect_stdout(io.StringIO()),
        ):
            reviews.store_main([op, ctx], store)
    row = store.load("two").row("t")
    assert (row["status"], row.get("reason")) == ("agent", "land")


def test_a_review_closes_once(store, tmp_path) -> None:
    # The quit and a reap closed one review twice, 0.1 s apart.
    call = shared_repo(store, tmp_path)
    call("open", {"pid": 4242, "range": "main..pr/t"})
    (opened,) = reviews.still_open(store)
    reviews.close(store, opened, COVERED)
    assert reviews.close(store, opened, COVERED) == ""
    closes = store.db.execute(
        "SELECT count(*) FROM events WHERE kind = 'review_closed'"
    ).fetchone()[0]
    assert closes == 1
