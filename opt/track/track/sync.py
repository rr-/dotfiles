"""Background sync: one detached process at a time, never waited on.

kick() starts `track sync --run` detached and returns at once; the live
view, the MCP server and --here call it, and a lockfile keeps it to one
process. Without force it waits MIN_AGE after the last sync, and
STARTUP_AGE when a view or session is just starting. A sync runs each connector in turn, in isolation: one whose token
expired records its error in sync_state and the rest go on. Each connector
fetches incrementally from its cursor, and each item lands in its own
small transaction, so readers see rows as they come.

After the fetch, open items the fetch did not return are fetched again
once they are older than STALE (a pipeline finishing does not touch an
MR's update time), and items links name that no sync has seen yet (an MR
a Linear attachment points at) are fetched by key, a few per run.

Sync only reads remotes and writes the local database. refresh() is the
one fetch that runs inline: one item, ten seconds at most.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import fcntl
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from . import config as configuration
from . import connectors, paths
from . import remote as rem
from .config import Config, Connector
from .model import TrackError
from .store import Store, now

STALE = datetime.timedelta(minutes=10)
MIN_AGE = datetime.timedelta(minutes=5)  # kick() without force waits this long
STARTUP_AGE = datetime.timedelta(minutes=15)  # ... and this long at startup
RETRY_MISSING = datetime.timedelta(days=1)
PER_RUN = 30  # stale items fetched again per connector and run
DANGLING_PER_RUN = 20
ROOT = Path(__file__).resolve().parents[1]
RUNNER = (
    "import sys; sys.path.insert(0, sys.argv[1]);"
    " from track.sync import main; main(sys.argv[2:])"
)

Factory = Callable[[Connector], Any]


def lock_path() -> Path:
    return paths.home() / "sync.lock"


def log_path() -> Path:
    return paths.home() / "sync.log"


@contextlib.contextmanager
def held() -> Iterator[bool]:
    """The sync lock, if no other process holds it."""
    path = lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            handle.seek(0)
            handle.truncate()
            handle.write(str(os.getpid()))
            handle.flush()
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def running() -> bool:
    with held() as got:
        return not got


def chosen(
    cfg: Config, identity: str | None = None, only: str | None = None
) -> list[Connector]:
    return [
        c
        for c in cfg.connectors.values()
        if (identity is None or c.identity == identity)
        and (only is None or c.name == only)
    ]


def states(store: Store) -> dict[str, dict[str, Any]]:
    return {
        row["connector"]: dict(row)
        for row in store.db.execute("SELECT * FROM sync_state ORDER BY connector")
    }


def finished(store: Store) -> str:
    return store.meta("sync_finished")


def status(store: Store, cfg: Config, identity: str | None = None) -> dict[str, Any]:
    """When sync last finished, whether one runs, each connector's error."""
    known = states(store)
    errors = {
        c.name: known[c.name]["last_error"]
        for c in chosen(cfg, identity)
        if c.name in known and known[c.name]["last_error"]
    }
    return {
        "last_ok": finished(store),
        "running": running(),
        "errors": errors,
        "connectors": {
            c.name: {k: known.get(c.name, {}).get(k) for k in ("last_ok", "last_error")}
            for c in chosen(cfg, identity)
        },
    }


def due(store: Store, age: datetime.timedelta = MIN_AGE) -> bool:
    last = finished(store)
    if not last:
        return True
    try:
        then = datetime.datetime.fromisoformat(last)
    except ValueError:
        return True
    return datetime.datetime.now() - then >= age


def kick(
    store: Store,
    cfg: Config,
    identity: str | None = None,
    only: str | None = None,
    force: bool = True,
    spawn: Callable[[list[str]], None] | None = None,
    age: datetime.timedelta = MIN_AGE,
) -> dict[str, Any]:
    """Starts a detached sync and returns at once; without force, only
    once the last finished age ago."""
    last = finished(store)
    if not chosen(cfg, identity, only):
        return {"started": False, "reason": "no connectors configured", "last_ok": last}
    if running():
        return {"already_running": True, "last_ok": last}
    if not force and not due(store, age):
        return {"started": False, "reason": "synced recently", "last_ok": last}
    args = ["--run"]
    if identity:
        args += ["-i", identity]
    if only:
        args += ["-c", only]
    (spawn or detach)(args)
    return {"started": True, "last_ok": last}


def detach(args: list[str]) -> None:
    log = log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a") as out:
        subprocess.Popen(
            [sys.executable, "-c", RUNNER, str(ROOT), *args],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
            start_new_session=True,
            close_fds=True,
        )


def touch(store: Store) -> None:
    from .reviews import stamp_file

    with contextlib.suppress(OSError):
        stamp_file(store.path).touch()


def default_factory(deadline: float | None = None) -> Factory:
    return lambda c: connectors.adapter(c, deadline=deadline)


