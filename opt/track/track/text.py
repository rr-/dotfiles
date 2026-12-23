"""Plans as terse text: emoji for people at a terminal, words for agents.

Agents read state names more reliably than emoji, so the MCP server asks
for words (user·review); the piped command line keeps the glyphs, the same
as NOW and the project view draw (state.GLYPH).
"""

from __future__ import annotations

import json

from . import remote as rem
from .decisions import STATUSES as DECISION_STATUSES
from .decisions import ordered
from .markdown import pad, width
from .model import COLUMNS, WORDS, Plan, TrackError, Word
from .state import GLYPH, State, project_states, resolve, tally
from .store import Store

BAR = 30
NEXT_TODO = 3


def mark(state: State, words: bool) -> str:
    if not words:
        return state.glyph()
    if not state.own:
        return f"({state.word})"
    return f"{state.word}·{state.reason}" if state.reason else state.word


def why(state: State, words: bool) -> str:
    """The line after a ticket that is the user's, saying why."""
    if not state.counted or not state.why:
        return ""
    return f" (needs the user: {state.why})" if words else f" — {state.why}"


def buried_of(store: Store | None, plan: Plan) -> frozenset[str]:
    """The plan's tickets a bury hides, which its progress leaves out."""
    if store is None or plan.source is None:
        return frozenset()
    graves = rem.buried(store)
    return frozenset(
        t.slug for t in project_states(store, plan.name)[1] if t.item in graves
    )


def states_of(store: Store | None, plan: Plan) -> dict[str, State]:
    """Each ticket's state: resolved as NOW resolves it, given the store;
    from the claims alone without."""
    if store is not None and plan.source is not None:
        return {t.slug: t.state for t in project_states(store, plan.name)[1]}
    words, children = plan.states(), plan.children()
    return {
        row["id"]: State(words[row["id"]], own=False)
        if children[row["id"]]
        else resolve(row["status"], row.get("reason", ""), row.get("why", ""))
        for row in plan.rows
    }


def bar(done: float, total: float) -> str:
    share = done / total if total else 0.0
    fill = round(BAR * share)
    return f"[{'█' * fill}{'░' * (BAR - fill)}] {100 * share:3.0f}%"


def summary(plan: Plan, words: bool = False, store: Store | None = None) -> str:
    done, total = plan.points(buried=buried_of(store, plan))
    children = plan.children()
    found = states_of(store, plan)
    leaves = [found[row["id"]] for row in plan.rows if not children[row["id"]]]
    counts = {w: sum(1 for s in leaves if s.word == w) for w in WORDS}
    shown = " ".join(
        f"{w} {count}" if words else f"{GLYPH[w]}{count}"
        for w, count in counts.items()
        if count and (words or w != Word.USER)
    )
    if not words:
        shown = " ".join(filter(None, [tally(leaves), shown]))
    return f"{pad(plan.name, 10)} {bar(done, total)}  {shown}"


def detail(store: Store, plan: Plan, words: bool = False) -> str:
    """One line per ticket; a group shows its share done where a leaf shows its size."""
    children, measures = plan.children(), plan.measures(buried_of(store, plan))
    states = states_of(store, plan)
    noted = store.noted(plan.name)
    tree = plan.tree()
    names = max((2 * depth + width(row["id"]) for row, depth in tree), default=0)
    marks = max((width(mark(s, words)) for s in states.values()), default=2)
    lines = [summary(plan, words, store)]
    for row, depth in tree:
        size = row.get("size", "")
        if children[row["id"]]:
            done, total = measures[row["id"]]
            size = f"{100 * done / total:.0f}%" if total else "–"
        note = " 🗒" if row["id"] in noted else ""
        lines.append(
            f"  {pad(mark(states[row['id']], words), marks)} "
            f"{pad('  ' * depth + row['id'], names)} {pad(size, 4)} "
            f"{row.get('item', '')}{note}"
            f"{why(states[row['id']], words)}"
        )
    return "\n".join(lines)


