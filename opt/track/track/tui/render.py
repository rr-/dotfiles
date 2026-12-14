"""Draws the live view with rich: ticket and project tables, notes, screens."""

from __future__ import annotations

import configparser
import functools
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from rich.align import Align
from rich.cells import cell_len
from rich.console import Console, Group
from rich.errors import StyleSyntaxError
from rich.layout import Layout
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

from ..decisions import MARK as ASKING
from ..decisions import Decision
from ..sessions import MARK as SESSION_MARK
from ..sessions import Strip, ago
from ..state import GLYPH as DOTS
from ..state import tally as tally_of
from ..tabs import Tab
from .model import FINISHED, NowLine, Snapshot, Ticket, View

BAR = 20
# The desktop theme's name, and per theme a rich Theme rendered from the
# dotfiles' cfg/track/track.rich.ini.tmpl. Without them the view stays plain;
# never reverse for the selection, which would swap the bar's █ and ░.
THEME_MARKER = Path.home() / ".config" / "theme"
THEME_DIR = Path.home() / ".config" / "theme.d"
PLAIN = Theme(
    {
        "track.selected": "bold underline",
        "track.group": "bold",
        "track.dim": "dim",
        "track.done": "green",
        "track.track": "dim",
        "track.border": "dim",
        "track.title": "bold",
        "track.error": "red",
    }
)
code_theme = "ansi_dark"


class Styles:
    """Follows the desktop theme, so `theme light` repaints a running view."""

    def __init__(self, console: Console) -> None:
        self.console = console
        self.key: tuple[str, float] | None = None
        self.pushed = False
        console.push_theme(PLAIN)
        self.follow()

    def follow(self) -> bool:
        """Takes up a changed theme; returns whether it changed."""
        global code_theme
        try:
            name = THEME_MARKER.read_text().strip()
            path = THEME_DIR / f"{name}.track.rich.ini"
            key = (name, path.stat().st_mtime)
        except OSError:
            name, path, key = "", None, None
        if key == self.key:
            return False
        self.key = key
        if self.pushed:
            self.console.pop_theme()
            self.pushed = False
        if path is not None:
            try:
                self.console.push_theme(Theme.read(str(path)))
                self.pushed = True
            except (OSError, configparser.Error, StyleSyntaxError):
                pass
        code_theme = "ansi_light" if name.startswith("light") else "ansi_dark"
        rendered_note.cache_clear()
        return True


# The last column holds the attention, decision and notes marks: four cells,
# or more when a ticket has all three.
MARKS = 4
SHORT = 2 + 1 + 1 + 1 + 4 + 1
ITEM_MIN = 12


def id_width(tickets: list[Ticket]) -> int:
    return min(
        36,
        max(
            (cell_len(t.id) + min(t.depth, 12) * 2 + 2 for t in tickets),
            default=12,
        ),
    )


@dataclass
class TaskTable:
    """Sizes its columns at render time, when the width it gets is known."""

    tickets: list[Ticket]
    selected: str
    collapsed: set[str]
    compact: bool
    sizing_tickets: list[Ticket]
    shown_tickets: list[Ticket]

    def __rich_console__(self, console: Console, options):
        yield self.table(options.max_width)

    def table(self, width: int) -> Table:
        # Every column fits all the tab's rows, folded or not, so nothing
        # moves while folding and scrolling.
        marks_width = max([MARKS, *(cell_len(marks(t)) for t in self.sizing_tickets)])
        dots = max([2, *(cell_len(dot(t)) for t in self.sizing_tickets)])
        room = max(1, width - SHORT - marks_width - (dots - 2))
        task_width = id_width(self.sizing_tickets)
        task_width = max(1, min(task_width, room - ITEM_MIN))
        item_width = max(1, room - task_width)
        table = Table(
            box=None,
            padding=(0, 1, 0, 0),
            pad_edge=False,
            highlight=False,
            show_header=False,
        )
        table.add_column(width=dots, no_wrap=True)
        table.add_column(width=task_width, no_wrap=True, overflow="ellipsis")
        table.add_column(width=item_width, no_wrap=self.compact, overflow="ellipsis")
        table.add_column(width=4, justify="right", no_wrap=True)
        table.add_column(width=marks_width, no_wrap=True)
        for ticket in self.tickets:
            table.add_row(
                *row(ticket, self.collapsed),
                style="track.selected" if ticket.id == self.selected else None,
            )
        return table


