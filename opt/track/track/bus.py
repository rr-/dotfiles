"""The hook between the agents' harnesses and track: when an agent acts
on a forge, track hears it at once, without the agent having to say so.

Claude Code and Codex both run bin/track-bus-hook after a tool call
(PostToolUse), with the call as JSON on stdin; the two harnesses send the
same shape (tool_name, tool_input, tool_response, cwd).

When the call acted on a forge (gh pr close, gh stack merge, glab mr
merge, git push, a GitLab, GitHub or Linear MCP tool that writes, also
after a `cd` into the repository), the hook starts a
detached `track react` naming the pull requests, merge requests and
issues it touched, and returns at once. react fetches each one again, so
NOW shows the change within seconds instead of at the next sync.

The same hook brings the session its unread news (track inbox) as
additional context, and marks it active so its waiter stops; at most
every 30 s it also notes what the call was, for the live view's strip.

The hook part imports only the standard library; nothing here may block
or fail the tool call.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

URL = re.compile(
    r"https?://(?:github\.com/[\w.-]+/[\w.-]+/pull/\d+"
    r"|[\w.-]+/[\w./-]+?/-/merge_requests/\d+"
    r"|linear\.app/[\w-]+/issue/[A-Z][A-Z0-9]*-\d+)"
)
ISSUE = re.compile(r"\b[A-Z][A-Z0-9]{1,9}-\d+\b")
GH = re.compile(
    r"\bgh\s+pr\s+(close|merge|create|ready|reopen|edit|review|comment)\b([^;&|\n]*)"
)
GH_STACK = re.compile(
    r"\bgh\s+stack\s+(merge|submit|link|push|sync|unstack)\b([^;&|\n]*)"
)
# A pull request number in gh stack's answer ("Merged #96, #97 into main"),
# but not the stack's own number ("stack #100").
PR_NUMBER = re.compile(r"(?<![\w/#])(?<!stack )#(\d+)\b")
CD = re.compile(r"(?:^|[;&|]\s*|\n\s*)cd\s+([^\s;&|]+)")
GLAB = re.compile(
    r"\bglab\s+mr\s+(close|merge|create|update|approve|revoke|note|reopen)\b"
    r"([^;&|\n]*)"
)
PUSH = re.compile(r"\bgit\s+(?:-C\s+(\S+)\s+)?push\b([^;&|\n]*)")
FORGES = re.compile(r"gitlab|github|linear", re.I)
WRITES = re.compile(
    r"create|update|merge|close|approve|comment|edit|reply|resolve|add|delete"
    r"|set|post|push|assign|label|reopen|move|save",
    re.I,
)
SHELLS = ("Bash", "shell", "exec_command", "local_shell")
DB_TIMEOUT_MS = 200  # a hook never waits longer on the database
PUSH_DELAY = 5.0  # seconds react waits after a push for the forge to catch up


# What a tool call touched


def git(cwd: str, *args: str) -> str:
    try:
        return subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=2
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def web_base(remote: str) -> str:
    """https://host/path of a git remote URL, without .git."""
    remote = remote.strip()
    if match := re.match(r"^[\w.-]+@([\w.-]+):(.+)$", remote):
        host, path = match.groups()
    elif match := re.match(
        r"^(?:https?|ssh)://(?:[^@/]+@)?([\w.-]+)(?::\d+)?/(.+)$", remote
    ):
        host, path = match.groups()
    else:
        return ""
    return f"https://{host}/{path.removesuffix('/').removesuffix('.git')}"


def numbered(kind: str, args: str, cwd: str) -> tuple[list[str], list[str]]:
    """(urls, branches) a gh pr or glab mr call names: a number or URL, or
    with neither the current branch."""
    try:
        words = shlex.split(args)
    except ValueError:
        words = args.split()
    repo = ""
    for flag in ("-R", "--repo"):
        if flag in words[:-1]:
            repo = words[words.index(flag) + 1]
    urls = [w for w in words if URL.fullmatch(w)]
    if urls:
        return urls, []
    number = next((w.lstrip("#!") for w in words if w.lstrip("#!").isdigit()), "")
    if repo and kind == "gh":
        base = f"https://github.com/{repo}"
    elif repo:
        base = web_base(repo) if "://" in repo or "@" in repo else ""
    else:
        base = web_base(git(cwd, "remote", "get-url", "origin"))
    if number and base:
        path = "pull" if kind == "gh" else "-/merge_requests"
        return [f"{base}/{path}/{number}"], []
    if not number:
        branch = git(cwd, "branch", "--show-current")
        return [], [branch] if branch else []
    return [], []


