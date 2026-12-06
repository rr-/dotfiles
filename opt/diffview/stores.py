"""Where the review's records are kept: review.jsonl, or behind a command.

By default the records go to review.jsonl in the repository's common .git
directory. To keep them elsewhere, name a command that keeps them:

    git config review.store "<command>"     (or git -c review.store=...)
    GIT_REVIEW_STORE="<command>"            (wins over the config; empty
                                             means review.jsonl)

The command runs through sh with two arguments added, the operation and
a context, a JSON object saying where the review is:

    <command> <op> '{"git_dir": "/abs/repo/.git", "worktree": "/abs/repo",
                     "branch": "topic"}'

`branch` is the branch new threads are about, or null (a tree review).
The working directory is the repository's. The records are the lines of
review.jsonl exactly, so a store is that file behind a command:

    load     print every record, one JSON object per line, in the order
             they were appended (or any order that replays the same way:
             a record with an id seen before updates it, and the last
             approval per title and path wins)
    append   read one record, a JSON object on one line, from stdin, and
             keep it
    version  print a short string that changes whenever load's output
             would; the viewer polls it to reload while it runs
    drop     read {"ids": [...], "titles": [...]} from stdin and forget
             the comments with those ids and the approvals of those
             commit titles (git review prune, for commits that landed)
    watch    optional: print paths, one per line, that change whenever
             the records do; the viewer watches those in place of
             polling version. Print nothing, or fail, to be polled.
    open     optional: read {"pid": ..., "range": "base..branch"} from
             stdin; git review <range> started on it (git review branch,
             tree and the plain viewer never open)
    close    optional: read what the review left when it quit, from
             stdin: {"pid", "range", "branch", "covered", "commits":
             [{"sha", "title", "verdict", "open"}, ...]}, as git review
             list --json prints it, verdict by git review's own rule.
             A store that fails open or close is still a store.

An exit status other than 0 is a failure; what the command printed on
stderr is shown. Records it does not understand it keeps as they are.
"""

import json
import os
import subprocess
from pathlib import Path
from typing import Protocol

REVIEW_FILE = "review.jsonl"
STORE_ENV = "GIT_REVIEW_STORE"


class StoreError(Exception):
    pass


class Backend(Protocol):
    path: Path | None  # the file itself, for a file store
    where: str  # what messages name it by

    def lines(self) -> list[str]: ...
    def append(self, rec: dict) -> None: ...
    def version(self) -> str | None: ...
    def drop(
        self, ids: set[str], titles: set[str], seen: str | None
    ) -> bool: ...
    def watch_paths(self) -> list[Path]: ...
    def open(self, info: dict) -> None: ...
    def close(self, info: dict) -> None: ...


def file_version(path: Path) -> str | None:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return f"{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"


class JsonlBackend:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.where = str(path)

    def lines(self) -> list[str]:
        try:
            return self.path.read_text().splitlines()
        except FileNotFoundError:
            return []

    def append(self, rec: dict) -> None:
        with self.path.open("a") as handle:
            handle.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def version(self) -> str | None:
        return file_version(self.path)

    def watch_paths(self) -> list[Path]:
        return [self.path]

    def open(self, info: dict) -> None:
        pass  # a file has nobody to tell

    def close(self, info: dict) -> None:
        pass

    def drop(self, ids: set[str], titles: set[str], seen: str | None) -> bool:
        """Writes the file anew without them and renames it over the old
        one, unless it changed since seen: then says so."""
        if seen is None:
            return True  # no file, nothing to drop
        kept = []
        for line in self.lines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                kept.append(line)  # not ours to judge
                continue
            if not isinstance(rec, dict):
                kept.append(line)
            elif rec.get("type") == "approval":
                if rec.get("commit_title") not in titles:
                    kept.append(line)
            elif str(rec.get("id")) not in ids:
                kept.append(line)
        tmp = self.path.with_name(self.path.name + ".prune")
        tmp.write_text("".join(line + "\n" for line in kept))
        if self.version() == seen:
            os.replace(tmp, self.path)
            return True
        tmp.unlink(missing_ok=True)
        return False


class CommandBackend:
    def __init__(self, command: str, context: dict) -> None:
        self.command = command
        self.context = context
        self.path = None
        self.where = f"the review store `{command}`"

    def run(self, op: str, stdin: str | None = None) -> str:
        try:
            proc = subprocess.run(
                [
                    "sh",
                    "-c",
                    self.command + ' "$@"',
                    "git-review-store",
                    op,
                    json.dumps(self.context, ensure_ascii=False),
                ],
                input=stdin,
                capture_output=True,
                text=True,
            )
        except OSError as ex:
            raise StoreError(f"review store {op}: {ex}") from ex
        if proc.returncode:
            said = proc.stderr.strip() or f"exit status {proc.returncode}"
            raise StoreError(f"review store {op} failed: {said}")
        return proc.stdout

    def lines(self) -> list[str]:
        return self.run("load").splitlines()

    def append(self, rec: dict) -> None:
        self.run("append", json.dumps(rec, ensure_ascii=False) + "\n")

    def version(self) -> str | None:
        return self.run("version").strip()

    def watch_paths(self) -> list[Path]:
        try:
            out = self.run("watch")
        except StoreError:
            return []
        return [Path(line) for line in out.splitlines() if line.strip()]

    def open(self, info: dict) -> None:
        self.run("open", json.dumps(info, ensure_ascii=False))

    def close(self, info: dict) -> None:
        self.run("close", json.dumps(info, ensure_ascii=False))

    def drop(self, ids: set[str], titles: set[str], seen: str | None) -> bool:
        body = {"ids": sorted(ids), "titles": sorted(titles)}
        self.run("drop", json.dumps(body, ensure_ascii=False))
        return True


def store_command() -> str:
    """The command the review store is, or "" for review.jsonl."""
    if (env := os.environ.get(STORE_ENV)) is not None:
        return env.strip()
    proc = subprocess.run(
        ["git", "config", "--get", "review.store"],
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def toplevel() -> str | None:
    proc = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True
    )
    return proc.stdout.strip() or None if proc.returncode == 0 else None


def open_backend(common_dir: Path, branch: str | None) -> Backend:
    """The store configuration selects, for the repository at common_dir."""
    if command := store_command():
        context = {
            "git_dir": str(common_dir),
            "worktree": toplevel(),
            "branch": branch,
        }
        return CommandBackend(command, context)
    return JsonlBackend(common_dir / REVIEW_FILE)