def dim(ticket: Ticket) -> bool:
    """Drawn dim: a change request (the forge's, not a plan's), a buried
    row, or a group with nothing left to do. A dim group starts folded."""
    finished = ticket.state in FINISHED or (
        ticket.whose is not None and ticket.whose.word in FINISHED
    )
    return ticket.kind == "mr" or ticket.buried or (not ticket.leaf and finished)


def row(ticket: Ticket, collapsed: set[str]) -> tuple[Text, ...]:
    indent = "  " * min(ticket.depth, 12)
    if ticket.depth > 12:
        indent += f"…{ticket.depth} "
    marker = " " if ticket.leaf else "▸" if ticket.id in collapsed else "▾"
    style = "track.group" if not ticket.leaf and not ticket.only_mrs else ""
    if dim(ticket):
        style = "track.dim"
    return (
        Text(
            dot(ticket),
            style="" if ticket.whose is None or ticket.whose.own else "track.dim",
        ),
        Text(f"{indent}{marker}{shown_id(ticket)}", style=style),
        Text.assemble(
            (ticket.item, style),
            (f"  {ticket.status}" if ticket.status else "", "track.dim"),
        ),
        Text(
            ticket.size if ticket.leaf else ticket.percent,
            style="track.dim",
        ),
        Text.assemble(
            marks(ticket, verb=False),
            (f" {ticket.verb}" if ticket.verb else "", "track.error"),
        ),
    )


def dot(ticket: Ticket) -> str:
    return ticket.glyph or DOTS.get(ticket.state, "?")


MR = "⑂ "  # marks a change request's key, so it never reads as a ticket


def shown_id(ticket: Ticket) -> str:
    """A remote item shows its own key; a change request its repository's
    short name and number, after ⑂."""
    if ticket.kind == "mr":
        return MR + ticket.key.rsplit("/", 1)[-1]
    return ticket.key if ticket.id.startswith("@") else ticket.id


def marks(ticket: Ticket, verb: bool = True) -> str:
    """Its decision and notes marks, then the verb a would run."""
    found = (ASKING if ticket.decision else "") + ("🗒" if ticket.notes else "")
    return found + (f" {ticket.verb}" if ticket.verb and verb else "")


def badge(count: int) -> str:
    """The open decisions' count, or nothing when none wait."""
    return f"  {ASKING}{count}" if count else ""


def task_table(
    tickets: list[Ticket],
    selected: str = "",
    collapsed: set[str] | None = None,
    compact: bool = False,
    sizing_tickets: list[Ticket] | None = None,
    shown_tickets: list[Ticket] | None = None,
) -> TaskTable:
    """Headerless rows: state, tree id, item and status, size (share done for a
    group), notes.

    sizing_tickets steadies the id column; shown_tickets are the rows the
    view can scroll to, whose titles that steadiness must not trim.
    """
    return TaskTable(
        tickets,
        selected,
        collapsed or set(),
        compact,
        tickets if sizing_tickets is None else sizing_tickets,
        tickets if shown_tickets is None else shown_tickets,
    )


