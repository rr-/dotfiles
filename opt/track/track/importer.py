"""One-off import of the old track's plans repository into the sqlite store.

Each project comes over whole: its table (extra columns and row order
too), its prose, repos, notes, decisions with their talk. Rerunning adds nothing it added before:
rows are compared, notes and decisions carry keys. The files are the
source until the user cuts over, so a rerun takes their latest state.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .files import DEFAULT, PlansRepo
from .markdown import STAMPED, split_entry
from .markdown import entry as render_entry
from .model import TrackError
from .store import Store
from .store import stamp as event_stamp


@dataclass
class Report:
    projects: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    tickets: int = 0
    notes: int = 0  # dated entries added
    status_lines: int = 0
    orphans: list[str] = field(default_factory=list)  # notes without a ticket
    decisions: int = 0
    messages: int = 0
    events: int = 0  # everything the run appended
    mismatches: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        return [
            f"projects   {len(self.projects)}: {', '.join(self.projects)}",
            f"skipped    {len(self.skipped)}: {', '.join(self.skipped) or '-'}",
            f"tickets    {self.tickets}",
            f"notes      {self.notes} dated entries added",
            f"statuses   {self.status_lines} status lines",
            f"orphans    {len(self.orphans)} notes files without a ticket, kept "
            f"deleted: {', '.join(self.orphans) or '-'}",
            f"decisions  {self.decisions}, {self.messages} messages",
            f"events     {self.events} appended",
            f"verified   {'ok' if not self.mismatches else 'MISMATCH'}",
            *(f"  {m}" for m in self.mismatches),
        ]


def note_key(name: str, ticket: str, entry: str) -> str:
    digest = hashlib.sha1(entry.encode()).hexdigest()[:16]
    return f"import:{name}/{ticket}:{digest}"


def import_plans(store: Store, repo: PlansRepo, identity: str = "private") -> Report:
    report = Report()
    before = store.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    for name in repo.projects():
        found = repo.plan(name)
        files = repo.note_files(name)
        if found is None and not files:
            report.skipped.append(name)
            continue
        with store.atomic():
            import_project(store, repo, name, identity, report)
        report.projects.append(name)
    with store.atomic():
        seq = max(repo.decision_seq(), int(store.meta("decision_seq", "0") or 0))
        store.set_meta("decision_seq", str(seq))
    after = store.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    report.events = after - before
    report.mismatches = verify(store, repo, report.projects)
    return report


def import_project(
    store: Store, repo: PlansRepo, name: str, identity: str, report: Report
) -> None:
    found = repo.plan(name)
    if name not in store.projects():
        store.create(name, repo.repos(name), identity)
    store.set_repos(name, repo.repos(name))
    if found is not None:
        plan, prose = found
        store.set_prose(name, prose)
        store.save(plan)
        report.tickets += len(plan.rows)
    live = {row["id"] for row in store.load(name).rows}
    for ticket in repo.note_files(name):
        notes = repo.notes(name, ticket)
        assert notes is not None
        if ticket and ticket not in live:
            item = store.ghost(name, ticket)
            report.orphans.append(f"{name}/{ticket}")
        else:
            item = store.item_id(name, ticket)
        dated = [e for e in notes.entries if STAMPED.match(e)]
        # Undated sections join the free text.
        extra = [notes.preamble, *(e for e in notes.entries if e not in dated)]
        store.set_notes_head(
            item, notes.status, "\n\n".join(p for p in extra if p).strip()
        )
        report.status_lines += bool(notes.status)
        for entry in reversed(dated):  # oldest first, so ids run in time order
            stamp, heading, body = split_entry(entry)
            added = store.event(
                item,
                "note",
                {"heading": heading, "text": body},
                at=stamp.replace(" ", "T") + ":00",
                key=note_key(name, ticket, entry),
                actor="import",
            )
            report.notes += added
    for d in repo.decisions(name):
        ticket = d.ticket
        if ticket and ticket not in live:
            store.ghost(name, ticket)
        store.put_decision(name, d, key=f"import:{d.id}")
        report.decisions += 1
        report.messages += len(d.thread)


def imported_entries(store: Store, name: str, ticket: str) -> list[str]:
    """The ticket's dated entries that came from its notes file."""
    prefix = f"import:{name}/{ticket}:"
    found = store.db.execute(
        "SELECT at, payload FROM events WHERE item = ? AND kind = 'note'"
        " AND substr(key, 1, ?) = ?",
        (store.item_id(name, ticket), len(prefix), prefix),
    ).fetchall()
    entries = []
    for row in found:
        payload = json.loads(row["payload"])
        entries.append(
            render_entry(event_stamp(row["at"]), payload["heading"], payload["text"])
        )
    return entries


def verify(store: Store, repo: PlansRepo, names: list[str]) -> list[str]:
    """What reads back differently from the files: rows, notes, decisions."""
    wrong = []
    for name in names:
        found = repo.plan(name)
        if found is not None:
            plan = found[0]
            loaded = store.load(name)
            if loaded.header != plan.header:
                wrong.append(f"{name}: header {loaded.header} != {plan.header}")
            states = plan.states()
            for want, got in zip(plan.rows, loaded.rows, strict=False):
                want = {**want, "status": states[want["id"]]}  # type: ignore[typeddict-item]
                for column in plan.header:
                    a, b = str(want.get(column, "")), str(got.get(column, ""))  # type: ignore[misc]
                    if a != b:
                        wrong.append(f"{name}/{want['id']}: {column} {b!r} != {a!r}")
            if len(plan.rows) != len(loaded.rows):
                wrong.append(f"{name}: {len(loaded.rows)} rows != {len(plan.rows)}")
        for ticket in repo.note_files(name):
            notes = repo.notes(name, ticket)
            assert notes is not None
            try:
                mine = store.read_notes(name, ticket)
            except TrackError:
                continue
            if notes.status != mine.status:
                wrong.append(f"{name}/{ticket}: status line differs")
            want = [e for e in notes.entries if STAMPED.match(e)]
            # Notes born in the db (handoffs, later notes) are not the files'.
            got = imported_entries(store, name, ticket)
            if sorted(want) != sorted(got):
                wrong.append(f"{name}/{ticket}: {len(got)} entries != {len(want)}")
        mine = {d.id: d for d in store.decisions(name)}
        for d in repo.decisions(name):
            got = mine.get(d.id)
            if got is None or (got.status, got.answer, got.thread) != (
                d.status,
                d.answer,
                d.thread,
            ):
                wrong.append(f"{name}: decision {d.id} differs")
    return wrong


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="track import-plans",
        description="Import the old track's plans repository (read only) into the track "
        "database. Rerunning adds nothing twice.",
    )
    parser.add_argument("path", nargs="?", type=Path, default=DEFAULT)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="import into a throwaway database and print what it would do",
    )
    parser.add_argument("--identity", default="private")
    a = parser.parse_args(argv)
    if not a.path.is_dir():
        raise TrackError(f"no plans repository at {a.path}")
    with tempfile.TemporaryDirectory(prefix="track-dry-") as folder:
        store = Store(Path(folder) / "inbox.sqlite" if a.dry_run else None, "import")
        report = import_plans(store, PlansRepo(a.path), a.identity)
        print(
            ("dry run, nothing kept\n" if a.dry_run else f"into {store.path}\n")
            + "\n".join(report.lines())
        )
        store.close()
    if report.mismatches:
        sys.exit(1)
