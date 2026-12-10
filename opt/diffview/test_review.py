"""Tests for review mode. Run from the repository root with

    uv run --no-project --with pygments==2.21.0 \
        --with-editable opt/diffview python -m unittest opt/diffview/test_review.py
"""

import json
import os
import subprocess
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path

from pygments.token import Generic, Keyword, String, Token

from diffview.app import App
from diffview.cli import (
    branch_list,
    branch_review,
    open_review,
    review_list,
    review_main,
    review_status,
)
from diffview.finder import rank
from diffview.gitio import branch_diff_args, log_args, run_git
from diffview.highlight import Highlighter, markdown_lines, wrap_tokens
from diffview.model import ANSI_RE, parse_diff
from diffview.prompt import edit_line
from diffview.review import Review, make_anchor, place
from diffview.session import Session
from diffview.sources import TreeSource
from diffview.stores import STORE_ENV, CommandBackend, StoreError
from diffview.term import Mouse
from diffview.theme import Style, sgr, token_style
from diffview.tree import walk_tree
from diffview.watch import Watcher

BODY = [f"line {i}" for i in range(1, 21)]


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        },
    ).stdout


class FakeTerm:
    fd = -1

    def size(self) -> tuple[int, int]:
        return 120, 40

    def write(self, text: str) -> None:
        pass


class RepoTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "commit.gpgsign", "false")
        self.write("a.txt", BODY)
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "Base")
        git(self.repo, "switch", "-qc", "topic")
        self.write("a.txt", BODY[:10] + ["new one", "new two"] + BODY[10:])
        git(self.repo, "commit", "-qam", "Add two lines")
        self.old_cwd = os.getcwd()
        os.chdir(self.repo)
        self.store = Review(self.repo / ".git/review.jsonl")

    def tearDown(self) -> None:
        os.chdir(self.old_cwd)
        self.tmp.cleanup()

    def write(self, name: str, lines: list[str]) -> None:
        (self.repo / name).write_text("\n".join(lines) + "\n")

    def diff(self):
        return parse_diff(run_git("log", log_args("main..topic")))

    def comment_on(self, text: str) -> str:
        files, commits = self.diff()
        hunk = files[0].hunks[0]
        li = next(i for i, ln in enumerate(hunk.lines) if ln.text == text)
        return self.store.add(
            "me",
            "why?",
            commit_title=commits[0].subject,
            **make_anchor(files[0], 0, li),
        )

    def where(self, cid: str) -> tuple:
        files, commits = self.diff()
        at = place(self.store.comments[cid], files, commits)
        if at[0] != "line":
            return at
        line = files[at[1]].hunks[at[2]].lines[at[3]]
        return ("line", line.text, line.new)


class WatcherTests(RepoTest):
    def watcher(self, **kw) -> tuple[Watcher, threading.Event]:
        woke = threading.Event()
        w = Watcher(
            self.repo / ".git",
            self.repo / ".git",
            self.repo / ".git/review.jsonl",
            self.repo,
            woke.set,
            **kw,
        )
        w.start()
        self.addCleanup(w.stop)
        return w, woke

    def wait_for(self, w: Watcher, woke: threading.Event) -> set[str]:
        self.assertTrue(woke.wait(5), "the watcher never woke")
        woke.clear()
        return w.take()

    def test_inotify_sees_the_worktree_refs_and_review(self) -> None:
        w, woke = self.watcher()
        self.assertIsNotNone(w.inotify)
        self.write("a.txt", ["changed"])
        self.assertEqual(self.wait_for(w, woke), {"git"})
        git(self.repo, "commit", "-qam", "Change")
        self.assertIn("git", self.wait_for(w, woke))
        self.comment_on("new one")
        self.assertEqual(self.wait_for(w, woke), {"review"})

    def test_a_new_directory_is_watched(self) -> None:
        w, woke = self.watcher()
        (self.repo / "sub").mkdir()
        self.wait_for(w, woke)
        (self.repo / "sub/b.txt").write_text("b\n")
        self.assertEqual(self.wait_for(w, woke), {"git"})

    def test_a_swap_file_is_no_change(self) -> None:
        w, woke = self.watcher()
        (self.repo / ".a.txt.swp").write_text("x")
        self.assertFalse(woke.wait(0.6))

    def test_polling_sees_a_file_renamed_over(self) -> None:
        w, woke = self.watcher(use_inotify=False, poll_every=0.1)
        self.assertIsNone(w.inotify)
        new = self.repo / "a.new"
        new.write_text("\n".join(BODY) + "\n")  # same size and content
        os.replace(new, self.repo / "a.txt")  # a new inode
        self.assertEqual(self.wait_for(w, woke), {"git"})
        self.comment_on("new one")
        self.assertEqual(self.wait_for(w, woke), {"review"})


class AnchorTests(RepoTest):
    def test_survives_a_rebase_that_moves_the_line(self) -> None:
        cid = self.comment_on("new two")
        self.assertEqual(self.where(cid), ("line", "new two", 12))
        git(self.repo, "switch", "-q", "main")
        self.write("a.txt", ["top"] * 5 + BODY)
        git(self.repo, "commit", "-qam", "Grow the top")
        git(self.repo, "switch", "-q", "topic")
        git(self.repo, "rebase", "-q", "main")
        self.assertEqual(self.where(cid), ("line", "new two", 17))

    def test_a_changed_line_is_outdated(self) -> None:
        cid = self.comment_on("new one")
        self.write("a.txt", BODY[:10] + ["changed", "new two"] + BODY[10:])
        git(self.repo, "commit", "-q", "--amend", "-a", "--no-edit")
        self.assertEqual(self.where(cid), ("outdated", 0))

    def test_a_reworded_commit_is_elsewhere(self) -> None:
        cid = self.comment_on("new one")
        git(self.repo, "commit", "-q", "--amend", "-m", "Other title")
        self.assertEqual(self.where(cid), ("elsewhere",))

    def test_equal_lines_are_told_apart_by_context(self) -> None:
        lines = ["x"] * 3 + ["dup", "a"] + ["x"] * 6 + ["dup", "b"]
        self.write("a.txt", lines)
        git(self.repo, "commit", "-qam", "Dups")
        files, commits = parse_diff(run_git("log", log_args("HEAD~1..HEAD")))
        hunk = files[0].hunks[0]
        second = [
            i
            for i, ln in enumerate(hunk.lines)
            if ln.text == "dup" and ln.kind == "+"
        ][1]
        c = {"commit_title": "Dups", **make_anchor(files[0], 0, second)}
        self.assertEqual(place(c, files, commits), ("line", 0, 0, second))

    def test_a_thread_stays_on_its_branch(self) -> None:
        git(self.repo, "branch", "other")
        self.store.branch = "topic"
        cid = self.comment_on("new one")
        self.assertEqual(self.store.comments[cid]["branch"], "topic")
        reply = self.store.add("claude", "ok", reply_to=cid)
        self.assertNotIn("branch", self.store.comments[reply])
        files, commits = parse_diff(run_git("log", log_args("main..other")))
        c = self.store.comments[cid]
        self.assertEqual(place(c, files, commits, "other"), ("elsewhere",))
        self.assertEqual(place(c, files, commits, "topic")[0], "line")
        old = {k: v for k, v in c.items() if k != "branch"}
        self.assertEqual(place(old, files, commits, "other")[0], "line")

    def test_commit_comment(self) -> None:
        cid = self.store.add("me", "split", commit_title="Add two lines")
        self.assertEqual(self.where(cid), ("commit", 0))


class PromptTests(unittest.TestCase):
    def run_keys(self, text: str, pos: int, *keys: str) -> tuple[str, int]:
        for key in keys:
            text, pos = edit_line(text, pos, key) or (text, pos)
        return text, pos

    def test_words(self) -> None:
        self.assertEqual(
            self.run_keys("foo bar.baz", 11, "M-b"), ("foo bar.baz", 8)
        )
        self.assertEqual(
            self.run_keys("foo bar", 7, "M-b", "M-b"), ("foo bar", 0)
        )
        self.assertEqual(self.run_keys("foo bar", 0, "M-f"), ("foo bar", 3))
        self.assertEqual(
            self.run_keys("foo bar", 7, "M-backspace"), ("foo ", 4)
        )
        self.assertEqual(self.run_keys("foo bar", 0, "M-d"), (" bar", 0))
        self.assertEqual(self.run_keys("a b.c", 5, "C-w"), ("a ", 2))

    def test_insert_and_kill(self) -> None:
        self.assertEqual(self.run_keys("ac", 1, "b"), ("abc", 2))
        self.assertEqual(self.run_keys("abc", 1, "C-k"), ("a", 1))
        self.assertEqual(self.run_keys("abc", 1, "C-u"), ("bc", 0))
        self.assertEqual(self.run_keys("abc", 1, "backspace"), ("bc", 0))
        self.assertEqual(self.run_keys("abc", 1, "delete"), ("ac", 1))
        self.assertIsNone(edit_line("abc", 1, "enter"))


