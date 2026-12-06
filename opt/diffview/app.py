"""The diff viewer: its state, cursor and keys."""

import os
import re
import shlex
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from .draw import FINDER_ROWS, Draw
from .finder import rank
from .gitio import (
    GitError,
    git_common_dir,
    git_dir,
    git_root,
    initial_context,
    run_git,
)
from .highlight import (
    SYNC_LINES,
    Highlight,
    Highlighter,
    file_lines,
    highlight_file,
)
from .model import (
    TRAILER_RE,
    Commit,
    FileDiff,
    Hunk,
    parse_diff,
    wrap,
)
from .notes import NOTE_PROMPTS, Notes
from .prompt import edit_line
from .review import Review, now_iso
from .rows import Quit, Row
from .sources import TreeSource
from .stores import StoreError
from .term import Mouse, Terminal
from .theme import PLAIN, Style, role
from .tree import Node, build_tree, walk_tree
from .watch import Watcher

CONTEXT_STEP = 3
REBUILD_EVERY = 0.1  # seconds between rebuilds while a source reads
FULL_CONTEXT = 1_000_000  # as -U, enough to show every line of a file
MAX_JUMPS = 100
DRAW_EVERY = 0.05  # seconds between frames while keys come faster
# Keys that jump as vim's do, so C-o comes back from them; leaving the
# page, a prompt's Enter that moves and a click that does always count.
JUMP_KEYS = set("gg G home end n N ]n [n ]] [[ } {".split())


def max_line_number(files: list[FileDiff]) -> int:
    """The biggest line number of the diffs. Numbers grow down a hunk, so
    each side's last one is its biggest."""
    most = 1
    for f in files:
        for h in f.hunks:
            old = new = None
            for line in reversed(h.lines):
                old = old if old is not None else line.old
                new = new if new is not None else line.new
                if old is not None and new is not None:
                    break
            most = max(most, old or 0, new or 0)
    return most


