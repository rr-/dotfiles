"""Notice when what the viewer shows changes on disk.

A Watcher follows the files a diff or a review is made of: HEAD, the
index, the refs, the review files (review.jsonl, or those a review store
names) and, for a diff against the worktree, the worktree's tracked
directories. A review store with no files to watch is polled for its
version instead. It uses inotify where there is one,
and polls besides, comparing each file's inode, size and mtime, which
also catches a file saved by renaming a new one over it. What changed
comes out as kinds, "git" for anything that can change git's output and
"review" for the review's records, once things have been quiet for a moment.
"""

import ctypes
import ctypes.util
import os
import select
import struct
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

POLL_EVERY = 2.0  # seconds between polls
SETTLE = 0.2  # quiet this long before a burst of changes counts
MAX_POLLED = 20_000  # worktree files polled when inotify is missing

IN_MODIFY = 0x2
IN_ATTRIB = 0x4
IN_CLOSE_WRITE = 0x8
IN_MOVED_FROM = 0x40
IN_MOVED_TO = 0x80
IN_CREATE = 0x100
IN_DELETE = 0x200
IN_DELETE_SELF = 0x400
IN_MOVE_SELF = 0x800
IN_Q_OVERFLOW = 0x4000
IN_IGNORED = 0x8000
IN_ISDIR = 0x40000000
IN_NONBLOCK = 0o4000
IN_CLOEXEC = 0o2000000
MASK = (
    IN_MODIFY
    | IN_ATTRIB
    | IN_CLOSE_WRITE
    | IN_MOVED_FROM
    | IN_MOVED_TO
    | IN_CREATE
    | IN_DELETE
    | IN_DELETE_SELF
    | IN_MOVE_SELF
)
EVENT = struct.Struct("iIII")

GIT_FILES = ("HEAD", "index", "packed-refs")
# Editors' scratch files: a swap file changes with every key.
SCRATCH = (".swp", ".swx", ".swo", "~", ".tmp")


class Inotify:
    def __init__(self) -> None:
        name = ctypes.util.find_library("c")
        if name is None:
            raise OSError("no libc")
        self.libc = ctypes.CDLL(name, use_errno=True)
        self.fd = self.libc.inotify_init1(IN_NONBLOCK | IN_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify_init1")

    def add(self, path: Path) -> int:
        wd = self.libc.inotify_add_watch(self.fd, os.fsencode(path), MASK)
        if wd < 0:
            raise OSError(ctypes.get_errno(), f"inotify_add_watch {path}")
        return wd

    def read(self) -> list[tuple[int, int, str]]:
        try:
            data = os.read(self.fd, 64 * 1024)
        except BlockingIOError:
            return []
        events = []
        at = 0
        while at + EVENT.size <= len(data):
            wd, mask, _, size = EVENT.unpack_from(data, at)
            at += EVENT.size
            name = data[at : at + size].rstrip(b"\0")
            at += size
            events.append((wd, mask, os.fsdecode(name)))
        return events

    def close(self) -> None:
        os.close(self.fd)


def tracked_dirs(root: Path) -> set[Path]:
    """The worktree's directories that hold a tracked file."""
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], capture_output=True
    )
    found: set[str] = set()
    for name in proc.stdout.split(b"\0"):
        d = os.path.dirname(os.fsdecode(name))
        while d and d not in found:
            found.add(d)
            d = os.path.dirname(d)
    return {root, *(root / d for d in found)}