class FinderTests(unittest.TestCase):
    def test_rank(self) -> None:
        paths = ["src/app.py", "lib/apply.py", "docs/a/p/p.md", "readme"]
        self.assertEqual(rank("app", paths), [0, 1, 2])
        self.assertEqual(rank("APP", paths), [0, 1, 2])
        self.assertEqual(rank("lib ap", paths), [1])
        self.assertEqual(rank("zz", paths), [])
        self.assertEqual(rank("", paths), [3, 0, 1, 2])


class KeyTests(unittest.TestCase):
    def test_alt_keys_are_not_esc(self) -> None:
        import pty
        import tty

        from diffview.term import Terminal

        master, slave = pty.openpty()
        tty.setraw(slave)
        term = Terminal.__new__(Terminal)
        term.fd, term.buf = slave, b""
        term.wake_r, term.wake_w = os.pipe()
        os.write(master, b"\x1bb\x1b\x7f\x1b[1;5D\x1b")
        keys = [term.read_key() for _ in range(4)]
        self.assertEqual(keys, ["M-b", "M-backspace", "C-left", "esc"])
        for fd in (master, slave, term.wake_r, term.wake_w):
            os.close(fd)


class RangeTests(RepoTest):
    def test_a_commit_that_landed_as_a_copy_is_left_out(self) -> None:
        self.write("b.txt", ["more"])
        git(self.repo, "add", "b.txt")
        git(self.repo, "commit", "-qm", "Add b")
        git(self.repo, "switch", "-q", "main")
        git(self.repo, "cherry-pick", "topic~1")
        git(self.repo, "switch", "-q", "topic")
        _, commits = self.diff()
        self.assertEqual([c.subject for c in commits], ["Add b"])

    def test_a_pure_rename_does_not_swallow_the_next_commit(self) -> None:
        git(self.repo, "mv", "a.txt", "renamed.txt")
        git(self.repo, "commit", "-qm", "Rename a")
        self.write("c.txt", ["c"])
        git(self.repo, "add", "c.txt")
        git(self.repo, "commit", "-qm", "Add c")
        files, commits = self.diff()
        self.assertEqual(
            [c.subject for c in commits],
            ["Add two lines", "Rename a", "Add c"],
        )
        self.assertEqual(
            [(f.new_path, commits[f.commit].subject) for f in files][1:],
            [("renamed.txt", "Rename a"), ("c.txt", "Add c")],
        )


class StoreTests(RepoTest):
    def test_later_lines_update_and_bad_lines_are_skipped(self) -> None:
        cid = self.comment_on("new one")
        with self.store.path.open("a") as handle:
            handle.write("not json\n")
            reply = {"id": "r1", "author": "claude", "reply_to": cid}
            handle.write(json.dumps(reply | {"text": "done"}) + "\n")
            handle.write(json.dumps({"id": "r2", "reply_to": "r1"}) + "\n")
            handle.write(json.dumps({"id": cid, "status": "resolved"}) + "\n")
        self.store.approve("Add two lines", True)
        self.store.approve("Add two lines", False)
        self.store.load()
        self.assertEqual(self.store.bad, 1)
        self.assertFalse(self.store.is_open(cid))
        self.assertEqual(self.store.comments[cid]["text"], "why?")
        self.assertEqual(
            [c["id"] for c in self.store.replies(cid)], ["r1", "r2"]
        )
        self.assertEqual([c["id"] for c in self.store.threads()], [cid])
        self.assertFalse(self.store.approvals["Add two lines"])

    def test_empty_commits_stay_apart(self) -> None:
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "Empty")
        self.write("a.txt", BODY)
        git(self.repo, "commit", "-qam", "Undo")
        _, commits = self.diff()
        self.assertEqual(
            [c.subject for c in commits], ["Add two lines", "Empty", "Undo"]
        )


class SessionTests(RepoTest):
    def session(self) -> Session:
        files, commits = self.diff()
        return Session(self.store, files, commits)

    def line_target(self, s: Session, text: str) -> tuple:
        hunk = s.files[0].hunks[0]
        li = next(i for i, ln in enumerate(hunk.lines) if ln.text == text)
        return ("line", 0, 0, li)

    def test_comments_on_each_target(self) -> None:
        s = self.session()
        line = s.comment(self.line_target(s, "new one"), "a")
        whole_file = s.comment(("file", 0), "b")
        whole = s.comment(("commit", 0), "c")
        rec = self.store.comments
        self.assertEqual(rec[line]["line_text"], "new one")
        self.assertEqual(
            (rec[whole_file]["path"], rec[whole_file]["line_text"]),
            ("a.txt", None),
        )
        self.assertIsNone(rec[whole]["path"])
        for cid in (line, whole_file, whole):
            self.assertEqual(rec[cid]["commit_title"], "Add two lines")
        self.assertEqual(s.placed[line][0], "line")
        self.assertEqual(s.placed[whole_file], ("file", 0))
        self.assertEqual(s.placed[whole], ("commit", 0))
        self.assertEqual(s.open_threads, {0: 3})
        self.assertEqual(s.file_threads, {0: (2, 2)})
        self.assertEqual(
            [c["id"] for c in s.threads_of(0)], [line, whole_file, whole]
        )

    def test_resolve_and_reply(self) -> None:
        s = self.session()
        cid = s.comment(("commit", 0), "split")
        self.assertTrue(s.toggle_resolve(cid))
        self.assertEqual(s.open_threads, {})
        self.assertTrue(s.reply(cid, "no", author="me"))
        self.assertTrue(self.store.is_open(cid))
        self.assertFalse(s.reply(cid, "still no"))
        self.assertEqual(s.open_threads, {0: 1})

    def test_verdicts(self) -> None:
        s = self.session()
        self.assertEqual(s.summary(), (0, 0, 1))
        self.assertEqual(s.toggle_verdict(0, "approved"), "approved")
        self.assertEqual(s.summary(), (0, 1, 1))
        self.assertEqual(
            s.toggle_verdict(0, "changes requested"), "changes requested"
        )
        self.assertEqual(s.verdict(0), "changes requested")
        self.assertEqual(s.toggle_verdict(0, "changes requested"), "")
        self.assertEqual(s.verdict(0), "")

    def test_verdicts_follow_records_written_elsewhere(self) -> None:
        s = self.session()
        self.assertEqual((s.verdict(0), s.file_verdict(0)), ("", ""))
        other = Review(self.repo / ".git/review.jsonl")
        other.approve("Add two lines", True, digests=s.digests(0))
        self.store.load()
        self.assertEqual((s.verdict(0), s.file_verdict(0)), ("approved",) * 2)

    def test_threads_of_other_branches_are_elsewhere(self) -> None:
        self.store.branch = "other"
        s = self.session()
        s.comment(("commit", 0), "x")
        self.store.branch = "topic"
        s = self.session()
        self.assertEqual(s.open_threads, {})
        self.assertEqual(s.elsewhere(), 1)