class App(Draw, Notes):
    def __init__(
        self,
        git_args: list[str] | None,
        text: str,
        review: Review | None = None,
        git_cmd: str = "diff",
        source: TreeSource | None = None,
        unit: Callable[[list[FileDiff]], tuple[list[FileDiff], list[Commit]]]
        | None = None,
    ) -> None:
        self.git_args = git_args
        # Makes the whole diff one unit of the review, as for git review
        # branch, not a commit per commit; run again on each reload.
        self.unit = unit
        self.git_cmd = git_cmd
        self.review = review
        self.on_screen: set[str] = set()  # comments drawn in the last frame
        self.hide_resolved = False
        self.prompt_target: tuple | None = None
        self.last_click, self.last_time = -1, 0.0
        self.tree_free = False  # the wheel scrolled the tree off its cursor
        # Commits approved while open, folded in the tree once left.
        self.fold_on_leave: set[int] = set()
        # Commits folded in the tree with zc, kept folded even while open.
        self.tree_folded: set[int] = set()
        self.fold_dirs = False  # zd: every directory folded but the open one
        self.picked = 0  # the match the file finder is on
        self.help_top = 0
        self.source = source
        self.watcher: Watcher | None = None
        # Colors big files in the back while the viewer runs; without it,
        # as in the tests, every file is colored when first drawn.
        self.highlighter: Highlighter | None = None
        self.rebuilt = 0.0  # when rows were last rebuilt for the source
        self.root = git_root()
        self.folded: set[str] = set()
        self.cur = self.top = self.hscroll = 0
        self.show_tree = True
        self.tree_cur = 0
        self.tree_top = 0
        self.count = ""
        self.pending = ""
        self.prompt: tuple[str, str] | None = None
        self.prompt_pos = 0  # the cursor, in characters
        self.drafts: dict[tuple, str] = {}  # comments left with Esc
        # Where C-o and C-i go, as marks; jump_at is the one C-o left the
        # cursor on, or len(jumps) when it is anywhere else.
        self.jumps: list[tuple] = []
        self.jump_at = 0
        self.search: tuple[re.Pattern, int] | None = None
        self.message = ("", PLAIN)
        self.show_help = False
        self.alert: tuple[str, list[str]] | None = None  # a box for errors
        self.width, self.height = 80, 24
        # More than the status line changed since the last frame: typing in
        # a prompt redraws that line alone.
        self.dirty = True
        self.wrap_width = 0
        self.base_context = self.context = initial_context(git_args)
        self.full = False
        # Each file's hunks per -U, when they come from re-diffing blobs.
        self.hunk_cache: dict[
            tuple[int, int], tuple[list[Hunk], int, int]
        ] = {}
        if source is not None:
            self.load_units(*source.listing())
        else:
            self.load(text)

    # model

    def load(self, text: str) -> None:
        self.text = text
        files, commits = parse_diff(text)
        if self.unit is not None:
            files, commits = self.unit(files)
        self.load_units(files, commits)

    def load_units(self, files: list[FileDiff], commits: list[Commit]) -> None:
        self.commits = commits
        # A review keeps a commit node even for one commit: its badge
        # tells whether it is approved.
        by_commit = self.review is not None
        tree = build_tree(files, self.commits, by_commit)
        order = [
            n.file
            for _, n in walk_tree(tree, everything=True)
            if n.file is not None
        ]
        self.files = [files[i] for i in order]
        self.commit_files: dict[int, list[int]] = {}
        for fi, f in enumerate(self.files):
            self.commit_files.setdefault(f.commit, []).append(fi)
        self.tree = build_tree(self.files, self.commits, by_commit)
        self.highlights: dict[int, Highlight] = {}
        # A reload (new context, a refresh) can leave fewer rows than the
        # cursor's index: put it at the start of the page it was on until
        # the caller restores the exact place.
        rows = getattr(self, "rows", [])
        page = rows[self.cur].page if 0 <= self.cur < len(rows) else 0
        self.build_rows()
        if self.pages:
            page = self.clamp(page, 0, len(self.pages) - 1)
            self.cur = self.top = self.spans[page][0]
        else:
            self.cur = self.top = 0
        self.fold_approved()
        if self.session and (n := len(self.session.lapsed())):
            noun = "file" if n == 1 else "files"
            self.flash(
                f"{n} {noun} changed since their verdict, back to neutral",
                "state.warning",
            )

    def build_rows(self, rewrap: bool = False) -> None:
        # The diff pane shows one page at a time: a commit's message, or one
        # file. C-j and C-k walk the pages in tree order. For a new width
        # only messages and comments wrap again: a file's page without
        # comments keeps its rows.
        old_rows, old_spans = getattr(self, "rows", []), self.spans_of_files()
        self.rows: list[Row] = []
        self.pages: list[tuple[str, int]] = []
        self.spans: list[tuple[int, int]] = []
        self.file_rows: list[int] = []
        self.file_page: dict[int, int] = {}
        self.commit_page: dict[int, int] = {}
        shown = -1

        self.num_width = max(3, len(str(max_line_number(self.files))))
        if not rewrap:
            self.place_threads()
        noted_lines: dict[int, set[tuple[int, int]]] = {}
        for fi, hi, li in self.at_line:
            noted_lines.setdefault(fi, set()).add((hi, li))

        def add_page(kind: str, index: int, rows: list[Row]) -> int:
            page = len(self.pages)
            self.pages.append((kind, index))
            self.spans.append((len(self.rows), len(self.rows) + len(rows) - 1))
            for row in rows:
                row.page = page
            self.rows += rows
            return page

        def add_commits(upto: int) -> None:
            nonlocal shown
            for ci in range(shown + 1, upto + 1):
                rows = self.message_rows(ci)
                self.commit_page[ci] = add_page("commit", ci, rows)
            shown = max(shown, upto)

        for fi, f in enumerate(self.files):
            add_commits(f.commit)
            self.file_rows.append(len(self.rows))
            if rewrap and fi not in noted_lines and fi not in self.at_file:
                lo, hi = old_spans[fi]
                self.file_page[fi] = add_page(
                    "file", fi, old_rows[lo : hi + 1]
                )
                continue
            rows = [Row("file", fi), *self.file_notes(fi)]
            if f.path not in self.folded:
                rows += [Row("meta", fi, text=m) for m in f.meta]
                noted = noted_lines.get(fi, ())
                for hi, hunk in enumerate(f.hunks):
                    if hunk.header:
                        rows.append(Row("hunk", fi, hi))
                    for li in range(len(hunk.lines)):
                        rows.append(Row("line", fi, hi, li))
                        if (hi, li) in noted:
                            rows += self.line_notes(fi, hi, li)
            self.file_page[fi] = add_page("file", fi, rows)
        add_commits(len(self.commits) - 1)

    def spans_of_files(self) -> dict[int, tuple[int, int]]:
        """Each file's rows now, by the file."""
        spans = getattr(self, "spans", [])
        return {
            fi: spans[page]
            for fi, page in getattr(self, "file_page", {}).items()
        }

    def message_rows(self, ci: int) -> list[Row]:
        commit = self.commits[ci]
        width = self.wrap_width - 4 if self.wrap_width > 24 else 10**6
        texts: list[tuple[str, str]] = []
        if not commit.sha:  # some --format we don't know: show it as is
            texts = [("subject", commit.lines[0])]
            texts += [("", line) for line in commit.lines[1:]]
        else:
            head = " ".join([commit.sha, commit.author, commit.date])
            texts.append(("head", head))
            texts += [("dim", line) for line in commit.headers]
            texts.append(("", ""))
            last_para = len(commit.message)
            while last_para and commit.message[last_para - 1].strip():
                last_para -= 1
            trailers = all(
                TRAILER_RE.match(line) for line in commit.message[last_para:]
            )
            for i, line in enumerate(commit.message):
                tone = "subject" if i == 0 else ""
                if trailers and i >= last_para and last_para:
                    tone = "dim"
                texts += [(tone, part) for part in wrap(line, width)]
            if commit.extra:
                texts.append(("", ""))
                texts += [("dim", line) for line in commit.extra]
        rows = [
            Row("commit", -1, ci, li, text, tone)
            for li, (tone, text) in enumerate(texts)
        ]
        return rows + self.commit_notes(ci, len(rows))

    def rewrap(self, width: int) -> None:
        """Rebuild the message pages for a new pane width."""
        if width == self.wrap_width or not self.commits:
            self.wrap_width = width
            return
        page = self.current_page()
        lo = self.spans[page][0]
        cur, top = self.cur - lo, self.top - lo
        self.wrap_width = width
        self.build_rows(rewrap=True)
        lo, hi = self.spans[page]
        self.cur = min(lo + cur, hi)
        self.top = min(lo + top, hi)

    def poll_source(self, force: bool = False) -> None:
        """Take in what the source has read, and ask for the open file."""
        source = self.source
        if source is None:
            return
        fi = self.current_file()
        if fi is not None and self.files[fi].meta == ["loading…"]:
            source.want(fi)
        filled = source.take()
        for fi in filled:
            self.highlights.pop(fi, None)
        if filled and self.session is not None:
            self.session.forget()  # their digests are known now
        self.pending_rows = getattr(self, "pending_rows", False) or filled
        now = time.monotonic()
        if self.pending_rows and (
            force or not source.loading or now - self.rebuilt > REBUILD_EVERY
        ):
            mark = self.mark()
            top = self.top - self.span[0]
            self.build_rows()
            self.restore(mark)
            self.top = self.span[0] + top
            self.follow()
            self.rebuilt, self.pending_rows = now, False
            self.dirty = True

    def reload(self) -> None:
        self.reload_review()
        if self.source is not None:
            mark = self.mark()
            self.build_rows()
            self.restore(mark)
            self.flash("read the comments again")
            return
        if self.git_args is None:
            self.flash(
                "can't rerun a diff that came from stdin", "state.error"
            )
            return
        mark = self.mark()
        text = self.rerun()
        if text is None:
            return
        self.load(text)
        self.restore(mark)
        self.flash("reloaded")

    def refresh(self, kinds: set[str]) -> None:
        """Take in what changed on disk, as the watcher says, without a
        word: git failing or showing nothing, as midway through a rebase,
        keeps the diff from before until C-r asks out loud."""
        rerun = (
            "git" in kinds
            and self.git_args is not None
            and self.source is None
        )
        if not rerun and "review" not in kinds:
            return
        self.reload_review()
        mark = self.mark()
        if rerun:
            try:
                text = run_git(self.git_cmd, self.diff_args())
            except GitError:
                text = None
            if text is not None and text != self.text and parse_diff(text)[0]:
                self.load(text)
                self.restore(mark)
                return
        self.build_rows()
        self.restore(mark)

    def poll_watch(self) -> None:
        """Refresh for what the watcher saw, unless a prompt is open: the
        changes wait for it to close."""
        if self.watcher is not None and self.prompt is None:
            if kinds := self.watcher.take():
                self.refresh(kinds)

    def start_watch(self) -> None:
        if self.git_args is None and self.review is None:
            return  # a diff from stdin: nothing on disk to follow
        gd = git_dir()
        if gd is None:
            return
        worktree = None
        if self.git_cmd == "diff" and self.git_args is not None:
            worktree = self.root  # a diff may be against the worktree
        review_files: list[Path] = []
        version = None
        if self.review is not None:
            review_files = self.review.backend.watch_paths()
            if not review_files:
                version = self.review.backend.version
        self.watcher = Watcher(
            gd,
            git_common_dir(),
            review_files,
            worktree,
            self.term._wake,
            review_version=version,
        )
        self.watcher.start()

    def rerun(self) -> str | None:
        """git's output again, or None, with a box that says why not."""
        try:
            text = run_git(self.git_cmd, self.diff_args())
        except GitError as ex:
            self.show_alert(
                "git failed, so this is the diff from before", str(ex)
            )
            return None
        if not parse_diff(text)[0]:
            self.show_alert(
                "nothing is left to show, so this is the diff from before",
                f"git {self.git_cmd} {shlex.join(self.diff_args())}",
            )
            return None
        return text

    def show_alert(self, title: str, text: str) -> None:
        self.alert = (title, text.splitlines() or [""])
        self.help_top = 0

    def mark(self) -> tuple:
        """Where the cursor is, in terms that survive rebuilding the rows."""
        row = self.rows[self.cur]
        offset = self.cur - self.spans[row.page][0]
        if row.file < 0:
            return row.page, offset, None, None, row.note
        f = self.files[row.file]
        line = None
        if row.kind in ("line", "note") and row.hunk >= 0:
            at = f.hunks[row.hunk].lines[row.line]
            line = (at.old, at.new)
        return row.page, offset, f.path, line, row.note

    def restore(self, mark: tuple) -> None:
        page, offset, path, line, note = mark
        page = self.clamp(page, 0, len(self.pages) - 1)
        kind, index = self.pages[page]
        if path is not None and (
            kind != "file" or self.files[index].path != path
        ):
            for fi, f in enumerate(self.files):
                if f.path == path:
                    page = self.file_page[fi]
                    break
        lo, hi = self.spans[page]
        self.cur = min(lo + offset, hi)
        if line is not None:
            old, new = line
            for i in range(lo, hi + 1):
                row = self.rows[i]
                if row.kind != "line":
                    continue
                at = self.files[row.file].hunks[row.hunk].lines[row.line]
                if new is not None:
                    found = at.new is not None and at.new >= new
                else:
                    found = at.old is not None and at.old >= old
                if found:
                    self.cur = i
                    break
        if note:
            self.cur = next(
                (i for i, row in enumerate(self.rows) if row.note == note),
                self.cur,
            )
        self.set_cur(self.cur, "center")

    # context

    @property
    def unified(self) -> int:
        return FULL_CONTEXT if self.full else self.context

    def diff_args(self) -> list[str]:
        args = list(self.git_args)
        if self.unified != self.base_context:
            # Before any `--`, where it would read as a path.
            at = args.index("--") if "--" in args else len(args)
            args.insert(at, f"-U{self.unified}")
        return args

    def set_context(self, context: int, full: bool) -> None:
        context = max(0, context)
        if (context, full) == (self.context, self.full):
            return
        mark = self.mark()
        was = self.context, self.full
        self.context, self.full = context, full
        failed = 0
        if self.git_args is not None:
            text = self.rerun()
            if text is None:
                self.context, self.full = was
                return
            self.load(text)
        else:
            # From stdin there is no command to rerun, so each file is diffed
            # again from the blobs named on its index line.
            for fi, f in enumerate(self.files):
                if not self.recontext(fi, f):
                    failed += 1
            self.highlights = {}
            self.build_rows()
        self.restore(mark)
        what = "full file" if self.full else f"context {self.context}"
        if failed:
            noun = "file" if failed == 1 else "files"
            self.flash(
                f"{what}, but {failed} {noun} kept theirs: blobs not found",
                "state.warning",
            )
        else:
            self.flash(what)

    def recontext(self, fi: int, f: FileDiff) -> bool:
        if f.blobs is None or f.binary or f.status in "AD" or not f.hunks:
            return True  # nothing more to show
        cache = self.hunk_cache
        original = (f.hunks, f.added, f.deleted)
        cache.setdefault((fi, self.base_context), original)
        if (fi, self.unified) not in cache:
            proc = subprocess.run(
                [
                    "git",
                    "diff",
                    "--no-color",
                    "--no-ext-diff",
                    f"-U{self.unified}",
                    *f.blobs,
                ],
                capture_output=True,
            )
            if proc.returncode not in (0, 1):
                return False
            files, _ = parse_diff(proc.stdout.decode(errors="replace"))
            if not files:
                return False
            new = files[0]
            cache[fi, self.unified] = (new.hunks, new.added, new.deleted)
        f.hunks, f.added, f.deleted = cache[fi, self.unified]
        return True

    def highlight(self, fi: int) -> Highlight:
        """The file's colors; plain for now while a big one is colored in
        the back."""
        if fi in self.highlights:
            return self.highlights[fi]
        f = self.files[fi]
        if self.highlighter is None or file_lines(f) <= SYNC_LINES:
            self.highlights[fi] = highlight_file(f, self.root)
            return self.highlights[fi]
        self.highlighter.want([(fi, f)])
        return Highlight({}, {})

    def poll_highlights(self) -> None:
        """Take in the colors made in the back, and ask for the pages next
        to the open one, so moving there finds them colored."""
        hl = self.highlighter
        if hl is None:
            return
        for fi, f, hunks, colors in hl.take():
            if (
                fi < len(self.files)
                and self.files[fi] is f
                and f.hunks is hunks
            ):
                self.highlights[fi] = colors
                self.dirty = True
        if not self.pages:
            return
        page = self.current_page()
        near = []
        for p in (page, page + 1, page - 1, page + 2):
            if 0 <= p < len(self.pages) and self.pages[p][0] == "file":
                fi = self.pages[p][1]
                f = self.files[fi]
                if p == page and file_lines(f) <= SYNC_LINES:
                    continue  # drawing it colors it at once
                if fi not in self.highlights and f.hunks and not f.loading:
                    near.append((fi, f))
        if near:
            hl.want(near)

    def anchor(self, row: Row) -> int:
        if row.file < 0:
            return 1
        f = self.files[row.file]
        if row.kind in ("hunk", "line", "note") and f.hunks and row.hunk >= 0:
            hunk = f.hunks[row.hunk]
            return (
                hunk.new_start
                if row.kind == "hunk"
                else hunk.lines[row.line].anchor
            )
        return 1

    # geometry

    @property
    def body_h(self) -> int:
        return max(2, self.height - 1)

    @property
    def view_h(self) -> int:
        """Rows for the page, less the commit line pinned above a file."""
        return self.body_h - (1 if self.pinned_commit() is not None else 0)

    def pinned_commit(self) -> Commit | None:
        fi = self.current_file()
        if fi is None or self.files[fi].commit < 0:
            return None
        commit = self.commits[self.files[fi].commit]
        return commit if commit.sha else None

    @property
    def tree_visible(self) -> bool:
        return self.show_tree and self.width >= 50

    def tree_width(self) -> int:
        def room(depth: int, node: Node) -> int:
            n = depth * 2 + 2 + len(node.name) + (1 if node.is_dir else 0)
            if node.commit and node.rank >= 0 and self.review is not None:
                # a badge, the start of the subject, and what is left
                n += 4 + min(30, len(self.commits[node.rank].subject))
                n += len(self.commit_counts(node.rank))
            elif node.file is not None and self.review is not None:
                n += len(self.file_badge(node.file)[0])
            return n

        widest = max(
            (
                room(depth, node)
                for depth, node in walk_tree(self.tree, everything=True)
            ),
            default=10,
        )
        return max(16, min(widest + 2, self.width // 3))

    # cursor

    def clamp(self, n: int, lo: int, hi: int) -> int:
        return max(lo, min(n, hi))

    @property
    def span(self) -> tuple[int, int]:
        return self.spans[self.current_page()]

    def move(self, row: int, align: str | None = None) -> None:
        """Move the cursor without leaving the current page."""
        self.set_cur(self.clamp(row, *self.span), align)

    def set_cur(self, row: int, align: str | None = None) -> None:
        self.cur = self.clamp(row, 0, len(self.rows) - 1)
        h = self.view_h
        if align == "top":
            self.top = self.cur
        elif align == "center" or (
            align == "jump" and not self.top <= self.cur < self.top + h
        ):
            self.top = self.cur - h // 2
        self.follow()

    def follow(self) -> None:
        h = self.view_h
        if self.cur < self.top:
            self.top = self.cur
        if self.cur >= self.top + h:
            self.top = self.cur - h + 1
        lo, hi = self.span
        self.top = self.clamp(self.top, lo, max(lo, hi - h + 1))

    def scroll(self, delta: int, move_cursor: bool) -> None:
        h = self.view_h
        lo, hi = self.span
        self.top = self.clamp(self.top + delta, lo, max(lo, hi - h + 1))
        if move_cursor:
            self.cur = self.clamp(self.cur + delta, lo, hi)
        self.cur = self.clamp(self.cur, self.top, min(self.top + h - 1, hi))

    def current_page(self) -> int:
        return self.rows[self.cur].page

    def current_file(self) -> int | None:
        fi = self.rows[self.cur].file
        return fi if fi >= 0 else None

    def goto_page(self, page: int) -> None:
        page = self.clamp(page, 0, len(self.pages) - 1)
        self.set_cur(self.spans[page][0], "top")

    def goto_file(self, fi: int) -> None:
        self.goto_page(self.file_page[fi])

    def goto_dir(self, step: int) -> None:
        """Jump to the first page of the next or the previous directory,
        in tree order."""
        parent = {}
        for _, node in walk_tree(self.tree, everything=True):
            page = self.node_page(node)
            if page is not None:
                parent[page] = node.parent
        page = self.current_page()
        here = parent[page]
        if step > 0:
            while page < len(self.pages) - 1 and parent[page] is here:
                page += 1
            if parent[page] is here:
                self.flash("no more directories", "state.warning")
                return
        else:
            while page > 0 and parent[page - 1] is here:
                page -= 1
            if page == 0:
                self.flash("no more directories", "state.warning")
                return
            there = parent[page - 1]
            while page > 0 and parent[page - 1] is there:
                page -= 1
        self.goto_page(page)

    def goto_unapproved(self, step: int) -> None:
        """Jump to the next or the previous file not approved yet, round
        the end."""
        if not self.reviewing():
            return
        here = self.current_page()
        count = len(self.pages)
        for off in range(1, count + 1):
            page = (here + off * step) % count
            kind, fi = self.pages[page]
            if kind == "file" and not self.file_approved(fi):
                if (page > here) != (step > 0):
                    self.flash("search wrapped around", "state.warning")
                self.goto_page(page)
                return
        self.flash("every file is approved", "state.success")

    def goto_rejected(self, step: int) -> None:
        """Jump to the next or the previous page with changes requested,
        a file's or a commit's message page, round the end."""
        if not self.reviewing():
            return
        here = self.current_page()
        count = len(self.pages)
        for off in range(1, count + 1):
            page = (here + off * step) % count
            kind, index = self.pages[page]
            verdict = (
                self.file_verdict(index)
                if kind == "file"
                else self.verdict(index)
            )
            if verdict == "changes requested":
                if (page > here) != (step > 0):
                    self.flash("search wrapped around", "state.warning")
                self.goto_page(page)
                return
        self.flash("no changes requested", "state.success")

    # the jump list

    def jumped(self, before: tuple, jump: bool) -> None:
        """Remember before in the jump list when the cursor jumped from it:
        a jump key moved it, or it left its page."""
        if before[0] == self.current_page() and (
            not jump or self.mark() == before
        ):
            return
        del self.jumps[self.jump_at :]
        if not self.jumps or self.jumps[-1] != before:
            self.jumps.append(before)
        del self.jumps[:-MAX_JUMPS]
        self.jump_at = len(self.jumps)

    def jump_back(self, n: int) -> None:
        if self.jump_at == len(self.jumps):
            # Keep where C-o leaves from, for C-i to come back to.
            here = self.mark()
            if self.jumps and self.jumps[-1] == here:
                self.jump_at -= 1
            else:
                self.jumps.append(here)
        if self.jump_at - n < 0 or not self.jumps:
            self.jump_at = min(self.jump_at, len(self.jumps))
            self.flash("at the oldest jump", "state.warning")
            return
        self.jump_at -= n
        self.goto_mark(self.jumps[self.jump_at])

    def jump_forward(self, n: int) -> None:
        if self.jump_at + n >= len(self.jumps):
            self.flash("at the newest jump", "state.warning")
            return
        self.jump_at += n
        self.goto_mark(self.jumps[self.jump_at])

    def goto_mark(self, mark: tuple) -> None:
        self.restore(mark)
        self.set_cur(self.cur, "jump")

    def goto_next(self, kind: str, step: int) -> None:
        """Jump to the next hunk or commit header."""
        rng = (
            range(self.cur + 1, len(self.rows))
            if step > 0
            else range(self.cur - 1, -1, -1)
        )
        for i in rng:
            row = self.rows[i]
            if row.kind == kind and (kind != "commit" or row.line == 0):
                self.set_cur(i, "top" if kind == "commit" else "jump")
                return
        self.flash(f"no more {kind}s", "state.warning")

    def goto_line(self, n: int) -> None:
        fi = self.current_file()
        if fi is None:
            self.flash("not on a file", "state.error")
            return
        lo, hi = self.span
        best = lo
        for i in range(lo, hi + 1):
            row = self.rows[i]
            if row.kind != "line":
                continue
            line = self.files[fi].hunks[row.hunk].lines[row.line]
            if line.new is not None and line.new <= n:
                best = i
            if line.new is not None and line.new >= n:
                break
        self.set_cur(best, "jump")

    def toggle_fold(
        self, paths: set[str] | None = None, fold: bool | None = None
    ) -> None:
        fi = self.current_file()
        page = self.current_page()
        if paths is None:
            if fi is None:
                self.flash("only files fold", "state.error")
                return
            self.folded ^= {self.files[fi].path}
        elif fold:
            self.folded |= paths
        else:
            self.folded -= paths
        self.build_rows()
        self.set_cur(self.spans[page][0])

    # tree

    def tree_rows(self) -> list[tuple[int, Node]]:
        return list(walk_tree(self.tree))

    def node_page(self, node: Node) -> int | None:
        if node.file is not None:
            return self.file_page[node.file]
        if node.message is not None:
            return self.commit_page[node.message]
        return None

    def page_commit(self) -> int:
        """The commit the current page belongs to, -1 for none."""
        if not self.pages:
            return -1
        kind, index = self.pages[self.current_page()]
        return index if kind == "commit" else self.files[index].commit

    def fold_approved(self) -> None:
        """Fold approved commits in the tree, but the one being read, so
        the tree holds what is left to review."""
        here = self.page_commit()
        for ci in range(len(self.commits)):
            node = self.tree.children.get(f"c:{ci}")
            if node is not None and ci != here and self.approved(ci):
                node.expanded = False

    def sync_tree(self) -> None:
        self.tree_free = False
        here = self.page_commit()
        for ci in [ci for ci in self.fold_on_leave if ci != here]:
            self.fold_on_leave.discard(ci)
            node = self.tree.children.get(f"c:{ci}")
            if node is not None and self.approved(ci):
                node.expanded = False
        page = self.current_page()
        node = next(
            n
            for _, n in walk_tree(self.tree, everything=True)
            if self.node_page(n) == page
        )
        self.fold_done_dirs()
        parent = node.parent
        while parent is not None:
            if parent.commit and parent.rank in self.tree_folded:
                node = parent  # the open file is under its folded commit
            else:
                parent.expanded = True
            parent = parent.parent
        self.tree_cur = [n for _, n in self.tree_rows()].index(node)

    def fold_done_dirs(self) -> None:
        """Fold the directories whose files are all approved, or with zd
        every directory; sync_tree then opens the way to the open file."""
        for _, n in walk_tree(self.tree, everything=True):
            if n.is_dir and not n.commit:
                if self.fold_dirs or self.dir_approved(n):
                    n.expanded = False

    def dir_files(self, node: Node) -> list[int]:
        return node.files()

    def dir_approved(self, node: Node) -> bool:
        """Every file under the directory is approved, in a review."""
        return self.review is not None and all(
            map(self.file_approved, self.dir_files(node))
        )

    def dir_verdict(self, node: Node) -> str:
        """The verdict its files make together, as files_verdict."""
        if self.review is None:
            return ""
        if self.dir_approved(node):
            return "approved"
        return self.files_verdict(self.dir_files(node))

    def fold_commit(self, fold: bool) -> None:
        """Fold the current commit in the tree, or unfold it."""
        ci = self.page_commit()
        node = self.tree.children.get(f"c:{ci}")
        if node is None:
            return
        node.expanded = not fold
        if fold:
            self.tree_folded.add(ci)
        else:
            self.tree_folded.discard(ci)

    # input

    def flash(self, text: str, color: str | None = None) -> None:
        self.message = (text, Style(fg=role(color) if color else None))

    def handle(self, key: str) -> None:
        self.dirty = True
        if self.show_help or self.alert:
            self.help_key(key)
            return
        before = self.mark()
        if self.prompt is not None:
            submit = key == "enter" and self.prompt[0] in (
                "/",
                "?",
                ":",
                "file",
            )
            self.prompt_key(key)
            self.jumped(before, submit)
            return
        self.message = ("", PLAIN)

        if key.isdigit() and (self.count or key != "0") and not self.pending:
            self.count += key
            return
        if self.pending:
            key, self.pending = self.pending + key, ""
        elif key in ("g", "z", "Z", "[", "]"):
            self.pending = key  # the count waits for the rest of the key
            return
        n = int(self.count) if self.count else None
        self.count = ""

        self.common_key(key, n)
        if key not in ("C-o", "C-i", "tab"):
            self.jumped(before, key in JUMP_KEYS)
        self.sync_tree()

    def on_mouse(self, ev: Mouse) -> None:
        self.dirty = True
        before = self.mark()
        self.mouse(ev)
        self.jumped(before, False)

    def common_key(self, key: str, n: int | None) -> None:
        h = self.view_h
        lo, hi = self.span
        match key:
            case "q" | "ZZ" | "ZQ" | "C-c":
                raise Quit()
            case "j" | "down" | "C-n" | "enter":
                self.move(self.cur + (n or 1))
            case "k" | "up":
                self.move(self.cur - (n or 1))
            case "C-d":
                self.scroll(n or h // 2, True)
            case "C-u":
                self.scroll(-(n or h // 2), True)
            case "C-f" | "pgdn" | " ":
                self.scroll(max(1, h - 2) * (n or 1), True)
            case "C-b" | "pgup":
                self.scroll(-max(1, h - 2) * (n or 1), True)
            case "C-e":
                self.scroll(n or 1, False)
            case "C-y":
                self.scroll(-(n or 1), False)
            case "gg" | "home":
                self.move(lo + (n or 1) - 1, "jump")
            case "G" | "end":
                self.move(lo + n - 1 if n else hi, "jump")
            case "H":
                self.move(self.top + (n or 1) - 1)
            case "M":
                self.move(self.top + (min(h, hi - self.top + 1) - 1) // 2)
            case "L":
                self.move(min(self.top + h - 1, hi) - (n or 1) + 1)
            case "zz":
                self.set_cur(self.cur, "center")
            case "zt":
                self.set_cur(self.cur, "top")
            case "zb":
                self.top = self.cur - h + 1
                self.follow()
            case "h" | "left" | "zh":
                self.hscroll = max(0, self.hscroll - (n or 8))
            case "l" | "right" | "zl":
                self.hscroll += n or 8
            case "0":
                self.hscroll = 0
            case "$":
                self.hscroll = max(
                    0, self.widest_line() - self.diff_width() + 12
                )
            case "]d":
                for _ in range(n or 1):
                    self.goto_dir(1)
            case "[d":
                for _ in range(n or 1):
                    self.goto_dir(-1)
            case "]u":
                for _ in range(n or 1):
                    self.goto_unapproved(1)
            case "[u":
                for _ in range(n or 1):
                    self.goto_unapproved(-1)
            case "]r":
                for _ in range(n or 1):
                    self.goto_rejected(1)
            case "[r":
                for _ in range(n or 1):
                    self.goto_rejected(-1)
            case "C-o":
                self.jump_back(n or 1)
            case "C-i" | "tab":
                self.jump_forward(n or 1)
            case "zd":
                self.fold_dirs = not self.fold_dirs
                if not self.fold_dirs:
                    for _, node in walk_tree(self.tree, everything=True):
                        if node.is_dir and not node.commit:
                            node.expanded = True
            case "C-p":
                self.prompt = ("file", "")
                self.prompt_pos = self.picked = 0
            case "C-j" | "J" | "]f" | ".":
                self.goto_page(self.current_page() + (n or 1))
            case "C-k" | "K" | "[f" | ",":
                self.goto_page(self.current_page() - (n or 1))
            case "}" | "]c":
                for _ in range(n or 1):
                    self.goto_next("hunk", 1)
            case "{" | "[c":
                for _ in range(n or 1):
                    self.goto_next("hunk", -1)
            case "]]":
                for _ in range(n or 1):
                    self.goto_next("commit", 1)
            case "[[":
                for _ in range(n or 1):
                    self.goto_next("commit", -1)
            case "zc" | "zo":
                self.fold_commit(key == "zc")
            case "za":
                self.toggle_fold()
            case "zM":
                self.toggle_fold({f.path for f in self.files}, True)
            case "zR":
                self.toggle_fold(set(self.folded), False)
            case "t":
                self.show_tree = not self.show_tree
            case "/" | "?" | ":":
                self.prompt = (key, "")
                self.prompt_pos = 0
            case "n":
                self.search_next(1)
            case "N":
                self.search_next(-1)
            case "e":
                self.edit()
            case "C-r":
                self.reload()
            case "+":
                self.set_context(self.context + (n or CONTEXT_STEP), False)
            case "-":
                self.set_context(self.context - (n or CONTEXT_STEP), False)
            case "=":
                self.set_context(self.base_context, False)
            case "F":
                self.set_context(self.context, not self.full)
            case "c":
                self.start_comment()
            case "C":
                self.start_comment(whole_commit=True)
            case "x":
                self.toggle_resolve()
            case ">":
                for _ in range(n or 1):
                    self.goto_next("commit", 1)
            case "<":
                for _ in range(n or 1):
                    self.goto_next("commit", -1)
            case "M-a" | "a":
                self.toggle_approve()
            case "M-r" | "r":
                self.toggle_changes()
            case "M-A" | "A":
                self.toggle_here("approved", whole_commit=True)
            case "M-R" | "R":
                self.toggle_here("changes requested", whole_commit=True)
            case "]n":
                for _ in range(n or 1):
                    self.goto_thread(1)
            case "[n":
                for _ in range(n or 1):
                    self.goto_thread(-1)
            case "zu":
                self.toggle_hide_resolved()
            case "C-l":
                pass
            case _:
                if key not in ("esc",):
                    self.flash(
                        f"{key} does nothing - :h for help", "text.faint"
                    )

    def prompt_key(self, key: str) -> None:
        kind, text = self.prompt
        if kind == "file" and key in ("C-n", "down", "C-p", "up", "tab"):
            step = -1 if key in ("C-p", "up") else 1
            last = min(len(self.finds()), FINDER_ROWS) - 1
            self.picked = max(0, min(self.picked + step, last))
            return
        if key in ("esc", "C-c") or (key == "backspace" and not text):
            self.prompt = None
            if kind in NOTE_PROMPTS:
                self.keep_draft(text)
        elif key == "C-e" and kind in NOTE_PROMPTS:
            self.prompt = None
            self.submit_comment(self.edit_text(text) or "")
        elif edited := edit_line(text, self.prompt_pos, key):
            text, self.prompt_pos = edited
            self.prompt = (kind, text)
            self.picked = 0
            self.dirty = kind == "file"  # the finder's matches change
        elif key == "enter":
            self.prompt = None
            if kind == "file":
                found = self.finds(text)
                if found:
                    self.goto_file(found[min(self.picked, len(found) - 1)])
                    self.sync_tree()
                else:
                    self.flash(f"no file matches {text}", "state.error")
            elif kind in NOTE_PROMPTS:
                self.submit_comment(text)
            elif kind == ":":
                self.command(text.strip())
            elif text or self.search:
                self.start_search(text, 1 if kind == "/" else -1)

    def finds(self, text: str | None = None) -> list[int]:
        """The files the finder's text matches, best first."""
        if text is None:
            text = self.prompt[1]
        return rank(text, [f.path for f in self.files])

    def command(self, cmd: str) -> None:
        if cmd.isdigit():
            self.goto_line(int(cmd))
        elif cmd in ("q", "q!", "qa", "qa!", "quit", "x"):
            raise Quit()
        elif cmd in ("reset", "resetall") and self.reviewing():
            here = self.page_commit()
            units = range(len(self.commits)) if cmd == "resetall" else [here]
            n = sum(self.session.reset(ci) for ci in units)
            for ci in units:
                self.fold_on_leave.discard(ci)
                if (node := self.tree.children.get(f"c:{ci}")) is not None:
                    node.expanded = True
            noun = "verdict" if n == 1 else "verdicts"
            self.flash(f"took back {n} {noun}")
        elif cmd in ("approve", "approve-file"):
            self.approve_here(whole_commit=cmd == "approve")
        elif cmd in ("h", "help"):
            self.show_help = True
            self.help_top = 0
        elif cmd:
            self.flash(f"not a command: {cmd}", "state.error")

    def start_search(self, pattern: str, direction: int) -> None:
        if pattern:
            try:
                flags = re.I if pattern == pattern.lower() else 0
                self.search = (re.compile(pattern, flags), direction)
            except re.error as ex:
                self.flash(f"bad pattern: {ex}", "state.error")
                return
        else:
            self.search = (self.search[0], direction)
        self.search_next(1)

    def row_text(self, row: Row) -> str:
        if row.kind in ("commit", "note"):
            return row.text
        f = self.files[row.file]
        match row.kind:
            case "file":
                return f.label
            case "hunk":
                return f.hunks[row.hunk].header
            case "line":
                return f.hunks[row.hunk].lines[row.line].text
            case "meta":
                return row.text
        return ""

    def search_next(self, step: int) -> None:
        if not self.search:
            self.flash("no previous search", "state.error")
            return
        pattern, direction = self.search
        step *= direction
        count = len(self.rows)
        for off in range(1, count + 1):
            i = (self.cur + off * step) % count
            if pattern.search(self.row_text(self.rows[i])):
                wrapped = (i < self.cur) if step > 0 else (i > self.cur)
                self.set_cur(i, "jump")
                if wrapped:
                    self.flash("search wrapped around", "state.warning")
                return
        self.flash(f"pattern not found: {pattern.pattern}", "state.error")

    def edit(self) -> None:
        row = self.rows[self.cur]
        if row.file < 0:
            self.flash("not on a file", "state.error")
            return
        f = self.files[row.file]
        if f.new_path is None:
            self.flash("that file is gone", "state.error")
            return
        candidates = [Path(f.new_path)]
        if self.root is not None:
            candidates.insert(0, self.root / f.new_path)
        path = next((p for p in candidates if p.exists()), None)
        if path is None:
            self.flash(f"can't find {f.new_path}", "state.error")
            return
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
        self.term.suspend()
        try:
            subprocess.run(
                [*shlex.split(editor), f"+{self.anchor(row)}", str(path)],
                stdin=self.term.fd,
                stdout=self.term.fd,
                stderr=self.term.fd,
            )
        finally:
            self.term.resume()
        if self.git_args is not None:
            self.reload()

    def run(self) -> None:
        with Terminal() as self.term:
            if not self.message[0]:
                self.flash(":help for the keys", "text.faint")
            if self.source is not None:
                self.source.start(self.files, self.term._wake)
            self.start_watch()
            self.highlighter = Highlighter(self.root, self.term._wake)
            try:
                self.loop()
            finally:
                self.highlighter.stop()
                if self.watcher is not None:
                    self.watcher.stop()

    def mark_seen(self) -> None:
        """Marks the others' comments just drawn on screen as seen, once
        each: an agent's reply counts as read only when it was shown."""
        shown, self.on_screen = self.on_screen, set()
        if self.review is None:
            return
        fresh = [
            cid
            for cid in sorted(shown)
            if (c := self.review.comments.get(cid))
            and c.get("author") != "me"
            and not c.get("seen")
        ]
        if fresh:
            stamp = now_iso()
            for cid in fresh:
                self.review.update(cid, seen=stamp)

    def loop(self) -> None:
        drawn = 0.0
        while True:
            self.poll_source()
            self.poll_watch()
            self.poll_highlights()
            # A held key draws now and then, not once per repeat.
            now = time.monotonic()
            if not self.term.pending() or now - drawn > DRAW_EVERY:
                self.draw()
                drawn = now
                try:
                    self.mark_seen()
                except StoreError as ex:
                    self.show_alert("the review store failed", str(ex))
            key = self.term.read_key()
            if key is None:
                self.dirty = True  # a resize, or the source or watcher woke us
                continue
            try:
                if isinstance(key, Mouse):
                    self.on_mouse(key)
                else:
                    self.handle(key)
            except Quit:
                return
            except StoreError as ex:
                self.show_alert("the review store failed", str(ex))