def run(
    store: Store,
    cfg: Config,
    identity: str | None = None,
    only: str | None = None,
    factory: Factory | None = None,
) -> dict[str, str]:
    """One sync, holding the lock; what each connector did."""
    factory = factory or default_factory()
    with held() as got:
        if not got:
            return {"sync": "already running"}
        results: dict[str, str] = {}
        done: list[tuple[Connector, Any]] = []
        for connector in chosen(cfg, identity, only):
            try:
                adapter = factory(connector)
                counts = fetch(store, cfg, connector, adapter)
                done.append((connector, adapter))
                results[connector.name] = (
                    ", ".join(f"{n} {what}" for what, n in sorted(counts.items()))
                    or "nothing new"
                )
            except Exception as error:  # one connector never stops the rest
                message = describe(error)
                record(store, connector.name, error=message)
                results[connector.name] = f"error: {message}"
        try:
            if moved := strays(store, cfg, done):
                results["strays"] = ", ".join(moved)
        except Exception as error:
            results["strays"] = f"error: {describe(error)}"
        for connector, adapter in done:
            try:
                count = dangling(store, cfg, connector, adapter)
                if count:
                    results[connector.name] += f", {count} linked"
            except Exception as error:
                results[connector.name] += f", links: {describe(error)}"
        try:
            if moved := rem.landed(store):
                results["landed"] = ", ".join(moved)
        except Exception as error:
            results["landed"] = f"error: {describe(error)}"
        with store.atomic():
            store.set_meta("sync_finished", now())
        touch(store)
        return results


def strays(store: Store, cfg: Config, done: list[tuple[Connector, Any]]) -> list[str]:
    """Items a connector holds but no longer owns (an older sync, before
    its scope narrowed, took another's pull request) go to the connector
    that owns them, or, when that one has its own copy, are deleted: a
    stray shows under the wrong identity's tab. Says what moved."""
    said = []
    for connector, adapter in done:
        rows = store.db.execute(
            "SELECT id, ext_key FROM items WHERE source = ? AND deleted IS NULL"
            " AND kind IN ('ticket', 'mr')",
            (connector.name,),
        ).fetchall()
        for row in rows:
            if adapter.owns(row["ext_key"]):
                continue
            owner = next(
                (c for c, a in done if c is not connector and a.owns(row["ext_key"])),
                None,
            )
            if owner is None:
                continue
            twin = store.db.execute(
                "SELECT id FROM items WHERE source = ? AND ext_key = ?"
                " AND deleted IS NULL",
                (owner.name, row["ext_key"]),
            ).fetchone()
            with store.atomic():
                if twin is not None:
                    store.db.execute(
                        "UPDATE items SET deleted = ? WHERE id = ?", (now(), row["id"])
                    )
                    store.event(
                        row["id"],
                        "delete",
                        {"id": row["ext_key"], "why": f"{owner.name} has it"},
                    )
                else:
                    store.db.execute(
                        "UPDATE items SET source = ?, identity = ? WHERE id = ?",
                        (owner.name, owner.identity, row["id"]),
                    )
                    store.event(
                        row["id"],
                        "move",
                        {"from": connector.name, "to": owner.name},
                    )
            said.append(f"{row['ext_key']} {connector.name} → {owner.name}")
    return said


def describe(error: Exception) -> str:
    text = str(error) if isinstance(error, TrackError) else repr(error)
    return text[:300]


def record(
    store: Store, name: str, cursor: str | None = None, error: str | None = None
) -> None:
    with store.atomic():
        if error is None:
            store.db.execute(
                "INSERT INTO sync_state (connector, cursor, last_ok, last_error)"
                " VALUES (?, ?, ?, NULL) ON CONFLICT(connector) DO UPDATE SET"
                " cursor = excluded.cursor, last_ok = excluded.last_ok,"
                " last_error = NULL",
                (name, cursor, now()),
            )
        else:
            store.db.execute(
                "INSERT INTO sync_state (connector, last_error) VALUES (?, ?)"
                " ON CONFLICT(connector) DO UPDATE SET last_error = excluded.last_error",
                (name, error),
            )


def fetch(store: Store, cfg: Config, connector: Connector, adapter: Any) -> dict:
    """Discovery from the cursor, then stale open items again."""
    known = states(store).get(connector.name, {})
    counts: dict[str, int] = {}
    seen: set[str] = set()
    for found in adapter.fetch(known.get("cursor")):
        _, what = rem.write(store, cfg, connector, found)
        seen.add(found.ext_key)
        counts[what] = counts.get(what, 0) + 1
        touch(store)
    cutoff = (datetime.datetime.now() - STALE).isoformat()
    stale = store.db.execute(
        "SELECT ext_key FROM items WHERE source = ? AND deleted IS NULL AND kind IN"
        " ('ticket', 'mr') AND state NOT IN ('merged', 'closed') AND"
        " COALESCE(json_extract(remote, '$.status_type'), '') NOT IN"
        " ('completed', 'canceled', 'duplicate') AND (synced_at IS NULL OR"
        " synced_at < ?) ORDER BY synced_at LIMIT ?",
        (connector.name, cutoff, PER_RUN + len(seen)),
    ).fetchall()
    refreshed = 0
    for row in stale:
        if row["ext_key"] in seen or refreshed >= PER_RUN:
            continue
        found = adapter.refresh(row["ext_key"])
        refreshed += 1
        if found is not None:
            _, what = rem.write(store, cfg, connector, found)
            counts[what] = counts.get(what, 0) + 1
            touch(store)
    record(store, connector.name, cursor=adapter.cursor())
    return counts