class TreeTests(RepoTest):
    def setUp(self) -> None:
        super().setUp()
        (self.repo / "src").mkdir()
        self.write("src/one.py", ["def one():", "    return 1"])
        self.write("src/two.py", ["two = 2"])
        (self.repo / "src/blob.bin").write_bytes(b"\0\1\2")
        (self.repo / "src/empty").write_text("")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "Add src")

    def loaded(self, rev: str = "HEAD", *paths: str):
        source = TreeSource(rev, list(paths))
        files, units = source.listing()
        source.load_all(files)
        return files, units

    def test_lists_and_reads_whole_files(self) -> None:
        files, units = self.loaded("HEAD", "src")
        self.assertEqual(
            sorted(f.path for f in files),
            ["src/blob.bin", "src/empty", "src/one.py", "src/two.py"],
        )
        self.assertEqual((units[0].unit, units[0].key), ("tree", "unit:tree"))
        by_path = {f.path: f for f in files}
        one = by_path["src/one.py"]
        self.assertTrue(one.whole)
        self.assertEqual(
            [(ln.kind, ln.text, ln.new) for ln in one.hunks[0].lines],
            [(" ", "def one():", 1), (" ", "    return 1", 2)],
        )
        self.assertTrue(by_path["src/blob.bin"].binary)
        self.assertEqual(by_path["src/empty"].meta, ["empty file"])

    def test_paths_limit_the_tree(self) -> None:
        files, _ = self.loaded("HEAD", "src/two.py")
        self.assertEqual([f.path for f in files], ["src/two.py"])

    def test_comments_belong_to_paths_not_revisions(self) -> None:
        files, units = self.loaded("HEAD", "src")
        s = Session(self.store, files, units)
        fi = next(i for i, f in enumerate(files) if f.path == "src/one.py")
        cid = s.comment(("line", fi, 0, 1), "why 1")
        self.assertEqual(self.store.comments[cid]["unit"], "tree")
        self.assertNotIn("commit_title", self.store.comments[cid])
        self.assertNotIn("branch", self.store.comments[cid])
        s.toggle_file_verdict(fi, "approved")
        self.write("src/one.py", ["# head", "def one():", "    return 1"])
        git(self.repo, "commit", "-qam", "Grow one")
        files, units = self.loaded("HEAD", "src")
        s = Session(self.store, files, units)
        where = s.placed[cid]
        line = files[where[1]].hunks[where[2]].lines[where[3]]
        self.assertEqual(
            (where[0], line.text, line.new), ("line", "    return 1", 3)
        )
        fi = next(i for i, f in enumerate(files) if f.path == "src/one.py")
        self.assertEqual(s.file_verdict(fi), "")  # it changed since
        self.assertEqual(s.lapsed(), [fi])
        diff_files, commits = self.diff()
        self.assertEqual(
            place(self.store.comments[cid], diff_files, commits)[0],
            "elsewhere",
        )

    def test_the_wanted_file_is_read_next(self) -> None:
        source = TreeSource("HEAD", ["src"])
        files, _ = source.listing()
        source.order(files)
        source.want(len(files) - 1)
        self.assertEqual(source.next_file(), len(files) - 1)
        self.assertEqual(source.next_file(), 0)

    def test_the_viewer_fills_in_as_files_arrive(self) -> None:
        source = TreeSource("HEAD", ["src"])
        app = App(None, "", self.store, source=source)
        app.term = FakeTerm()
        self.assertTrue(all(f.meta == ["loading…"] for f in app.files))
        woken = []
        source.start(app.files, lambda: woken.append(1))
        source.thread.join(5)
        app.poll_source(force=True)
        app.draw()
        self.assertFalse(source.loading)
        self.assertEqual(len(woken), 4)
        lines = [r for r in app.rows if r.kind == "line"]
        self.assertEqual(len(lines), 3)
        self.goto_line_text(app, "two = 2")
        self.keys(app, "c", *"rename", "enter")
        (root,) = self.store.threads()
        self.assertEqual(
            (root["unit"], root["path"], root["line_text"]),
            ("tree", "src/two.py", "two = 2"),
        )

    def keys(self, app: App, *keys: str) -> None:
        for key in keys:
            app.handle(key)
            app.draw()

    def goto_line_text(self, app: App, text: str) -> None:
        app.set_cur(
            next(
                i
                for i, r in enumerate(app.rows)
                if r.kind == "line" and app.row_text(r) == text
            )
        )

    def test_tree_list(self) -> None:
        files, units = self.loaded("HEAD", "src")
        fi = next(i for i, f in enumerate(files) if f.path == "src/two.py")
        Session(self.store, files, units).comment(("file", fi), "hm")
        from diffview.cli import tree_list

        out = tree_list("HEAD", ["src"], False)
        self.assertIn("tree HEAD src  [1 open]", out)
        self.assertIn("src/two.py, the whole file", out)


class BranchTests(RepoTest):
    def setUp(self) -> None:
        super().setUp()
        self.write("b.txt", ["bee"])
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "Add b")

    def app(self) -> App:
        store, unit = branch_review("main..topic")
        self.store = store
        args = branch_diff_args("main..topic")
        app = App(args, run_git("diff", args), store, "diff", unit=unit)
        app.term = FakeTerm()
        app.draw()
        return app

    def test_every_commit_is_one_unit(self) -> None:
        app = self.app()
        self.assertEqual(sorted(f.path for f in app.files), ["a.txt", "b.txt"])
        self.assertEqual([c.key for c in app.commits], ["unit:branch topic"])
        self.assertTrue(all(f.commit == 0 for f in app.files))

    def test_its_page_lists_the_commits_and_keeps_up(self) -> None:
        app = self.app()
        page = [app.row_text(r) for r in app.message_rows(0)]
        self.assertEqual(page[2], "2 commits, oldest first:")
        self.assertEqual(
            [line.split(" ", 1)[1] for line in page[3:5]],
            ["Add two lines", "Add b"],
        )
        self.write("b.txt", ["bee", "buzz"])
        git(self.repo, "commit", "-qam", "Grow b")
        app.reload()
        page = [app.row_text(r) for r in app.message_rows(0)]
        self.assertEqual(page[2], "3 commits, oldest first:")
        self.assertTrue(page[5].endswith(" Grow b"))

    def test_the_base_moving_on_does_not_show(self) -> None:
        git(self.repo, "switch", "-q", "main")
        self.write("c.txt", ["sea"])
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "Add c on main")
        git(self.repo, "switch", "-q", "topic")
        self.assertNotIn("c.txt", [f.path for f in self.app().files])

    def test_comments_and_verdicts_belong_to_the_branch(self) -> None:
        app = self.app()
        self.goto_line_text(app, "new one")
        self.keys(app, "c", *"hm", "enter")
        (root,) = self.store.threads()
        self.assertEqual(
            (root["unit"], root["branch"], root.get("commit_title")),
            ("branch topic", "topic", None),
        )
        fi = next(i for i, f in enumerate(app.files) if f.path == "b.txt")
        app.session.toggle_file_verdict(fi, "approved")
        self.write(
            "a.txt", ["top"] + BODY[:10] + ["new one", "new two"] + BODY[10:]
        )
        git(self.repo, "commit", "-qam", "Add top")
        app = self.app()
        where = app.session.placed[root["id"]]
        self.assertEqual(where[0], "line")
        fi = next(i for i, f in enumerate(app.files) if f.path == "b.txt")
        self.assertEqual(app.session.file_verdict(fi), "approved")
        out = branch_list("main..topic", False)
        self.assertIn("branch topic, main..topic  [1 open]", out)
        self.assertIn("b.txt  [approved]", out)

    def test_another_branch_does_not_see_them(self) -> None:
        app = self.app()
        app.session.toggle_verdict(0, "approved")
        git(self.repo, "switch", "-qc", "other")
        store, unit = branch_review("main..other")
        self.assertEqual(store.verdict("unit:branch other"), "")

    keys = TreeTests.keys
    goto_line_text = TreeTests.goto_line_text