def run_dir(command: str, at: int, cwd: str) -> str:
    """The directory the command at offset at runs in: that of the last
    `cd DIR` before it, when DIR exists, else cwd."""
    where = cwd
    for match in CD.finditer(command[:at]):
        path = Path(os.path.expanduser(match.group(1)))
        path = path if path.is_absolute() else Path(where) / path
        if path.is_dir():
            where = str(path)
    return where


def stacked(args: str, said: str, cwd: str) -> list[str]:
    """The pull requests a gh stack call touched: the URLs in its answer,
    and the numbers in its arguments and answer on cwd's GitHub origin."""
    keys = URL.findall(said)
    base = web_base(git(cwd, "remote", "get-url", "origin"))
    if base.startswith("https://github.com/"):
        try:
            words = shlex.split(args)
        except ValueError:
            words = args.split()
        numbers = [w.lstrip("#") for w in words if w.lstrip("#").isdigit()]
        numbers += PR_NUMBER.findall(said)
        keys += [f"{base}/pull/{number}" for number in numbers]
    return keys


def verb(tool: str) -> str:
    """The first word of an MCP tool's own name: mcp__gitlab__create_note
    → create, so get_merge_request reads and merge_merge_request writes."""
    name = re.split(r"__|\.", tool)[-1]
    return re.split(r"[_\-]|(?<=[a-z])(?=[A-Z])", name)[0]


def shell_command(given: Any) -> str:
    """The command line of a shell tool's input: a string, or an argv."""
    command = given.get("command") if isinstance(given, dict) else given
    if isinstance(command, list):
        return shlex.join(str(word) for word in command)
    return str(command or "")


def touched(payload: dict[str, Any]) -> tuple[list[str], list[str], str]:
    """(urls and keys, branches pushed or acted on, their repository's
    directory) a tool call acted on; nothing when it only read."""
    tool = str(payload.get("tool_name") or "")
    given = payload.get("tool_input") or {}
    response = payload.get("tool_response") or ""
    said = json.dumps(response, ensure_ascii=False)
    if isinstance(response, dict):
        text = "\n".join(str(value) for value in response.values())
    else:
        text = str(response)
    cwd = str(payload.get("cwd") or os.getcwd())
    keys: list[str] = []
    branches: list[str] = []
    where = cwd
    if tool in SHELLS:
        command = shell_command(given)
        for kind, pattern in (("gh", GH), ("glab", GLAB)):
            for match in pattern.finditer(command):
                here = run_dir(command, match.start(), cwd)
                found, named = numbered(kind, match.group(2), here)
                keys += found
                branches += named
                if named:
                    where = here
                if match.group(1) == "create":
                    keys += URL.findall(said)
        for match in GH_STACK.finditer(command):
            here = run_dir(command, match.start(), cwd)
            keys += stacked(match.group(2), text, here)
        for match in PUSH.finditer(command):
            where = match.group(1) or run_dir(command, match.start(), cwd)
            branch = git(where, "branch", "--show-current")
            if branch:
                branches.append(branch)
    elif FORGES.search(tool) and WRITES.fullmatch(verb(tool)):
        asked = json.dumps(given, ensure_ascii=False)
        keys += URL.findall(asked) + URL.findall(said)
        if re.search("linear", tool, re.I):
            keys += ISSUE.findall(asked)
    return list(dict.fromkeys(keys)), list(dict.fromkeys(branches)), where


def track_home() -> Path:
    return Path(os.environ.get("TRACK_HOME", Path.home() / ".config/track"))


def log(line: str) -> None:
    with contextlib.suppress(OSError):
        path = track_home() / "sync.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as out:
            out.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {line}\n")


def spawn_react(keys: list[str], branches: list[str], where: str) -> None:
    root = Path(__file__).resolve().parents[1]
    args = [str(root / "bin" / "track"), "react"]
    for key in keys:
        args += ["--key", key]
    if branches:
        args += ["--repo", where] + [a for b in branches for a in ("--branch", b)]
    path = track_home() / "sync.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as out:
        subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
            start_new_session=True,
            close_fds=True,
        )