def stat_key(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_ino, st.st_size, st.st_mtime_ns


class Watcher:
    def __init__(
        self,
        git_dir: Path,
        common_dir: Path,
        review_files: Path | list[Path] | None,
        worktree: Path | None,
        wake: Callable[[], None],
        poll_every: float = POLL_EVERY,
        use_inotify: bool = True,
        review_version: Callable[[], str | None] | None = None,
    ) -> None:
        self.git_dir = git_dir
        self.common_dir = common_dir
        if isinstance(review_files, Path):
            review_files = [review_files]
        self.review_files = [Path(p) for p in review_files or []]
        self.review_version = review_version
        self.last_version = self.version()
        self.worktree = worktree
        self.wake = wake
        self.poll_every = poll_every
        self.lock = threading.Lock()
        self.ready: set[str] = set()
        self.stopped = threading.Event()
        # stop() writes here, so that a select on inotify ends at once
        # instead of at its timeout, and quitting does not wait on it.
        self.wake_r, self.wake_w = os.pipe()
        self.thread: threading.Thread | None = None
        # What each watch is on, and the kind a change there is.
        self.watches: dict[int, tuple[Path, str]] = {}
        self.inotify: Inotify | None = None
        self.watch_worktree = False  # every worktree directory is watched
        if use_inotify:
            try:
                self.inotify = Inotify()
            except OSError:
                self.inotify = None
        self.setup()
        self.seen = self.snapshot()

    # watches

    def setup(self) -> None:
        if self.inotify is None:
            return
        try:
            for d in {self.git_dir, self.common_dir}:
                self.add(d, "meta")
            refs = self.common_dir / "refs"
            for d, _, _ in os.walk(refs):
                self.add(Path(d), "refs")
            for d in {p.parent for p in self.review_files}:
                if d not in (self.git_dir, self.common_dir):
                    self.add(d, "meta")
        except OSError:
            # Out of watches, or a file system without inotify: poll.
            self.inotify.close()
            self.inotify = None
            self.watches.clear()
            return
        if self.worktree is not None:
            try:
                for d in tracked_dirs(self.worktree):
                    self.add(d, "tree")
                self.watch_worktree = True
            except OSError:
                pass  # the worktree is polled instead

    def add(self, path: Path, kind: str) -> None:
        if self.inotify is not None:
            self.watches[self.inotify.add(path)] = (path, kind)

    def kind_of(self, wd: int, mask: int, name: str) -> str | None:
        """The kind of change an event is, or None to let it pass."""
        if mask & IN_Q_OVERFLOW:
            return "all"
        if wd not in self.watches:
            return None
        where, kind = self.watches[wd]
        if mask & IN_IGNORED:
            del self.watches[wd]
            return None
        if name.endswith(".lock"):
            return None  # git's work in progress; the rename after counts
        if kind == "meta":
            if where / name in self.review_files:
                return "review"
            return "git" if name in GIT_FILES else None
        if kind == "refs":
            if mask & IN_ISDIR and mask & (IN_CREATE | IN_MOVED_TO):
                self.try_add(where / name, "refs")
            return "git"
        # the worktree
        if name == ".git" or name.endswith(SCRATCH) or name == "4913":
            return None
        if mask & IN_ISDIR and mask & (IN_CREATE | IN_MOVED_TO):
            if not self.ignored(where / name):
                self.try_add(where / name, "tree")
        return "git"

    def try_add(self, path: Path, kind: str) -> None:
        try:
            self.add(path, kind)
        except OSError:
            pass

    def ignored(self, path: Path) -> bool:
        return (
            subprocess.run(
                ["git", "-C", str(self.worktree), "check-ignore", "-q", path],
                capture_output=True,
            ).returncode
            == 0
        )

    # polling

    def polled_files(self) -> dict[str, list[Path]]:
        files: dict[str, list[Path]] = {
            "git": [self.git_dir / n for n in ("HEAD", "index")]
            + [self.common_dir / "packed-refs"]
        }
        for d, _, names in os.walk(self.common_dir / "refs"):
            files["git"].extend(Path(d) / n for n in names)
        if self.review_files:
            files["review"] = list(self.review_files)
        if self.worktree is not None and not self.watch_worktree:
            proc = subprocess.run(
                ["git", "-C", str(self.worktree), "ls-files", "-z"],
                capture_output=True,
            )
            names = [n for n in proc.stdout.split(b"\0") if n][:MAX_POLLED]
            files["git"].extend(self.worktree / os.fsdecode(n) for n in names)
        return files

    def snapshot(self) -> dict[str, dict[Path, tuple | None]]:
        return {
            kind: {p: stat_key(p) for p in paths}
            for kind, paths in self.polled_files().items()
        }

    def poll(self) -> set[str]:
        now = self.snapshot()
        changed = {k for k in now if now[k] != self.seen.get(k)}
        self.seen = now
        if self.review_version is not None:
            version = self.version()
            if version != self.last_version:
                self.last_version = version
                changed.add("review")
        return changed

    def version(self) -> str | None:
        """The review store's version, None when it has none or fails."""
        if self.review_version is None:
            return None
        try:
            return self.review_version()
        except Exception:
            return None  # a store that fails now and then is no change

    # the thread

    def start(self) -> None:
        self.thread = threading.Thread(target=self.watch, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stopped.set()
        os.write(self.wake_w, b"x")
        if self.thread is not None:
            self.thread.join(timeout=1)
        if self.inotify is not None:
            self.inotify.close()
            self.inotify = None
        if self.thread is None or not self.thread.is_alive():
            # A thread still in a slow version poll keeps the pipe.
            os.close(self.wake_r)
            os.close(self.wake_w)

    def watch(self) -> None:
        pending: set[str] = set()
        first = last_poll = time.monotonic()
        while not self.stopped.is_set():
            timeout = SETTLE if pending else self.poll_every
            stirred, got = self.wait(timeout)
            now = time.monotonic()
            was_quiet = not pending
            pending |= got
            if now - last_poll >= self.poll_every:
                pending |= self.poll()
                last_poll = now
            if was_quiet and pending:
                first = now
            # A steady stream of changes, a build say, still shows now
            # and then.
            if pending and (not stirred or now - first > self.poll_every):
                if "all" in pending:
                    pending = {"git", "review"}
                if self.inotify is not None:
                    self.seen = self.snapshot()  # or the poll tells again
                with self.lock:
                    self.ready |= pending
                pending = set()
                self.wake()

    def wait(self, timeout: float) -> tuple[bool, set[str]]:
        """Whether anything stirred within timeout, even what is let
        pass as a lock file is, and the kinds of the changes."""
        if self.inotify is None:
            self.stopped.wait(timeout)
            return False, set()
        fds = [self.inotify.fd, self.wake_r]
        ready, _, _ = select.select(fds, [], [], timeout)
        if self.inotify.fd not in ready:
            return False, set()
        events = self.inotify.read()
        kinds = set()
        for wd, mask, name in events:
            if (kind := self.kind_of(wd, mask, name)) is not None:
                kinds.add(kind)
        return bool(events), kinds

    def take(self) -> set[str]:
        """What changed since the last take."""
        with self.lock:
            ready, self.ready = self.ready, set()
        return ready