def summary(snapshot: Snapshot, name_width: int = 0) -> Text:
    name = snapshot.project + " " * max(0, name_width - cell_len(snapshot.project))
    if snapshot.error:
        return Text.assemble(name, " ", (f"✗ {snapshot.error}", "track.error"))
    share = snapshot.done / snapshot.total if snapshot.total else 0.0
    fill = round(BAR * share)
    leaves = [ticket for ticket in snapshot.tickets if ticket.leaf]
    whose = [t.whose for t in snapshot.tickets if t.whose is not None]
    words = [t.whose.word for t in leaves if t.whose is not None and t.whose.own]
    rest = " ".join(
        f"{glyph}{count}"
        for word, glyph in DOTS.items()
        if word != "user" and (count := words.count(word))
    )
    tally = " ".join(part for part in (tally_of(whose), rest) if part)
    return Text.assemble(
        name,
        " [",
        ("█" * fill, "track.done"),
        ("░" * (BAR - fill), "track.track"),
        f"] {100 * share:3.0f}%",
        badge(snapshot.asking),
        f"  {tally}",
    )


def project_table(snapshots: list[Snapshot], selected: int) -> Table:
    table = Table(
        box=None,
        expand=True,
        padding=(0, 1),
        pad_edge=False,
        highlight=False,
        show_header=False,
    )
    table.add_column(no_wrap=True, overflow="ellipsis")
    name_width = max((cell_len(s.project) for s in snapshots), default=0)
    for index, snapshot in enumerate(snapshots):
        here = index == selected
        table.add_row(
            Text("› " if here else "  ") + summary(snapshot, name_width),
            style="track.selected" if here else None,
        )
    return table


@functools.lru_cache(maxsize=64)
def rendered_note(console: Console, note: str, width: int) -> tuple[Text, ...]:
    """Markdown is the slow part of a frame, so each note renders once per width.

    The lines hold resolved styles: Styles.follow clears this on a theme change.
    """
    lines = console.render_lines(
        Markdown(note or "No notes yet.", code_theme=code_theme),
        console.options.update(width=max(1, width)),
        pad=False,
    )
    return tuple(
        Text.assemble(
            *((segment.text, segment.style) for segment in line if not segment.control)
        )
        for line in lines
    )


def note_lines(
    console: Console, note: str, width: int, offset: int, height: int
) -> Group:
    lines = rendered_note(console, note, width)
    start = min(offset, max(0, len(lines) - height))
    return Group(*lines[start : start + height])


@dataclass(frozen=True)
class Frame:
    layout: Layout
    list_height: int
    note_width: int
    note_height: int