def main() -> None:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return
    if not isinstance(payload, dict):
        return
    try:
        keys, branches, where = touched(payload)
        if keys or branches:
            spawn_react(keys, branches, where)
    except Exception as error:  # never fail the tool call
        log(f"bus: {type(error).__name__}: {error}")
    try:
        if said := news(payload):
            print(said)
    except Exception as error:
        log(f"bus news: {type(error).__name__}: {error}")


def news(payload: dict[str, Any], db: Path | None = None) -> str:
    """The session's unread news as PostToolUse context, or "": the inbox's
    one delivery path, behind its newest-event gate. The call also marks
    the session active, which stops its waiter. A busy database or a
    delivery under way skips the news; the next call brings it."""
    from . import inbox, sessions
    from .store import Store

    session = str(payload.get("session_id") or "")
    try:
        seen = inbox.session_file(session)
    except ValueError:
        return ""
    store = Store(db)
    try:
        store.set_busy_timeout(DB_TIMEOUT_MS)
        with inbox.delivery_lock(session, wait=False) as held:
            if not held:
                return ""
            doing = sessions.doing_of(payload) if sessions.due(session) else ""
            row = sessions.register(store, payload, full=False, doing=doing)
            if doing:
                sessions.moved(session)
            if row is not None:
                acted_on(store, row, payload)
            if row is None or not seen.exists():
                return ""
            lines, text = inbox.delivery(store, row, seen, inbox.NEWS)
    finally:
        store.close()
    if not lines:
        return ""
    return inbox.output("PostToolUse", text)


# The track tools whose call on a ticket makes the session its holder.
# Reading a ticket (track_show) holds nothing.
HOLDING_TOOLS = frozenset(
    {
        "track_handoff",
        "track_set",
        "track_note",
        "track_update",
        "track_split",
        "track_decision_ask",
        "track_item_note",
    }
)


def acted_on(store: Any, row: Any, payload: dict[str, Any]) -> None:
    """Records that the session holds a ticket it acted on through track,
    and the ticket of its own branch (sessions.py, rule 4)."""
    from . import sessions

    tool_name = str(payload.get("tool_name") or "")
    if row["item"] is not None and not tool_name.endswith("track_release"):
        item = store.item(row["item"])
        if item is not None and item["kind"] == "ticket":
            sessions.take(store, row["id"], item["project"], item["slug"])
    tool = str(payload.get("tool_name") or "").rsplit("__", 1)[-1]
    given = payload.get("tool_input") or {}
    if not isinstance(given, dict):
        return
    if tool == "track_release":
        sessions.release(
            store,
            row["id"],
            str(given.get("project") or ""),
            str(given.get("id") or ""),
        )
        return
    if tool not in HOLDING_TOOLS:
        return
    slug = str(given.get("id") or "")
    if not slug:
        return
    project = str(given.get("project") or "")
    if not project:
        names = sorted(sessions.scope_of(store, row).projects)
        project = next(
            (name for name in names if store.items.has_ticket(name, slug)),
            "",
        )
    sessions.take(store, row["id"], project, slug)


# The track side: react