class PruneTests(RepoTest):
    def test_drops_what_landed_and_keeps_the_rest(self) -> None:
        landed = self.store.add("me", "old", commit_title="Base")
        self.store.add("claude", "fixed", reply_to=landed)
        self.store.approve("Base", True)
        live = self.store.add("me", "split", commit_title="Add two lines")
        self.store.approve("Add two lines", True)
        mine = self.store.add("me", "both", commit_title="In both")
        with self.store.path.open("a") as handle:
            handle.write("not json\n")
        threads, approvals = self.store.prune(
            {"Base", "In both"}, {"Add two lines", "In both"}
        )
        self.assertEqual((threads, approvals), (1, 1))
        self.assertEqual(
            sorted(c["id"] for c in self.store.threads()), sorted([live, mine])
        )
        self.assertNotIn("Base", self.store.approvals)
        self.assertTrue(self.store.approvals["Add two lines"])
        self.assertIn("not json", self.store.path.read_text())
        self.assertEqual(self.store.prune({"Base"}, set()), (0, 0))

    def test_file_verdicts_go_with_their_commit(self) -> None:
        self.store.approve("Base", True, path="a.txt")
        self.store.approve("Live", True, path="a.txt")
        self.assertEqual(self.store.prune({"Base"}, set()), (0, 1))
        self.assertEqual(self.store.file_verdict("Base", "a.txt"), "")
        self.assertEqual(self.store.file_verdict("Live", "a.txt"), "approved")

    def test_an_append_meanwhile_is_not_lost(self) -> None:
        self.store.add("me", "old", commit_title="Base")
        real_load = self.store.load
        calls = []

        def load_then_append() -> None:
            real_load()
            if not calls:
                calls.append(1)
                with self.store.path.open("a") as handle:
                    handle.write(json.dumps({"id": "late", "text": "hi"}))
                    handle.write("\n")

        self.store.load = load_then_append
        self.store.prune({"Base"}, set())
        self.store.load = real_load
        self.store.load()
        self.assertIn("late", self.store.comments)
        self.assertEqual(self.store.threads()[0]["id"], "late")