def brief(store: Store, plan: Plan, words: bool = False) -> str:
    """The in-progress leaves, each with its status line or newest note."""
    states = states_of(store, plan)
    lines = [summary(plan, words, store)]
    for row, path in plan.leaves():
        if states[row["id"]].live:
            last = store.last_note(plan.name, row["id"])
            lines.append(
                f"  {mark(states[row['id']], words)} "
                f"{path}: {row.get('item', '')}"
                + why(states[row["id"]], words)
                + (f" — {last}" if last else "")
            )
    lines.append("  (track_next for what to work on, track_show for a ticket's notes)")
    return "\n".join(lines)


def next_up(plan: Plan, words: bool = False, store: Store | None = None) -> str:
    """The started leaves, then the first todo leaves in tree order."""
    leaves = plan.leaves()
    states = states_of(store, plan)
    lines = [
        f"{mark(states[row['id']], words)} "
        f"{path}: {row.get('item', '')}"
        f"{why(states[row['id']], words)}"
        for row, path in leaves
        if states[row["id"]].live
    ]
    todo = [(row, path) for row, path in leaves if states[row["id"]].word == Word.TODO]
    if not todo:
        lines.append("no todo left")
    lines.extend(
        f"{mark(State(Word.TODO), words)} next: {path}: {row.get('item', '')}"
        for row, path in todo[:NEXT_TODO]
    )
    return "\n".join(lines)


def show(store: Store, plan: Plan, ticket: str, words: bool = True) -> str:
    """A ticket's row, children and notes; with no ticket, the project's notes."""
    if not ticket:
        return store.notes(plan.name, "") or "(no project notes)"
    row = plan.row(ticket)
    state = states_of(store, plan)[ticket]
    lines = [
        " ".join(
            f"{h}={mark(state, words) if h == 'status' else row.get(h, '')}"
            for h in plan.header
        )
    ]
    children = plan.children()[ticket]
    if children:
        lines.append("children=" + ",".join(child["id"] for child in children))
    lines.append(store.notes(plan.name, ticket) or "(no notes)")
    return "\n".join(lines)


def as_json(store: Store, names: list[str]) -> str:
    out = []
    for name in names:
        plan = store.load(name)
        buried = buried_of(store, plan)
        done, total = plan.points(buried=buried)
        states, children = plan.states(), plan.children()
        measures = plan.measures(buried)
        noted = store.noted(name)
        resolved = states_of(store, plan)
        tickets = []
        for row, depth in plan.tree():
            row_done, row_total = measures[row["id"]]
            whose = resolved[row["id"]]
            tickets.append(
                {
                    **{key: row.get(key, "") for key in COLUMNS},
                    "status": states[row["id"]],
                    "state": whose.word,
                    "reason": whose.reason,
                    "why": whose.why,
                    "glyph": whose.glyph(),
                    "counted": whose.counted,
                    "depth": depth,
                    "children": [child["id"] for child in children[row["id"]]],
                    "leaf": not children[row["id"]],
                    "done": row_done,
                    "total": row_total,
                    "percent": round(100 * row_done / row_total, 1)
                    if row_total
                    else 0.0,
                    "notes": row["id"] in noted,
                }
            )
        out.append(
            {
                "project": name,
                "done": done,
                "total": total,
                "percent": round(100 * done / total, 1) if total else 0.0,
                "progress_basis": "finished leaf weight; held work unfinished, "
                "none excluded",
                "tickets": tickets,
            }
        )
    return json.dumps(out, ensure_ascii=False, indent=2)


def decision_list(store: Store, names: list[str], status: str = "open") -> str:
    """One line per decision, open ones first; status "all" lists every one.

    With more than one project, each project's lines follow its name.
    """
    if status != "all" and status not in DECISION_STATUSES:
        raise TrackError(f"status is all or one of {', '.join(DECISION_STATUSES)}")
    parts = []
    for name in names:
        found = [
            d.line()
            for d in ordered(store.decisions(name))
            if status in ("all", d.status)
        ]
        if found and len(names) > 1:
            parts.append(f"{name}:\n" + "\n".join(f"  {line}" for line in found))
        elif found:
            parts.append("\n".join(found))
    return "\n".join(parts) or f"no {'' if status == 'all' else status + ' '}decisions"