@contextlib.contextmanager
def react_lock() -> Iterator[None]:
    """One react at a time; a second waits for the first. Never the sync
    lock: a running sync must not delay a refetch."""
    path = track_home() / "react.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def react(
    keys: list[str],
    repo: str = "",
    branches: list[str] | None = None,
    delay: float = PUSH_DELAY,
    store: Any = None,
    cfg: Any = None,
    factory: Any = None,
    spawn: Any = None,
    fetched: list[str] | None = None,
) -> list[str]:
    """Fetches again what a tool call touched; says what happened, a line
    each. A branch names the open change requests from it in repo's
    forges. A key no connector owns starts a sync, unless one ran
    recently. track react then watches those that are merging or whose
    pipeline runs (watch_merges); fetched gets the keys it refetched."""
    from . import config, messages, sync
    from . import remote as rem
    from .model import TrackError
    from .store import Store

    keys = list(keys)
    own = store is None
    store = Store(actor="react") if own else store
    cfg = config.load() if cfg is None else cfg
    try:
        if branches:
            time.sleep(delay)
            forges = messages.git_remotes(repo) if repo else set()
            for row in rem.rows(store):
                remote = rem.remote_of(row)
                if (
                    row["kind"] == "mr"
                    and row["state"] in ("open", "draft")
                    and remote.get("source_branch") in branches
                    and any(
                        messages.same_repo(
                            mine, messages.forge_repo(str(remote.get("url") or ""))
                        )
                        for mine in forges
                    )
                ):
                    keys.append(row["ext_key"])
        said = []
        unowned = False
        fetched_any = False
        with react_lock():
            for key in dict.fromkeys(keys):
                try:
                    sync.connector_for(store, cfg, key)
                except TrackError:
                    unowned = True
                    continue
                try:
                    done = sync.refresh(store, cfg, key, factory=factory)
                    said.append(f"react: {done['key']} {done['what']}")
                    fetched_any = True
                    if fetched is not None:
                        fetched.append(done["key"])
                except TrackError as error:
                    said.append(f"react: {error}")
        if fetched_any:
            said += land(store)
        if own:
            from . import reviews

            try:
                said += [f"react: {line}" for line in reviews.reap(store)]
            except Exception as error:  # a dead review waits for the next sync
                said.append(f"react: reap: {error}")
        if unowned:
            started = sync.kick(store, cfg, force=False, spawn=spawn)
            said.append(f"react: unknown keys, sync {json.dumps(started)}")
        if branches and not keys:
            said.append(f"react: no open change request from {', '.join(branches)}")
        return said
    finally:
        if own:
            store.close()


WATCH_EVERY = 20.0  # seconds between refetches of a watched change request
WATCH_FOR = 30 * 60.0  # then the next sync takes over


def in_flight(store: Any, key: str) -> bool:
    """Whether a change request is merging or its pipeline runs."""
    from . import remote as rem
    from . import state

    row = store.items.mr_by_key(key)
    if row is None or row["state"] not in ("open", "draft"):
        return False
    remote = rem.remote_of(row)
    return bool(remote.get("merge_queued")) or remote.get("pipeline") in (
        state.IN_FLIGHT
    )


def land(store: Any) -> list[str]:
    """Marks done the local tickets whose work just landed, at once rather
    than at the next full sync; says which, a line each."""
    from . import remote as rem

    try:
        return [f"react: landed {key}" for key in rem.landed(store)]
    except Exception as error:  # the next sync tries again
        return [f"react: landed: {error}"]


def watch_merges(
    store: Any,
    cfg: Any,
    keys: list[str],
    factory: Any = None,
    every: float = WATCH_EVERY,
    limit: float = WATCH_FOR,
    sleep: Any = time.sleep,
    clock: Any = time.monotonic,
    say: Any = None,
) -> list[str]:
    """Refetches each change request that is merging or whose pipeline runs,
    every few seconds until it settles or the limit passes, so a merge
    shows without anyone at a keyboard. One watcher per change request: a
    lock file per key; a key another watcher holds is left to it."""
    import hashlib

    from . import sync
    from .model import TrackError

    held: dict[str, Any] = {}
    said: list[str] = []
    try:
        for key in keys:
            if not in_flight(store, key):
                continue
            name = hashlib.sha1(key.encode()).hexdigest()[:16]
            path = track_home() / "watch" / f"{name}.lock"
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(path, "a")
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                handle.close()
                continue
            held[key] = handle
        start = clock()
        watching = list(held)
        while watching and clock() - start < limit:
            sleep(every)
            for key in list(watching):
                try:
                    with react_lock():
                        done = sync.refresh(store, cfg, key, factory=factory)
                except TrackError as error:
                    line = f"react: watch {key}: {error}"
                    watching.remove(key)
                else:
                    if done["what"] == "same":
                        continue
                    line = f"react: watch {done['key']} {done['what']}"
                    if not in_flight(store, key):
                        watching.remove(key)
                for told in [line, *land(store)]:
                    said.append(told)
                    if say is not None:
                        say(told)
        return said
    finally:
        for handle in held.values():
            fcntl.flock(handle, fcntl.LOCK_UN)
            handle.close()