class AppTests(RepoTest):
    def app(self) -> App:
        args = log_args("main..topic")
        app = App(args, run_git("log", args), self.store, "log")
        app.term = FakeTerm()
        app.draw()
        return app

    def keys(self, app: App, *keys: str) -> None:
        for key in keys:
            app.handle(key)
            app.draw()

    def goto_text(self, app: App, text: str) -> None:
        app.set_cur(
            next(
                i
                for i, r in enumerate(app.rows)
                if r.kind == "line" and app.row_text(r) == text
            )
        )

    def test_typing_in_a_prompt_redraws_the_status_line(self) -> None:
        app = self.app()
        frames: list[str] = []
        app.term.write = frames.append
        self.goto_text(app, "new one")
        self.keys(app, "c", "o", "k")
        opened, *typed = frames
        self.assertIn("new one", opened)
        self.assertNotIn("new one", typed[-1])
        self.assertIn("comment: ok", ANSI_RE.sub("", typed[-1]))
        self.keys(app, "esc")
        self.assertIn("new one", frames[-1])

    def test_big_files_are_colored_in_the_back(self) -> None:
        app = self.app()
        woke = threading.Event()
        app.highlighter = Highlighter(app.root, woke.set)
        self.addCleanup(app.highlighter.stop)
        with unittest.mock.patch("diffview.app.SYNC_LINES", 0):
            self.assertEqual(app.highlight(0).tokens, {})
            self.assertTrue(woke.wait(5))
            app.dirty = False
            app.poll_highlights()
        self.assertTrue(app.dirty)
        self.assertTrue(app.highlights[0].tokens)

    def test_comment_reply_resolve_approve(self) -> None:
        app = self.app()
        self.goto_text(app, "new one")
        self.keys(app, "c", *"looks off", "enter")
        (root,) = self.store.threads()
        self.assertEqual(root["line_text"], "new one")
        self.assertEqual(root["commit_title"], "Add two lines")
        notes = [r for r in app.rows if r.kind == "note"]
        self.assertEqual([r.tone for r in notes], ["head", "body"])

        self.keys(app, "gg", "]", "n")
        self.assertEqual(app.rows[app.cur].note, root["id"])
        self.keys(app, "x")
        self.assertFalse(self.store.is_open(root["id"]))
        self.keys(app, "c", *"no", "enter")
        self.assertTrue(self.store.is_open(root["id"]))
        self.assertEqual(len(self.store.replies(root["id"])), 1)

        self.keys(app, "C", *"split it", "enter")
        self.assertNotIn("Add two lines", self.store.approvals)
        self.keys(app, "<", "M-a")
        self.assertTrue(self.store.approvals["Add two lines"])
        self.assertEqual(len(self.store.threads()), 2)
        self.assertEqual(app.review_summary(), "2 open  ✓1/1")

        self.keys(app, "z", "u")
        self.assertTrue(any(r.kind == "note" for r in app.rows))
        self.keys(app, "]", "n", "x", "]", "n", "x")
        self.assertFalse(any(r.kind == "note" for r in app.rows))

    def test_alt_b_and_esc_keep_the_comment(self) -> None:
        app = self.app()
        self.goto_text(app, "new one")
        self.keys(app, "c", *"fix this", "M-b", "M-b", *"please ", "esc")
        self.assertIsNone(app.prompt)
        self.assertEqual(self.store.threads(), [])
        self.keys(app, "c")
        self.assertEqual(app.prompt, ("comment", "please fix this"))
        self.keys(app, "end", "!", "enter")
        (root,) = self.store.threads()
        self.assertEqual(root["text"], "please fix this!")
        self.assertEqual(app.drafts, {})

    def test_three_states(self) -> None:
        app = self.app()
        title = "Add two lines"
        self.assertEqual(self.store.verdict(title), "")
        self.keys(app, "M-r")
        self.assertEqual(self.store.verdict(title), "changes requested")
        self.keys(app, "M-a")
        self.assertEqual(self.store.verdict(title), "approved")
        self.keys(app, "M-r")
        self.assertEqual(self.store.verdict(title), "changes requested")
        self.keys(app, "M-r")
        self.assertEqual(self.store.verdict(title), "")
        last = json.loads(self.store.path.read_text().splitlines()[-1])
        self.assertEqual(
            (last["approved"], last["changes_requested"]), (False, False)
        )

    def test_a_failed_reload_keeps_the_view_and_says_why(self) -> None:
        app = self.app()
        before = len(app.files)
        git(self.repo, "reset", "-q", "--hard", "main")
        self.keys(app, "C-r")
        self.assertIn("nothing is left", app.alert[0])
        self.assertEqual(len(app.files), before)
        self.keys(app, "q")
        self.assertIsNone(app.alert)
        git(self.repo, "branch", "-m", "main", "gone")
        self.keys(app, "C-r")
        self.assertIn("git failed", app.alert[0])
        self.assertTrue(any("main" in line for line in app.alert[1]))
        self.assertEqual(len(app.files), before)

    def test_a_comment_on_the_file_header_stays_with_the_file(self) -> None:
        app = self.app()
        header = next(i for i, r in enumerate(app.rows) if r.kind == "file")
        app.set_cur(header)
        self.keys(app, "c", *"rename it", "enter")
        (root,) = self.store.threads()
        self.assertEqual((root["path"], root["line_text"]), ("a.txt", None))
        files, commits = self.diff()
        self.assertEqual(place(root, files, commits), ("file", 0))
        after = app.rows[header + 1]
        self.assertEqual((after.kind, after.thread), ("note", root["id"]))
        git(self.repo, "checkout", "HEAD~1", "--", "a.txt")
        self.write("c.txt", ["other"])
        git(self.repo, "add", "a.txt", "c.txt")
        git(self.repo, "commit", "-q", "--amend", "--no-edit")
        files, commits = self.diff()
        self.assertEqual(place(root, files, commits)[0], "outdated")

    def test_dot_comma_and_angles_jump(self) -> None:
        self.write("b.txt", ["b"])
        git(self.repo, "add", "b.txt")
        git(self.repo, "commit", "-qm", "Add b")
        app = self.app()

        def where() -> tuple:
            return app.pages[app.current_page()]

        self.assertEqual(where(), ("commit", 0))
        self.keys(app, ".")
        self.assertEqual(where(), ("file", 0))
        self.keys(app, ".")
        self.assertEqual(where(), ("commit", 1))
        self.keys(app, ",")
        self.assertEqual(where(), ("file", 0))
        self.keys(app, ">")
        self.assertEqual(where(), ("commit", 1))
        self.keys(app, "<")
        self.assertEqual(where(), ("commit", 0))

    def test_files_with_threads_get_a_badge(self) -> None:
        app = self.app()
        self.assertEqual(app.file_badge(0), ("", ""))
        self.goto_text(app, "new one")
        self.keys(app, "c", *"hm", "enter")
        self.assertEqual(app.file_badge(0), (" ●1", "state.warning"))
        self.keys(app, "]", "n", "x")
        self.assertEqual(app.file_badge(0), (" ○", "text.faint"))

    def test_verdicts_go_to_the_file_or_the_commit(self) -> None:
        app = self.app()
        title = "Add two lines"
        self.keys(app, ".", "M-a")
        self.assertEqual(self.store.file_verdict(title, "a.txt"), "approved")
        self.assertEqual(self.store.verdict(title), "approved")  # its only
        self.assertEqual(app.here_verdict(), "approved")
        self.keys(app, "M-r")
        self.assertEqual(
            self.store.file_verdict(title, "a.txt"), "changes requested"
        )
        self.assertEqual(self.store.verdict(title), "changes requested")
        self.keys(app, "<", "M-a")  # the whole commit: each file too
        self.assertEqual(self.store.verdict(title), "approved")
        self.assertEqual(app.file_verdict(0), "approved")
        self.assertEqual(app.here_verdict(), "approved")
        self.keys(app, ".", "M-r")
        self.assertEqual(app.file_verdict(0), "changes requested")
        self.assertEqual(app.verdict(0), "changes requested")  # its only

    def test_r_requests_changes_and_C_r_reloads(self) -> None:
        app = self.app()
        self.keys(app, ".", "r")
        fi = app.current_file()
        self.assertEqual(app.file_verdict(fi), "changes requested")
        self.keys(app, "r")
        self.assertEqual(app.file_verdict(fi), "")
        self.keys(app, "C-r")
        self.assertEqual(app.message[0], "reloaded")

    def test_a_refresh_follows_the_repository_quietly(self) -> None:
        app = self.app()
        app.flash("before")
        self.write("a.txt", ["top", *BODY[:10], "new one", "new two"])
        git(self.repo, "commit", "-qam", "More")
        app.refresh({"git"})
        self.assertEqual(len(app.commits), 2)
        self.assertEqual(app.message[0], "before")  # not a word
        self.comment_on("new one")
        app.refresh({"review"})
        self.assertTrue(any(r.kind == "note" for r in app.rows))
        git(self.repo, "branch", "-m", "main", "gone")
        app.refresh({"git"})  # git fails: the diff stays, no box
        self.assertEqual(len(app.commits), 2)
        self.assertIsNone(app.alert)

    def test_A_and_the_approve_commands(self) -> None:
        self.add_tree()
        app = self.app()
        title = "Add a tree"
        self.keys(app, ">", ".", "A")
        fi = app.current_file()
        self.assertEqual(app.file_verdict(fi), "approved")
        self.keys(app, "A")
        self.assertEqual(app.file_verdict(fi), "")
        app.command("approve-file")
        app.command("approve-file")  # stays approved
        self.assertEqual(app.file_verdict(fi), "approved")
        self.assertEqual(self.store.verdict(title), "")
        self.keys(app, "<", ">")
        app.command("approve-file")  # a message page is no file
        self.assertEqual(self.store.verdict(title), "")
        self.keys(app, ".")
        app.command("approve")
        app.command("approve")  # stays approved
        self.assertEqual(self.store.verdict(title), "approved")

    def test_the_files_give_their_commit_its_verdict(self) -> None:
        self.add_tree()
        app = self.app()
        title = "Add a tree"
        self.keys(app, ">")
        for _ in range(3):
            self.keys(app, ".", "M-a")
        self.assertEqual(self.store.verdict(title), "")
        self.keys(app, ".", "M-r")
        self.assertEqual(self.store.verdict(title), "changes requested")
        self.keys(app, "M-a")
        self.assertEqual(self.store.verdict(title), "approved")
        self.keys(app, "M-a")  # one taken back takes it back
        self.assertEqual(self.store.verdict(title), "")
        self.keys(app, "M-A", "M-a", "M-a")
        self.assertEqual(self.store.verdict(title), "approved")  # its own

    def test_judged_files_and_directories_are_tinted(self) -> None:
        self.add_tree()
        app = self.app()
        self.keys(app, "C-p", *"src/a/x", "enter", "M-a", ".", "M-r")
        a = app.files[app.current_file()]
        node = next(
            n
            for _, n in walk_tree(app.tree, everything=True)
            if n.name == "a" and n.is_dir
        )
        self.assertEqual(app.dir_verdict(node), "changes requested")
        self.assertEqual(app.verdict(app.files[0].commit), "")
        rows = [n for _, n in app.tree_rows()]
        lines = app.draw_tree(app.tree_width())
        text = ANSI_RE.sub("", lines[rows.index(node) - app.tree_top + 1])
        self.assertIn("a/ ✗", text)
        neon = "48;2;57;255;20"  # the commits' loud green
        self.assertNotIn(neon, "".join(lines))
        self.assertEqual(a.path, "src/a/y.txt")
        self.keys(app, "M-A")
        self.assertIn(neon, "".join(app.draw_tree(app.tree_width())))

    def test_reset_takes_the_verdicts_back(self) -> None:
        self.add_tree()
        app = self.app()
        self.keys(app, ".", "M-a", ">", ".", "M-r", ".", "M-a")
        self.keys(app, ":", *"reset", "enter")
        self.assertEqual(app.message[0], "took back 2 verdicts")
        self.assertEqual(self.store.verdict("Add two lines"), "approved")
        self.assertEqual(app.session.file_verdicts_of(1), [])
        self.keys(app, "M-r", ":", *"resetall", "enter")
        self.assertEqual(app.message[0], "took back 3 verdicts")
        self.assertEqual(self.store.verdict("Add two lines"), "")
        self.assertEqual(self.store.verdict("Add a tree"), "")
        self.assertEqual(self.app().session.file_verdicts_of(0), [])

    def test_alt_shift_judges_the_commit_from_a_file(self) -> None:
        app = self.app()
        title = "Add two lines"
        self.keys(app, ".", "M-A")
        self.assertEqual(self.store.verdict(title), "approved")
        self.assertEqual(self.store.file_verdict(title, "a.txt"), "")
        self.keys(app, "M-R")
        self.assertEqual(self.store.verdict(title), "changes requested")
        self.keys(app, "M-R")
        self.assertEqual(self.store.verdict(title), "")

    def add_commits(self, *names: str) -> None:
        for name in names:
            self.write(name, [name, name])
            git(self.repo, "add", name)
            git(self.repo, "commit", "-qm", f"Add {name}")

    def add_tree(self) -> None:
        for name in ("doc/w.txt", "src/a/x.txt", "src/a/y.txt", "src/b/z.txt"):
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            self.write(name, [name])
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "Add a tree")

    def path(self, app: App) -> str | None:
        fi = app.current_file()
        return None if fi is None else app.files[fi].path

    def test_brackets_r_walk_what_has_changes_requested(self) -> None:
        self.add_tree()
        app = self.app()
        self.keys(app, "]", "r")
        self.assertIn("no changes requested", app.message[0])
        self.goto_path(app, "src/a/y.txt")
        self.keys(app, "r")
        self.goto_path(app, "doc/w.txt")
        self.keys(app, "]", "r")
        self.assertEqual(self.path(app), "src/a/y.txt")
        self.keys(app, "gg", "<", "R")  # the first commit's message page
        page = app.current_page()
        self.keys(app, "]", "r")
        self.assertEqual(self.path(app), "src/a/y.txt")
        self.keys(app, "]", "r")  # round the end
        self.assertEqual(app.current_page(), page)
        self.assertIn("wrapped", app.message[0])
        self.keys(app, "[", "r")
        self.assertEqual(self.path(app), "src/a/y.txt")

    def goto_path(self, app: App, path: str) -> None:
        app.goto_file(
            next(i for i, f in enumerate(app.files) if f.path == path)
        )
        app.sync_tree()

    def test_C_o_and_C_i_walk_the_jumps(self) -> None:
        self.add_tree()
        app = self.app()
        start = app.mark()
        self.keys(app, ".", ".")  # two pages: two jumps
        second = app.mark()
        self.keys(app, "G", "k")  # G jumps from second, k is no jump
        moved = app.mark()
        self.keys(app, "C-o")
        self.assertEqual(app.mark(), second)
        self.keys(app, "C-o", "C-o")
        self.assertEqual(app.mark(), start)
        self.keys(app, "C-o")
        self.assertIn("oldest", app.message[0])
        self.keys(app, "C-i", "C-i")
        self.assertEqual(app.mark(), second)
        self.keys(app, "tab")  # C-i, as the terminal sends it
        self.assertEqual(app.mark(), moved)  # where C-o first left from
        self.keys(app, "C-i")
        self.assertIn("newest", app.message[0])
        self.keys(app, "C-o", "C-o", "C-o", ".")  # a new jump drops the rest
        self.keys(app, "C-i")
        self.assertIn("newest", app.message[0])

    def test_brackets_d_walk_directories(self) -> None:
        self.add_tree()
        app = self.app()
        self.keys(app, "]", "]")
        self.assertEqual(app.pages[app.current_page()], ("commit", 1))
        for want in ("doc/w.txt", "src/a/x.txt", "src/b/z.txt"):
            self.keys(app, "]", "d")
            self.assertEqual(self.path(app), want)
        self.keys(app, "]", "d")
        self.assertEqual(self.path(app), "src/b/z.txt")
        self.assertEqual(app.message[0], "no more directories")
        self.keys(app, "[", "d")
        self.assertEqual(self.path(app), "src/a/x.txt")
        self.keys(app, ".", "[", "d")
        self.assertEqual(self.path(app), "doc/w.txt")
        self.keys(app, "2", "]", "d")
        self.assertEqual(self.path(app), "src/b/z.txt")
        self.keys(app, "]", "f")
        self.assertEqual(self.path(app), "src/b/z.txt")  # the last page

    def test_ctrl_p_finds_a_file(self) -> None:
        self.add_tree()
        app = self.app()
        self.keys(app, "C-p", *"ay")
        self.assertEqual(app.prompt, ("file", "ay"))
        found = [app.files[fi].path for fi in app.finds()]
        self.assertEqual(found[0], "src/a/y.txt")
        self.keys(app, "enter")
        self.assertIsNone(app.prompt)
        self.assertEqual(self.path(app), "src/a/y.txt")

        self.keys(app, "C-p", *"txt", "C-n", "C-n", "C-p")
        self.assertEqual(app.picked, 1)
        picked = app.finds()[1]
        self.keys(app, "enter")
        self.assertEqual(app.current_file(), picked)

        self.keys(app, "C-p", *"qqq", "enter")
        self.assertEqual(app.message[0], "no file matches qqq")
        self.keys(app, "C-p", "x", "esc")
        self.assertIsNone(app.prompt)

    def test_zd_folds_the_other_directories(self) -> None:
        self.add_tree()
        app = self.app()

        def expanded() -> dict[str, bool]:
            return {
                n.name: n.expanded
                for _, n in walk_tree(app.tree, everything=True)
                if n.is_dir and not n.commit
            }

        self.keys(app, "C-p", *"src/a/x", "enter", "z", "d")
        self.assertEqual(
            expanded(), {"doc": False, "src": True, "a": True, "b": False}
        )
        self.keys(app, "]", "d")
        self.assertEqual(
            expanded(), {"doc": False, "src": True, "a": False, "b": True}
        )
        self.keys(app, "z", "d")
        self.assertTrue(all(expanded().values()))

    def test_brackets_u_skip_approved_files(self) -> None:
        self.add_tree()
        app = self.app()
        self.keys(app, "]", "u")
        self.assertEqual(self.path(app), "a.txt")
        self.keys(app, "M-a", "]", "u")
        self.assertEqual(self.path(app), "doc/w.txt")
        self.keys(app, "]", "u", "M-a", "]", "u")
        self.assertEqual(self.path(app), "src/a/y.txt")
        self.keys(app, "[", "u")
        self.assertEqual(self.path(app), "doc/w.txt")
        self.keys(app, "[", "u")
        self.assertEqual(self.path(app), "src/b/z.txt")
        self.assertEqual(app.message[0], "search wrapped around")
        for _ in range(3):
            self.keys(app, "M-a", "]", "u")
        self.assertEqual(app.message[0], "every file is approved")

    def test_approved_directories_fold(self) -> None:
        self.add_tree()
        app = self.app()
        dirs = {
            n.name: n
            for _, n in walk_tree(app.tree, everything=True)
            if n.is_dir and not n.commit
        }
        self.keys(app, "C-p", *"src/a/x", "enter", "M-a", ".", "M-a")
        self.assertTrue(dirs["a"].expanded)  # the open file's
        self.keys(app, ".")
        self.assertFalse(dirs["a"].expanded)
        self.assertTrue(dirs["src"].expanded)
        self.keys(app, "M-a", "C-p", *"doc", "enter")
        self.assertFalse(dirs["src"].expanded)  # all of it is approved
        self.assertEqual(self.path(app), "doc/w.txt")
        self.assertTrue(app.dir_approved(dirs["src"]))
        self.assertFalse(app.dir_approved(dirs["doc"]))
        src = [n for _, n in app.tree_rows()].index(dirs["src"])
        row = app.draw_tree(app.tree_width())[src - app.tree_top + 1]
        self.assertIn("src/ ✓", ANSI_RE.sub("", row))

    def test_a_file_verdict_lapses_once_its_diff_changes(self) -> None:
        app = self.app()
        self.keys(app, ".", "M-a", "+", "+")
        self.assertEqual(app.file_verdict(0), "approved")  # context is not
        app = self.app()
        self.assertEqual(app.file_verdict(0), "approved")
        self.write("a.txt", BODY[:10] + ["new one", "new 2"] + BODY[10:])
        git(self.repo, "commit", "-q", "--amend", "-a", "--no-edit")
        app = self.app()
        self.assertEqual(app.file_verdict(0), "")
        self.assertIn("changed since their verdict", app.message[0])
        self.keys(app, ".", "M-a")
        self.assertEqual(self.app().file_verdict(0), "approved")

    def test_a_commit_approved_whole_approves_each_file(self) -> None:
        self.add_commits("b.txt")
        self.write("c.txt", ["c"])
        git(self.repo, "add", "c.txt")
        git(self.repo, "commit", "-q", "--amend", "--no-edit")
        app = self.app()
        ci = next(
            ci for ci, c in enumerate(app.commits) if c.subject == "Add b.txt"
        )
        files = [fi for fi, f in enumerate(app.files) if f.commit == ci]
        app.session.toggle_verdict(ci, "approved")
        app = self.app()
        self.assertEqual(app.verdict(ci), "approved")
        self.assertEqual(
            [app.file_verdict(fi) for fi in files], ["approved", "approved"]
        )
        self.write("c.txt", ["c", "more"])
        git(self.repo, "commit", "-q", "--amend", "-a", "--no-edit")
        app = self.app()
        by_path = {app.files[fi].path: fi for fi in files}
        self.assertEqual(app.verdict(ci), "")  # c.txt changed
        self.assertEqual(app.file_verdict(by_path["b.txt"]), "approved")
        self.assertEqual(app.file_verdict(by_path["c.txt"]), "")
        self.assertEqual(app.session.lapsed(), [by_path["c.txt"]])
        app.session.toggle_file_verdict(by_path["c.txt"], "approved")
        self.assertEqual(self.app().verdict(ci), "approved")

    def test_approved_commits_fold_once_left(self) -> None:
        self.add_commits("b.txt", "c.txt")
        self.store.approve("Add c.txt", True)
        app = self.app()
        order = [c.subject for c in app.commits]
        self.assertEqual(order, ["Add two lines", "Add b.txt", "Add c.txt"])

        def expanded() -> list[bool]:
            return [app.tree.children[f"c:{ci}"].expanded for ci in range(3)]

        self.assertEqual(expanded(), [True, True, False])
        self.keys(app, "M-A")
        self.assertEqual(expanded(), [True, True, False])  # still reading it
        self.keys(app, ">")
        self.assertEqual(expanded(), [False, True, False])
        self.keys(app, "M-A", "M-A", ">")  # taken back: stays open
        self.assertEqual(expanded(), [False, True, True])  # opened to read

    def test_the_tree_counts_what_is_left(self) -> None:
        self.add_commits("b.txt")
        self.store.approve("Add b.txt", True)
        app = self.app()
        ci = next(
            ci for ci, c in enumerate(app.commits) if c.subject == "Add b.txt"
        )
        self.assertEqual(app.commit_counts(ci), "")
        self.assertEqual(app.commit_counts(1 - ci), " 1 file +2 -0")
        title = ANSI_RE.sub("", app.draw_tree(app.tree_width())[0])
        self.assertIn("1 of 2 files left +2 -0", title)

    def test_the_tree_keeps_what_comes_next_in_sight(self) -> None:
        self.add_commits(*(f"f{n:02}.txt" for n in range(40)))
        app = self.app()
        self.keys(app, *["."] * 20)
        rows = app.tree_rows()
        h = app.body_h - 1
        self.assertGreaterEqual(app.tree_top + h - 1 - app.tree_cur, h // 3)
        self.assertLess(app.tree_cur, len(rows))

    def test_zc_and_zo_fold_the_current_commit(self) -> None:
        self.add_commits("b.txt")
        app = self.app()
        node = app.tree.children["c:0"]
        self.keys(app, ".", "zc", "j")
        self.assertFalse(node.expanded)  # stays folded while open
        self.assertIs(app.tree_rows()[app.tree_cur][1], node)
        self.keys(app, ">", "<")
        self.assertFalse(node.expanded)
        self.keys(app, "zo")
        self.assertTrue(node.expanded)
        self.keys(app, ">")
        self.assertTrue(node.expanded)

    def test_clicks_in_the_tree_open_files_and_fold(self) -> None:
        self.add_commits("b.txt")
        app = self.app()
        rows = app.tree_rows()
        b = next(i for i, (_, n) in enumerate(rows) if n.name == "b.txt")
        app.click_tree(b - app.tree_top + 1)
        self.assertEqual(app.files[app.current_file()].path, "b.txt")
        node = app.tree.children["c:0"]
        app.click_tree([n for _, n in rows].index(node) - app.tree_top + 1)
        self.assertFalse(node.expanded)
        self.assertTrue(app.tree_free)  # the tree stays where it was

    def test_one_commit_still_shows_its_badge(self) -> None:
        self.store.approve("Add two lines", True)
        app = self.app()
        (node,) = [n for n in app.tree.children.values() if n.commit]
        self.assertEqual(app.commit_badge(node.rank), ("✓", "state.success"))

    def test_mouse_and_help(self) -> None:
        app = self.app()
        tree_w = app.tree_width()
        app.mouse(Mouse(0, tree_w + 10, 2, True))
        app.mouse(Mouse(0, tree_w + 10, 2, True))
        self.assertEqual(app.prompt and app.prompt[0], "comment")
        self.keys(app, "esc", ":", "h", "e", "l", "p", "enter")
        self.assertTrue(app.show_help)
        app.draw()
        self.keys(app, "j", "q")
        self.assertFalse(app.show_help)
        app.mouse(Mouse(65, tree_w + 10, 8, True))
        app.mouse(Mouse(64, 2, 3, True))
        app.mouse(Mouse(0, 2, 3, True))
        app.draw()


# A review store command keeping the records in a file of its own, and
# logging each call with its context, as the protocol has them.
FAKE_STORE = """\
import json, os, sys
from pathlib import Path
op, ctx = sys.argv[1], json.loads(sys.argv[2])
home = Path(os.environ["FAKE_STORE_HOME"])
data = home / "records.jsonl"
with (home / "calls.jsonl").open("a") as log:
    log.write(json.dumps([op, ctx]) + "\\n")
lines = data.read_text().splitlines() if data.exists() else []
if op == "load":
    print("\\n".join(lines))
elif op == "append":
    rec = json.loads(sys.stdin.read())
    with data.open("a") as f:
        f.write(json.dumps(rec) + "\\n")
elif op == "version":
    print(len(lines))
elif op == "drop":
    body = json.loads(sys.stdin.read())
    kept = [l for l in lines if (lambda r: r.get("id") not in body["ids"] and not
            (r.get("type") == "approval" and r.get("commit_title") in body["titles"]))(json.loads(l))]
    data.write_text("".join(l + "\\n" for l in kept))
elif op == "watch":
    if os.environ.get("FAKE_STORE_WATCH"):
        print(data)
elif op in ("open", "close") and not os.environ.get("FAKE_STORE_OLD"):
    with (home / "calls.jsonl").open("a") as log:
        log.write(json.dumps(["did-" + op, json.loads(sys.stdin.read())]) + "\\n")
else:
    sys.exit("unknown op " + op)
"""


class StatusTests(RepoTest):
    def test_covered_needs_every_commit_approved_at_its_diff(self) -> None:
        self.assertFalse(review_status("main..topic")["covered"])
        files, commits = self.diff()
        s = Session(self.store, files, commits)
        self.store.approve("Add two lines", True, digests=s.digests(0))
        status = review_status("main..topic")
        self.assertTrue(status["covered"])
        self.assertEqual(status["branch"], "topic")
        self.assertEqual(status["commits"][0]["verdict"], "approved")
        # The same title with another diff is not what was approved.
        self.write("a.txt", BODY[:10] + ["new one", "changed"] + BODY[10:])
        git(self.repo, "commit", "-q", "--amend", "-am", "Add two lines")
        status = review_status("main..topic")
        self.assertFalse(status["covered"])
        self.assertEqual(status["commits"][0]["verdict"], "")

    def test_list_json_prints_the_status(self) -> None:
        with unittest.mock.patch("builtins.print") as out:
            review_main(["list", "--json", "main..topic"])
        printed = json.loads(out.call_args.args[0])
        self.assertEqual(printed["range"], "main..topic")
        self.assertFalse(printed["covered"])


class CommandStoreTests(RepoTest):
    def setUp(self) -> None:
        super().setUp()
        self.home = Path(self.tmp.name) / "store-home"
        self.home.mkdir()
        script = self.home / "store.py"
        script.write_text(FAKE_STORE)
        self.command = f"python3 {script}"
        self.env = {"FAKE_STORE_HOME": str(self.home)}
        for k, v in self.env.items():
            os.environ[k] = v
        self.addCleanup(os.environ.pop, "FAKE_STORE_HOME", None)
        self.addCleanup(os.environ.pop, STORE_ENV, None)
        os.environ.pop(STORE_ENV, None)

    def calls(self) -> list:
        path = self.home / "calls.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()]

    def records(self) -> list[dict]:
        path = self.home / "records.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()]

    def test_git_config_selects_the_command_and_records_go_there(self) -> None:
        git(self.repo, "config", "review.store", self.command)
        self.store = open_review("topic")
        self.assertIsNone(self.store.path)
        self.assertIn(self.command, self.store.where)
        cid = self.comment_on("new one")
        self.store.approve("Add two lines", True)
        self.assertFalse((self.repo / ".git/review.jsonl").exists())
        self.assertEqual(self.records()[0]["id"], cid)
        self.assertEqual(self.records()[0]["branch"], "topic")
        op, ctx = self.calls()[-1]
        self.assertEqual(op, "append")
        self.assertEqual(ctx["branch"], "topic")
        self.assertEqual(Path(ctx["git_dir"]), (self.repo / ".git").resolve())
        self.assertEqual(Path(ctx["worktree"]), self.repo.resolve())
        again = open_review("topic")
        self.assertEqual(again.verdict("Add two lines"), "approved")
        self.assertEqual(self.where(cid), ("line", "new one", 11))
        out = review_list("main..topic", False)
        self.assertIn("approved", out)
        self.assertIn(f"#{cid} open", out)

    def test_the_environment_wins_and_empty_means_the_file(self) -> None:
        git(self.repo, "config", "review.store", "false")
        os.environ[STORE_ENV] = self.command
        self.assertIsInstance(open_review().backend, CommandBackend)
        os.environ[STORE_ENV] = ""
        self.assertEqual(
            open_review().path, (self.repo / ".git/review.jsonl").resolve()
        )

    def run_review(self) -> None:
        """git review main..topic, quitting at once; the close runs here,
        not in its detached process, so the test sees it."""
        with (
            unittest.mock.patch("sys.stdout.isatty", return_value=True),
            unittest.mock.patch("diffview.cli.App.run"),
            unittest.mock.patch(
                "diffview.cli.spawn_close", side_effect=OSError
            ),
        ):
            review_main(["main..topic"])

    def test_a_review_opens_and_closes_with_its_verdicts(self) -> None:
        git(self.repo, "config", "review.store", self.command)
        self.store = open_review("topic")
        self.store.approve("Add two lines", True)
        self.run_review()
        said = {op: body for op, body in self.calls() if op.startswith("did-")}
        self.assertEqual(said["did-open"]["range"], "main..topic")
        self.assertEqual(said["did-open"]["pid"], os.getpid())
        closed = said["did-close"]
        self.assertEqual(closed["pid"], os.getpid())
        self.assertEqual(closed["branch"], "topic")
        self.assertTrue(closed["covered"])
        self.assertEqual(
            [(c["title"], c["verdict"]) for c in closed["commits"]],
            [("Add two lines", "approved")],
        )

    def test_a_store_without_open_still_reviews(self) -> None:
        git(self.repo, "config", "review.store", self.command)
        os.environ["FAKE_STORE_OLD"] = "1"
        self.addCleanup(os.environ.pop, "FAKE_STORE_OLD", None)
        self.run_review()
        self.assertNotIn("close", [op for op, _ in self.calls()])

    def test_prune_drops_through_the_command(self) -> None:
        self.store = Review(CommandBackend(self.command, {"branch": None}))
        landed = self.store.add("me", "old", commit_title="Base")
        self.store.add("claude", "fixed", reply_to=landed)
        self.store.approve("Base", True)
        live = self.store.add("me", "split", commit_title="Add two lines")
        self.assertEqual(self.store.prune({"Base"}, {"Add two lines"}), (1, 1))
        self.assertEqual([r.get("id") for r in self.records()], [live])
        self.assertEqual([c["id"] for c in self.store.threads()], [live])

    def test_a_failing_command_says_why_and_keeps_what_was(self) -> None:
        self.store = Review(CommandBackend(self.command, {}))
        self.store.add("me", "kept", commit_title="Add two lines")
        self.store.backend.command = "echo broken >&2; exit 3; :"
        with self.assertRaisesRegex(StoreError, "load failed: broken"):
            self.store.load()
        self.assertEqual(len(self.store.threads()), 1)
        with self.assertRaises(StoreError):
            self.store.add("me", "lost", commit_title="Add two lines")
        self.assertEqual(len(self.store.threads()), 1)

    def watcher(
        self, backend: CommandBackend
    ) -> tuple[Watcher, threading.Event]:
        woke = threading.Event()
        paths = backend.watch_paths()
        w = Watcher(
            self.repo / ".git",
            self.repo / ".git",
            paths,
            None,
            woke.set,
            poll_every=0.2,
            review_version=None if paths else backend.version,
        )
        w.start()
        self.addCleanup(w.stop)
        return w, woke

    def test_the_watcher_polls_the_version(self) -> None:
        backend = CommandBackend(self.command, {})
        self.assertEqual(backend.watch_paths(), [])
        w, woke = self.watcher(backend)
        Review(backend).add("me", "hi", commit_title="Add two lines")
        self.assertTrue(woke.wait(5))
        self.assertIn("review", w.take())

    def test_the_watcher_follows_the_paths_watch_names(self) -> None:
        os.environ["FAKE_STORE_WATCH"] = "1"
        self.addCleanup(os.environ.pop, "FAKE_STORE_WATCH", None)
        backend = CommandBackend(self.command, {})
        (self.home / "records.jsonl").write_text("")
        self.assertEqual(backend.watch_paths(), [self.home / "records.jsonl"])
        w, woke = self.watcher(backend)
        self.assertIsNotNone(w.inotify)
        Review(backend).add("me", "hi", commit_title="Add two lines")
        self.assertTrue(woke.wait(5))
        self.assertEqual(w.take(), {"review"})


class MarkdownTests(unittest.TestCase):
    def test_comment_is_read_as_markdown(self):
        lines = markdown_lines("Use `foo()` *here*.\n```c\nint x;\n```")
        styles = {value: ttype for ttype, value in lines[0]}
        self.assertIn(Generic.Emph, styles["*here*"].split())
        self.assertIn(String.Backtick, styles["`foo()`"].split())
        self.assertIn(Keyword.Type, [t for t, v in lines[2] if v == "int"])

    def test_wrapped_parts_keep_their_tokens(self):
        line = "- one **two** three four"
        parts = ["- one **two**", "  three four"]
        cuts = wrap_tokens(line, markdown_lines(line)[0], parts)
        self.assertEqual(["".join(v for _, v in c) for c in cuts], parts)
        self.assertIn(
            Generic.Strong, [t for t, v in cuts[0] if v == "**two**"]
        )

    def test_changed_part_keeps_no_tokens(self):
        cuts = wrap_tokens("a\tb", [(Token.Text, "a\tb")], ["a b"])
        self.assertEqual(cuts, [[]])

    def test_emphasis_turns_italic_and_bold(self):
        self.assertTrue(token_style(Generic.Emph, Style()).italic)
        self.assertTrue(token_style(Generic.Strong, Style()).bold)
        self.assertIn(";3;", sgr(Style(italic=True)) + ";")


if __name__ == "__main__":
    unittest.main()


def test_quitting_hands_the_close_to_a_detached_process() -> None:
    # Closing in the foreground held the terminal on a half-restored screen
    # while the range and the store were read.
    from diffview import cli

    store = unittest.mock.Mock()
    with unittest.mock.patch.object(cli.subprocess, "Popen") as popen:
        cli.close_review(store, {"pid": 1, "range": "a..b"})
    store.backend.close.assert_not_called()
    args, kwargs = popen.call_args
    assert "finish_review" in args[0][2]
    assert json.loads(args[0][3]) == {"pid": 1, "range": "a..b"}
    assert kwargs["start_new_session"]


def test_without_a_process_it_closes_here() -> None:
    from diffview import cli

    store = unittest.mock.Mock()
    with (
        unittest.mock.patch.object(cli, "spawn_close", side_effect=OSError),
        unittest.mock.patch.object(
            cli, "review_status", return_value={"x": 1}
        ),
    ):
        cli.close_review(store, {"pid": 1, "range": "a..b"})
    store.backend.close.assert_called_once_with(
        {"pid": 1, "range": "a..b", "x": 1}
    )


def test_a_reply_counts_as_seen_only_once_drawn(tmp_path, monkeypatch) -> None:
    # Opening a review marked every reply read; only one drawn on screen is.
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "commit.gpgsign", "false")
    (tmp_path / "a.txt").write_text("\n".join(BODY) + "\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "Base")
    git(tmp_path, "switch", "-qc", "topic")
    lines = BODY[:10] + ["new one", "new two"] + BODY[10:]
    (tmp_path / "a.txt").write_text("\n".join(lines) + "\n")
    git(tmp_path, "commit", "-qam", "Add two lines")
    monkeypatch.chdir(tmp_path)
    store = Review(tmp_path / ".git/review.jsonl")
    root = store.add("me", "why?", commit_title="Add two lines")
    reply = store.add("claude", "because", reply_to=root)
    mine = store.add("me", "ok", reply_to=root)
    args = log_args("main..topic")
    app = App(args, run_git("log", args), store, "log")
    app.term = FakeTerm()

    app.mark_seen()  # opened, nothing drawn yet
    assert not store.comments[reply].get("seen")

    app.dirty = True
    app.draw()
    app.mark_seen()
    assert store.comments[reply].get("seen")
    assert not store.comments[mine].get("seen")  # the user's own
    on_disk = (tmp_path / ".git/review.jsonl").read_text()
    assert '"seen"' in on_disk


def test_a_stacked_review_keeps_the_threads_of_its_base(
    tmp_path, monkeypatch
) -> None:
    # Opening pr/b's review on top of pr/a pruned a comment just left on
    # pr/a's commit: everything in the base counted as landed.
    from diffview.cli import pruned

    def run(*args: str) -> None:
        git(tmp_path, "-c", "commit.gpgsign=false", *args)

    run("init", "-q", "-b", "main")
    run("commit", "-q", "--allow-empty", "-m", "Base")
    run("switch", "-qc", "pr/a")
    run("commit", "-q", "--allow-empty", "-m", "Split the controller")
    run("switch", "-qc", "pr/b")
    run("commit", "-q", "--allow-empty", "-m", "Add the tables")
    monkeypatch.chdir(tmp_path)
    store = Review(tmp_path / ".git/review.jsonl")
    kept = store.add(
        "me", "not what i wanted", commit_title="Split the controller"
    )
    gone = store.add("me", "old", commit_title="Base")

    said = pruned(store, "pr/a..pr/b")
    ids = {c["id"] for c in store.threads()}
    assert kept in ids  # pr/a is still in review
    assert gone not in ids  # Base is on main: landed
    assert said == "pruned 1 thread of commits already in pr/a"