def frame(
    console: Console, header: str | Text, footer: str, notes: bool = True
) -> Frame:
    """One header line, a list beside (or above) a notes panel, one footer line.

    Without notes the list takes the whole body.
    """
    width, height = console.size
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=1),
        Layout(name="body"),
        Layout(name="footer", size=1),
    )
    wide = width >= 110
    body_height = max(1, height - 2)
    if notes:
        split = layout["body"].split_row if wide else layout["body"].split_column
        split(Layout(name="list", ratio=3), Layout(name="notes", ratio=2))
    else:
        layout["body"].split_column(Layout(name="list"))
    list_height = body_height if wide or not notes else max(1, body_height * 3 // 5)
    note_height = body_height if wide else max(1, body_height - list_height)
    header = Text(header) if isinstance(header, str) else header.copy()
    header.overflow, header.no_wrap = "ellipsis", True
    layout["header"].update(header)
    layout["footer"].update(
        Text(footer, style="track.dim", overflow="ellipsis", no_wrap=True)
    )
    note_width = max(1, (width * 2 // 5 if wide else width) - 4)
    return Frame(layout, list_height, note_width, max(1, note_height - 2))


def notes_panel(
    console: Console, shape: Frame, title: str, note: str, offset: int
) -> Panel:
    return Panel(
        note_lines(console, note, shape.note_width, offset, shape.note_height),
        title=Text(title, style="track.title"),
        title_align="left",
        border_style="track.border",
        padding=(0, 1),
    )


def screen(
    console: Console,
    view: View,
    note: str | None,
    message: str,
    interval: float,
    asking: str = "",
    bar: Text | None = None,
    facts: list[tuple[str, str]] | None = None,
) -> Layout:
    """note None hides the notes panel; asking is the reason typed for a
    status; bar is the tab bar, ahead of the project's summary; facts, the
    selected ticket's grid, head its notes."""
    if asking:
        status = f"{view.selected} {asking}, why: {message}▏  ⏎ set  esc drop"
    elif view.prefix.active:
        status = view.prefix.count + view.prefix.pending
    elif view.searching or view.query:
        status = f"/{view.query}"
    else:
        status = message or f"↻{interval:g}s"
    header = summary(view.snapshot)
    if bar is not None:
        header = Text.assemble(bar, ("  ", ""), header)
    shape = frame(
        console,
        header,
        f"{status}  :l legend  :h help",
        notes=note is not None,
    )
    tasks = view.window(shape.list_height)
    shape.layout["list"].update(
        task_table(
            tasks,
            view.selected,
            view.collapsed,
            compact=True,
            sizing_tickets=view.snapshot.tickets,
            shown_tickets=view.visible(),
        )
    )
    if note is not None:
        # The ticket's full title heads its notes, as the list may cut it.
        item = next(
            (t.item for t in view.snapshot.tickets if t.id == view.selected), ""
        )
        if facts:
            note = facts_markdown(facts) + "\n\n" + note
        if item:
            note = f"**{item}**\n\n{note}"
        shape.layout["notes"].update(
            notes_panel(console, shape, view.selected or "plan", note, view.note_offset)
        )
    return shape.layout


def tab_bar(tabs: list[Tab], current: int) -> Text:
    """NOW 🔴3 👁2 │ oth-refactors kuu 👁2 │ th04 koko │ misc │ nordhealth 🔴3,
    the current tab picked out, with its owner's session (🔵 koko working
    2m) when one hears about it; {N}gt switches to the Nth."""
    bar = Text()
    for index, tab in enumerate(tabs):
        if index:
            bar.append(" │ ", style="track.dim")
        style = "track.selected" if index == current else "track.dim"
        bar.append(tab.name, style=style)
        if tab.agent and index == current:
            bar.append(f" {tab.agent}")
        elif tab.owner:
            bar.append(f" {tab.owner}", style="track.dim")
        waiting = tab.count - tab.review
        if waiting > 0:
            bar.append(f" 🔴{waiting}")
        if tab.review:
            bar.append(f" 👁{tab.review}")
    return bar


# NOW's columns besides the key and the title, in cells.
GLYPH, STATE, APPR, AGE = 3, 11, 5, 4
KEY_MIN, KEY_MAX, TITLE_MIN = 8, 34, 10


def branch(now: list[NowLine], index: int) -> str:
    """The tree's elbow before a row under another: ├─ unless it is the
    last under its parent; deeper rows indent by their depth."""
    line = now[index]
    if not line.depth:
        return ""
    more = False
    for after in now[index + 1 :]:
        if after.group != line.group or after.depth < line.depth:
            break
        if after.depth == line.depth:
            more = True
            break
    return "   " * (line.depth - 1) + ("├─ " if more else "└─ ")


def key_text(now: list[NowLine], index: int) -> Text:
    line = now[index]
    return Text.assemble(
        (branch(now, index), "track.border"),
        (MR if line.kind == "mr" else "", "track.dim"),
        (line.label or line.place, "" if line.depth else "track.group"),
        (f" +{line.more}" if line.more else "", "track.dim"),
    )


def state_text(line: NowLine) -> Text:
    style = ""
    if "✗" in line.state:
        style = "track.error"
    elif line.state.startswith(("✓", "merged")):
        style = "track.done"
    elif line.state.startswith(("draft", "closed")) or line.depth == 0:
        style = "track.dim"
    return Text(line.state, style=style)


def cell(text: Text, width: int, right: bool = False) -> Text:
    """text cut or padded to width cells."""
    text = text.copy()
    text.truncate(width, overflow="ellipsis")
    pad = " " * max(0, width - text.cell_len)
    return Text(pad) + text if right else text + Text(pad)


def rule(title: str, width: int, style: str) -> Text:
    """── title ─────── across the width."""
    head = Text.assemble(("── ", "track.border"), (title, style), " ")
    head.truncate(width, overflow="ellipsis")
    head.append("─" * max(0, width - head.cell_len), style="track.border")
    return head


def strip_rows(found: list[Strip]) -> list[Text]:
    """The sessions strip: per session its mark, agent, window, status, time
    since it last acted, what it hears about, what looks wrong and what it
    is doing, in aligned columns."""
    agent = max((cell_len(s.agent) for s in found), default=0)
    where = max((cell_len(s.window or s.pane) for s in found), default=0)
    rows = []
    for line in found:
        heard = ", ".join(line.scope) or "—"
        rows.append(
            Text.assemble(
                f"{SESSION_MARK[line.status]} ",
                (line.agent.ljust(agent), "track.title"),
                " ",
                ((line.window or line.pane).ljust(where), "track.dim"),
                " ",
                (line.status.ljust(7), "" if line.status == "working" else "track.dim"),
                " ",
                (ago(line.minutes).rjust(3), "track.dim"),
                "  ",
                (heard, "track.dim"),
                *(
                    (f"  ⚠ {'; '.join(line.warnings)}", "track.error")
                    if line.warnings
                    else ()
                ),
                (f"  {line.doing}" if line.doing else ""),
            )
        )
    return rows


@dataclass
class NowTree:
    """NOW as dashgpt drew it, then the projects, then the sessions strip;
    sized when drawn."""

    snapshots: list[Snapshot]
    now: list[NowLine]
    selected: int
    height: int
    strip: list[Strip] = field(default_factory=list)

    def act(self) -> int:
        """The verb column's width: none while no row has a verb."""
        return self.act_width

    @functools.cached_property
    def act_width(self) -> int:
        # Every row asks; NOW can hold a thousand lines.
        return max(
            (cell_len(line.verb) + 2 for line in self.now if line.verb), default=0
        )

    def widths(self, width: int) -> tuple[int, int]:
        key = max(
            (key_text(self.now, i).cell_len for i in range(len(self.now))),
            default=KEY_MIN,
        )
        key = max(KEY_MIN, min(key, KEY_MAX))
        fixed = 2 + GLYPH + 1 + 1 + 1 + STATE + 1 + APPR + 1 + AGE + self.act()
        title = width - fixed - key
        if title < TITLE_MIN:
            key = max(KEY_MIN, key - (TITLE_MIN - title))
            title = max(1, width - fixed - key)
        return key, title

    def header(self, key: int, title: int) -> Text:
        text = Text.assemble(
            " " * (2 + GLYPH + 1),
            cell(Text("Key"), key),
            " ",
            cell(Text("Title"), title),
            " ",
            cell(Text("State"), STATE),
            " ",
            cell(Text("Appr"), APPR, right=True),
            " ",
            cell(Text("Age"), AGE, right=True),
            cell(Text("  a"), self.act()) if self.act() else "",
            style="track.dim",
        )
        text.stylize("underline", 2 + GLYPH + 1)
        return text

    def row(self, index: int, key: int, title: int) -> Text:
        line = self.now[index]
        glyph = line.glyph + " " * max(0, GLYPH - cell_len(line.glyph))
        name = line.title or line.text
        return Text.assemble(
            "› " if index == self.selected else "  ",
            (glyph, "track.dim" if line.buried or not line.own else ""),
            " ",
            cell(key_text(self.now, index), key),
            " ",
            cell(
                Text(name, style="" if line.depth or line.title else "track.dim"), title
            ),
            " ",
            cell(state_text(line), STATE),
            " ",
            cell(Text(line.approvals, style="track.dim"), APPR, right=True),
            " ",
            cell(Text(line.age, style="track.dim"), AGE, right=True),
            cell(Text(f"  {line.verb}", style="track.error"), self.act())
            if self.act()
            else "",
        )

    def __rich_console__(self, console: Console, options):
        width = options.max_width
        key, title = self.widths(width)
        # Each row as how to draw it: only the ones that fit are drawn.
        rows: list[tuple[Callable[[], Text], bool]] = []
        group = None
        for index, line in enumerate(self.now):
            if line.group != group:
                group = line.group
                style = "track.error" if line.overdue else "track.title"
                heading = line.group or "NOW"
                rows.append((lambda h=heading, st=style: rule(h, width, st), False))
            chosen = index == self.selected
            rows.append((lambda i=index: self.row(i, key, title), chosen))
        if not self.now:
            nothing = Text("  nothing waits on anyone", style="track.dim")
            rows.append((lambda: nothing, False))
        if self.snapshots:
            rows.append((lambda: rule("BOARD", width, "track.title"), False))
            name_width = max(cell_len(s.project) for s in self.snapshots)
            for index, snapshot in enumerate(self.snapshots):
                here = len(self.now) + index == self.selected
                rows.append(
                    (
                        lambda h=here, sn=snapshot: (
                            Text("› " if h else "  ") + summary(sn, name_width)
                        ),
                        here,
                    )
                )
        if self.strip:
            rows.append((lambda: rule("SESSIONS", width, "track.title"), False))
            first = len(self.now) + len(self.snapshots)
            for index, text in enumerate(strip_rows(self.strip)):
                here = first + index == self.selected
                rows.append(
                    (lambda h=here, t=text: Text("› " if h else "  ") + t, here)
                )
        body = max(1, self.height - 1)
        at = next((i for i, (_, chosen) in enumerate(rows) if chosen), 0)
        top = max(0, at - body + 1)
        yield self.header(key, title)
        for draw, chosen in rows[top : top + body]:
            text = draw()
            text.no_wrap, text.overflow = True, "ellipsis"
            if chosen:
                text.stylize("track.selected")
            yield text


def now_summary(now: list[NowLine]) -> Text:
    """🔴3 👁2 🔀1 need you now · 1 project overdue: the user's own items,
    reviews apart, and merges in flight, so the count matches the solid
    dots and marks; a folded run counts each line it holds."""

    def items(lines: list[NowLine]) -> int:
        return sum(1 + line.more for line in lines)

    reds = items([ln for ln in now if ln.counted and not ln.review])
    eyes = items([ln for ln in now if ln.review])
    merging = items([ln for ln in now if ln.merging])
    overdue = len({line.group for line in now if line.overdue})
    tally = " ".join(
        f"{mark}{n}" for mark, n in (("🔴", reds), ("👁", eyes), ("🔀", merging)) if n
    )
    bits = [f"{tally} need you now" if reds + eyes else tally or "nothing on you"]
    if overdue:
        bits.append(f"{overdue} project{'s' if overdue > 1 else ''} overdue")
    return Text(" · ".join(bits), style="track.error" if reds + eyes else "track.done")


def action_panel(line: NowLine) -> Panel | None:
    """The red line's reason, boxed above its details, with what a does."""
    if not line.counted or not line.why:
        return None
    said = Text(f"• {line.why}", style="track.error")
    if line.verb:
        said.append(f"\n• a: {line.verb} (A: the others)", style="track.error")
    return Panel(
        said,
        title=Text("Your move", style="track.error"),
        title_align="left",
        border_style="track.error",
        padding=(0, 1),
    )


def facts_markdown(facts: list[tuple[str, str]]) -> str:
    """The facts as notes text, a fact a line; title is left out, as the
    notes are headed by it already."""
    lines = []
    for name, value in facts:
        if name == "title":
            continue
        value = value.replace("`", "'")
        lines.append(f"`{value}`" if value.startswith("http") else value)
        if name:
            lines[-1] = f"**{name}** {lines[-1]}"
    return "  \n".join(lines)


def facts_grid(facts: list[tuple[str, str]]) -> Table:
    grid = Table.grid(padding=(0, 1))
    grid.add_column(justify="right", style="track.dim", no_wrap=True)
    grid.add_column(overflow="fold")
    for name, value in facts:
        grid.add_row(name, value)
    return grid


def height_of(console: Console, renderable, width: int) -> int:
    return len(
        console.render_lines(
            renderable, console.options.update(width=max(1, width)), pad=False
        )
    )


def detail_panel(
    console: Console,
    shape: Frame,
    title: str,
    note: str,
    line: NowLine | None,
    facts: list[tuple[str, str]],
) -> Group | Panel:
    """The selected line's reason (when it is red), its facts, its notes."""
    parts: list = []
    room = shape.note_height
    action = action_panel(line) if line is not None else None
    if action is not None:
        parts.append(action)
        room -= height_of(console, action, shape.note_width + 4)
    height = room + 2
    inner: list = []
    if facts:
        grid = facts_grid(facts)
        inner.append(grid)
        room -= height_of(console, grid, shape.note_width) + 1
        inner.append(Text(""))
    inner.append(
        note_lines(console, note.lstrip("\n"), shape.note_width, 0, max(0, room))
    )
    parts.append(
        Panel(
            Group(*inner),
            title=Text(title, style="track.title"),
            title_align="left",
            border_style="track.border",
            padding=(0, 1),
            height=max(3, height),
        )
    )
    return Group(*parts) if len(parts) > 1 else parts[0]


def overview_screen(
    console: Console,
    snapshots: list[Snapshot],
    selected: int,
    note: str | None,
    message: str,
    interval: float,
    now: list[NowLine] | None = None,
    bar: Text | None = None,
    title: str = "plan",
    status: str = "",
    facts: list[tuple[str, str]] | None = None,
    strip: list[Strip] | None = None,
) -> Layout:
    """note None hides the plan panel. With now (even empty) the list is
    NOW's tree then BOARD then the sessions strip, and selected counts
    through NOW first; bar is the tab bar, status the sync's age and
    errors, facts the selected remote item's rows for the panel's grid."""
    header = (bar.copy() + Text("  ")) if bar is not None else Text("track")
    if now is not None:
        header.append_text(now_summary(now))
    header.append(badge(sum(s.asking for s in snapshots)))
    if status:
        header.append(
            f"  {status}", style="track.error" if "⚠" in status else "track.dim"
        )
    shape = frame(
        console,
        header,
        f"{message or f'↻{interval:g}s'}  ⏎ fold/open  o O open  b bury  c message"
        "  :l legend  :h help",
        notes=note is not None,
    )
    if now is not None:
        shape.layout["list"].update(
            NowTree(snapshots, now, selected, shape.list_height, strip or [])
        )
    else:
        top = max(0, selected - shape.list_height + 1)
        shape.layout["list"].update(
            project_table(snapshots[top : top + shape.list_height], selected - top)
            if snapshots
            else Text("no projects yet", style="dim")
        )
    if note is not None:
        line = now[selected] if now is not None and selected < len(now) else None
        if now is None and snapshots:
            title = snapshots[selected].project
        elif line is not None and line.remote:
            title = line.label or line.place
        shape.layout["notes"].update(
            detail_panel(console, shape, title, note, line, facts or [])
        )
    return shape.layout


def help_screen(
    console: Console, text: str, top: int, title: str = "track help"
) -> tuple[Layout, int]:
    """The legend and keys in a box in the middle of the body, from line
    top; returns top as clamped."""
    shape = frame(console, title, "j k scroll  any other key closes", False)
    lines = text.rstrip("\n").splitlines()
    rows = max(1, shape.list_height - 2)
    top = max(0, min(top, len(lines) - rows))
    body = Text("\n".join(lines[top : top + rows]), no_wrap=True, overflow="ellipsis")
    for i, line in enumerate(lines[top : top + rows]):
        if line and not line.startswith(" "):
            start = sum(len(shown) + 1 for shown in lines[top : top + i])
            body.stylize("track.title", start, start + len(line))
    wide = max((cell_len(line) for line in lines), default=0) + 4
    box = Panel(
        body,
        title=title,
        border_style="track.border",
        padding=(0, 1),
        width=min(wide, console.width - 4),
    )
    shape.layout["list"].update(Align.center(box))
    return shape.layout, top


def decision_table(
    decisions: list[Decision],
    selected: int,
    projects: bool,
) -> Table:
    """One row per decision: id, what it is about, the question. Those
    waiting on the agent and settled ones dim. projects names each one's
    project too."""
    table = Table(
        box=None,
        expand=True,
        padding=(0, 1, 0, 0),
        pad_edge=False,
        highlight=False,
        show_header=False,
    )
    table.add_column(no_wrap=True)
    table.add_column(no_wrap=True, max_width=24, overflow="ellipsis")
    table.add_column(no_wrap=True, overflow="ellipsis", ratio=1)
    for index, decision in enumerate(decisions):
        scope = decision.scope
        if projects:
            scope = f"{decision.project}/{decision.ticket}".rstrip("/")
        style = "track.selected" if index == selected else None
        dim = "" if decision.active else "track.dim"
        table.add_row(
            Text(decision.id, style=dim),
            Text(scope, style=dim or "track.dim"),
            Text(decision.question, style=dim),
            style=style,
        )
    return table


def decision_text(decision: Decision) -> str:
    """The decision in full, for the side panel, as Markdown: the question,
    its options, then the messages, oldest first."""
    parts = [f"**{decision.question}**"]
    if decision.options:
        parts.append(
            "\n".join(
                f"{i}. {option}" + ("  ← pick" if i == decision.pick else "")
                for i, option in enumerate(decision.options, 1)
            )
        )
    if decision.context:
        parts.append(decision.context)
    parts.append(f"*asked {decision.created[:16].replace('T', ' ')}*")
    for message in decision.thread:
        who = "you" if message.author == "user" else "Kuu"
        when = message.created[5:16].replace("T", " ")
        parts.append(f"**{who}** *{when}*\n\n{message.text}")
    if decision.status == "answered":
        parts.append(f"Answered ({decision.answered_by}): {decision.answer}")
    elif decision.status == "withdrawn":
        parts.append(f"Withdrawn: {decision.answer}")
    elif not decision.active:
        parts.append("*waiting on Kuu*")
    return "\n\n".join(parts)


def decisions_screen(
    console: Console,
    title: str,
    decisions: list[Decision],
    selected: int,
    message: str,
    projects: bool,
    prompt: str | None = None,
    back: int = 0,
) -> tuple[Layout, int]:
    """The decisions, those waiting on the user first, with the selected one
    beside them, scrolled to its newest message, or back that many lines;
    prompt is the footer while a reply is typed.
    Returns the layout and back as far as it can go."""
    current = decisions[selected] if decisions else None
    if prompt is not None:
        footer = f"{prompt}▏  ⏎ send  esc drop"
    else:
        keys = "c reply  " if current and current.status == "open" else ""
        footer = f"{message + '  ' if message else ''}{keys}? back  :l legend  :h help"
    waiting = sum(d.active for d in decisions)
    shape = frame(console, f"{title} decisions{badge(waiting)}", footer)
    top = max(0, selected - shape.list_height + 1)
    shape.layout["list"].update(
        decision_table(
            decisions[top : top + shape.list_height], selected - top, projects
        )
        if decisions
        else Text("no decisions", style="dim")
    )
    note = decision_text(current) if current else "Nothing asked yet."
    end = max(
        0, len(rendered_note(console, note, shape.note_width)) - shape.note_height
    )
    back = max(0, min(back, end))
    shape.layout["notes"].update(
        notes_panel(
            console, shape, current.id if current else "decision", note, end - back
        )
    )
    return shape.layout, back