def dangling(store: Store, cfg: Config, connector: Connector, adapter: Any) -> int:
    """Items links of the connector's identity name and nothing holds yet."""
    present = set()
    for row in store.db.execute(
        "SELECT * FROM items WHERE deleted IS NULL AND kind IN ('ticket', 'mr')"
    ):
        present |= set(rem.refs(row))
    wanted = []
    for link in store.db.execute(
        "SELECT DISTINCT l.other FROM links l JOIN items i ON i.id = l.item WHERE"
        " i.identity = ? AND l.via IN ('key', 'remote')",
        (connector.identity,),
    ):
        other = link["other"]
        if other in present:
            continue
        key = other.partition(":")[2]
        if adapter.owns(key):
            wanted.append(key)
    missing_key = f"sync_missing:{connector.name}"
    missing: dict[str, str] = json.loads(store.meta(missing_key, "{}") or "{}")
    retry = (datetime.datetime.now() - RETRY_MISSING).isoformat()
    count = 0
    for key in wanted[:DANGLING_PER_RUN]:
        if missing.get(key, "") > retry:
            continue
        found = adapter.refresh(key)
        if found is None:
            missing[key] = now()
            continue
        rem.write(store, cfg, connector, found)
        count += 1
        touch(store)
    with store.atomic():
        store.set_meta(missing_key, json.dumps(missing))
    return count


def connector_for(store: Store, cfg: Config, key: str) -> tuple[Connector, str]:
    """The connector a key belongs to, and the key it knows it by."""
    found = rem.find(store, key)
    if found is not None and found["source"] in cfg.connectors:
        return cfg.connectors[found["source"]], found["ext_key"]
    # A connector scoped to an org or repos is asked before a catch-all, so
    # a nordhealth pull request never lands under the private one.
    scoped = sorted(
        cfg.connectors.values(),
        key=lambda c: not (c.options.get("org") or c.options.get("repos")),
    )
    for connector in scoped:
        try:
            # No adapter reaches the network before it is asked to.
            if connectors.adapter_class(connector.kind)(connector, "").owns(key):
                return connector, key
        except TrackError:
            continue
    raise TrackError(f"no connector knows {key}")


def refresh(
    store: Store,
    cfg: Config,
    key: str,
    timeout: float = 10,
    factory: Factory | None = None,
) -> dict[str, Any]:
    """Fetches one item now, ten seconds at most."""
    connector, wanted = connector_for(store, cfg, key)
    deadline = time.monotonic() + timeout
    factory = factory or default_factory(deadline)
    result: dict[str, Any] = {}

    def work() -> None:
        try:
            result["found"] = factory(connector).refresh(wanted)
        except Exception as error:
            result["error"] = describe(error)

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(timeout + 0.5)
    if worker.is_alive():
        raise TrackError(f"{key}: no answer within {timeout:g} s; the cache stays")
    if "error" in result:
        raise TrackError(f"{key}: {result['error']}")
    found = result.get("found")
    if found is None:
        raise TrackError(f"{connector.name} has no {key}")
    item, what = rem.write(store, cfg, connector, found)
    touch(store)
    return {"key": found.ext_key, "item": item, "what": what}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="track sync",
        description="Fetch what every connector discovers, in a detached process "
        "that returns at once; one runs at a time. Reads never fetch, and sync "
        "never writes to any remote.",
    )
    parser.add_argument("-i", "--identity", help="only this identity's connectors")
    parser.add_argument("-c", "--connector", help="only this connector")
    parser.add_argument(
        "--wait", action="store_true", help="run here and print what it did"
    )
    parser.add_argument("--run", action="store_true", help=argparse.SUPPRESS)
    a = parser.parse_args(argv)
    cfg = configuration.load()
    store = Store(actor="sync")
    try:
        if a.run or a.wait:
            started = time.monotonic()
            results = run(store, cfg, a.identity, a.connector)
            try:
                from . import reviews

                if said := reviews.tend(store, cfg):
                    results["review"] = "; ".join(said)
            except Exception as error:  # reviews never stop a sync
                results["review"] = f"error: {describe(error)}"
            stamp = now()[:19]
            for name, said in results.items():
                print(f"{stamp} {name}: {said}", flush=True)
            if a.wait:
                print(f"{time.monotonic() - started:.1f} s")
            return
        print(json.dumps(kick(store, cfg, a.identity, a.connector)))
    finally:
        store.close()
