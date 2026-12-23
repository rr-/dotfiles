"""The live view's loop: tabs (NOW, each top-level project, each
identity's catch-all), or without them the project list and one
project's View."""

from __future__ import annotations

import contextlib
import os
import sys
import time
from collections.abc import Callable
from typing import Any

from rich.console import Console
from rich.layout import Layout
from rich.live import Live

from ..decisions import Decision, ordered
from ..sessions import Strip
from ..tabs import Tab
from .help import HELP, LEGEND
from .model import Folds, NowLine, Prefix, Snapshot, View, fold, hop
from .render import (
    Styles,
    decisions_screen,
    help_screen,
    overview_screen,
    screen,
    tab_bar,
)
from .terminal import Keys, suspended, terminal_input

# Alt and a letter sets the selected leaf's status; hold and none ask why.
STATUS_KEYS = {
    "M-t": "todo",
    "M-w": "agent",
    "M-d": "done",
    "M-h": "hold",
    "M-n": "none",
    "M-u": "user",
}
NEEDS_REASON = ("hold", "none", "user")
# Seconds between two looks while the store's stamp stays: what is not in
# the store (tmux windows, git) and ages ("2m") move on their own.
AGES_EVERY = 60.0


def run(
    project: str | None,
    interval: float,
    projects: Callable[[], list[str]],
    load: Callable[[str], Snapshot],
    notes: Callable[[str, str], str],
    edit: Callable[[str, str | None], None] | None = None,
    move: Callable[[str, str, str, str], None] | None = None,
    delete: Callable[[str, str], None] | None = None,
    status: Callable[[str, str, str, str], None] | None = None,
    delete_project: Callable[[str], None] | None = None,
    reply: Callable[[str, str], None] | None = None,
    now: Callable[[str | None], list[NowLine]] | None = None,
    review: Callable[[str, str], str] | None = None,
    act: Callable[[str, NowLine], str] | None = None,
    status_line: Callable[[], str] | None = None,
    tick: Callable[[], None] | None = None,
    message: Callable[[str, str], str] | None = None,
    facts: Callable[[str, str], list[tuple[str, str]]] | None = None,
    bell: bool = True,
    tabs: Tabs | None = None,
    links: Links | None = None,
    bury: Callable[[str, str, bool], str] | None = None,
    folds: Folds | None = None,
    sessions: Sessions | None = None,
    actions: Actions | None = None,
    stamp: Callable[[], object] | None = None,
) -> None:
    """Opens on the project list, or straight in a project; escape goes back up.

    notes(project, "") is the project's plan; edit(project, None) edits it;
    move(project, id, "before" | "after", sibling) reorders; delete(project,
    id) removes id, with its leaves and notes; status(project, id, status, reason) sets a leaf's;
    delete_project(project) deletes the whole project; reply(id, text) adds
    the user's message under a decision; now(None) lists NOW; tabs, when
    given, replace the project list with tabs (see Tabs); review(project,
    id) runs git review on the item and says how its state moved;
    act(key, line) handles b and B on a remote NOW line and says what it
    did; links, when given, are each row's links, which o and O open; status_line() is the header's sync age and errors; tick() runs
    with each reload (it may start a background sync); message(project,
    ticket) lands a message, written in the editor, on the item for an
    agent and says what it did; facts(project, ticket) are a remote item's
    (name, value) rows for the panel's grid; sessions, when given, are
    the strip at NOW's end and how g goes to one's window; actions,
    when given, are each row's recommended actions, which a and A run
    (see Actions); stamp(), when given, moves when the store may show
    something new, and while it stays the view looks again only on a key
    that asks, or every AGES_EVERY seconds.
    """
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError(
            "the live view needs an interactive terminal; pipe track for plain output"
        )
    if os.name != "posix":
        raise ValueError("interactive key input currently requires a POSIX terminal")
    console = Console()
    if console.is_dumb_terminal:
        raise ValueError(
            "tui needs a cursor-capable terminal; set TERM to match your terminal"
        )
    app = App(
        console,
        interval,
        projects,
        load,
        notes,
        edit,
        move,
        delete,
        status,
        delete_project,
        reply,
        now=now,
        review=review,
        act=act,
        status_line=status_line,
        tick=tick,
        message=message,
        facts=facts,
        bell=bell,
        tabs=tabs,
        links=links,
        bury=bury,
        folds=folds,
        sessions=sessions,
        actions=actions,
        stamp=stamp,
    )
    if project is not None and tabs is not None:
        app.focus(project)
    elif project is not None:
        app.open(project)
    keys = Keys(sys.stdin.fileno())
    with (
        terminal_input(keys.fd) as settings,
        Live(
            console=console,
            screen=True,
            auto_refresh=False,
            redirect_stdout=False,
            redirect_stderr=False,
        ) as live,
    ):
        app.suspend = lambda: suspended(live, keys.fd, settings)
        while True:
            app.reload_if_due()
            if app.dirty or console.size != app.size:
                live.update(app.layout(), refresh=True)
            # Drain everything typed before drawing again, so held keys never lag.
            key = keys.read(min(0.25, max(0, app.next_refresh - time.monotonic())))
            while key:
                if not app.key(key):
                    return
                key = keys.read(0)


class Tabs:
    """What the tabs need: listing them (each look), one catch-all tab's
    lines, one project tab's tickets, the tab an item lives in, and
    handing a project to another agent."""

    def __init__(
        self,
        listing: Callable[[], list[Tab]],
        lines: Callable[[Tab], list[NowLine]],
        load: Callable[[Tab], Snapshot],
        home: Callable[[str, str], str],
        owner: Callable[[str, str], str] | None = None,
    ) -> None:
        self.listing, self.lines, self.load = listing, lines, load
        self.home, self.owner = home, owner


class Sessions:
    """What the strip needs: the sessions worth a line (each look), and
    going to one's tmux window, which says what it did."""

    def __init__(
        self, listing: Callable[[], list[Strip]], goto: Callable[[Strip], str]
    ) -> None:
        self.listing, self.goto = listing, goto


class Links:
    """What o and O need: a row's links, most relevant first (anything
    with url, title and line()), the one o opens, and opening a URL."""

    def __init__(
        self,
        of: Callable[[str, str], list[Any]],
        main: Callable[[list[Any]], Any],
        opener: Callable[[str], None],
    ) -> None:
        self.of, self.main, self.opener = of, main, opener


class Actions:
    """What a and A need: a row's recommended actions, the first to take
    first (anything with verb, ready, unavailable, line() and action, whose
    executor and how say what it is), and running a dispatch, draft or run
    one. An open action's how is the view's own key, which a presses."""

    def __init__(
        self, of: Callable[[str, str], list[Any]], run: Callable[[Any], str]
    ) -> None:
        self.of, self.run = of, run


def actions_text(found: list[Any], chosen: int | None = None) -> str:
    """A row's actions as the panel shows them, numbered; chosen marked."""
    lines = []
    for at, choice in enumerate(found[:9], 1):
        mark = "**›** " if chosen == at - 1 else ""
        lines.append(f"{at}. {mark}{choice.line()}")
    return "\n".join(lines)


def links_text(found: list[Any], chosen: int | None = None) -> str:
    """A row's links as the panel shows them, numbered; chosen marked."""
    lines = []
    for at, link in enumerate(found[:9], 1):
        mark = "**›** " if chosen == at - 1 else ""
        title = " ".join(str(link.title).replace("`", "'").split())
        lines.append(f"{at}. {mark}{title + ' ' if title else ''}`{link.url}`")
    return "\n".join(lines)


class App:
    """The live view's state: tabs, or the project list and one project's
    View."""

    def __init__(
        self,
        console: Console,
        interval: float,
        projects: Callable[[], list[str]],
        load: Callable[[str], Snapshot],
        notes: Callable[[str, str], str],
        edit: Callable[[str, str | None], None] | None,
        move: Callable[[str, str, str, str], None] | None,
        delete: Callable[[str, str], None] | None = None,
        status: Callable[[str, str, str, str], None] | None = None,
        delete_project: Callable[[str], None] | None = None,
        reply: Callable[[str, str], None] | None = None,
        now: Callable[[str | None], list[NowLine]] | None = None,
        review: Callable[[str, str], str] | None = None,
        act: Callable[[str, NowLine], str] | None = None,
        status_line: Callable[[], str] | None = None,
        tick: Callable[[], None] | None = None,
        message: Callable[[str, str], str] | None = None,
        facts: Callable[[str, str], list[tuple[str, str]]] | None = None,
        bell: bool = True,
        tabs: Tabs | None = None,
        links: Links | None = None,
        bury: Callable[[str, str, bool], str] | None = None,
        folds: Folds | None = None,
        sessions: Sessions | None = None,
        actions: Actions | None = None,
        stamp: Callable[[], object] | None = None,
    ) -> None:
        self.console, self.interval = console, interval
        # The store's stamp at the last look, and when that look was.
        self.stamp = stamp
        self.stamped: object = None
        self.looked = 0.0
        # The sessions strip at NOW's end, as last listed.
        self.sessions = sessions
        self.strip: list[Strip] = []
        # The row's actions: A's list and choice while open, and the one a
        # or A chose while y is awaited.
        self.actions = actions
        self.choosing: list[Any] | None = None
        self.choose_at = 0
        self.confirming: Any = None
        # The row's links, and the O picker's list and choice while open.
        self.links = links
        self.link_cache: tuple[tuple[str, str], list[Any]] | None = None
        self.picking: list[Any] | None = None
        self.pick_at = 0
        # bury(project, ticket, True) buries a finished row, False unburies.
        self.bury = bury
        self.folds = folds
        self.send, self.facts = message, facts
        self.shown_facts: list[tuple[str, str]] = []
        self.review = review
        self.act, self.status_line, self.tick = act, status_line, tick
        self.status_text = ""
        self.now = now
        # The tabs, as last listed, and the one shown: 0 is NOW.
        self.tabs = tabs
        self.tab_list: list[Tab] = []
        self.tab_at = 0
        # Folds and selections kept per tab while the view runs.
        self.kept: dict[str, View] = {}
        # NOW as derived, and as shown: alike runs folded unless unfolded.
        self.all_now: list[NowLine] = []
        # Reviews ready for the user that rang the bell; None before the
        # first look, so what is ready at start rings nothing.
        self.bell = bell
        self.rung: set[tuple[str, str]] | None = None
        self.now_lines: list[NowLine] = []
        self.unfolded: set[str] = set()
        self.projects, self.load, self.notes = projects, load, notes
        self.edit, self.move = edit, move
        self.delete, self.status = delete, status
        self.delete_project, self.reply = delete_project, reply
        # The decisions view: shown, its selected row, a reply while it is
        # typed (None when not), and how far the selected one's messages are
        # scrolled back from their end.
        self.deciding = False
        self.decision_at = 0
        self.reply_text: str | None = None
        self.decision_back = 0
        # The status M-h or M-n asked for, while the reason is typed.
        self.asking = ""
        self.reason = ""
        # What follows the : while a command is typed; None when not.
        self.command: str | None = None
        self.show_help = False
        self.legend_only = False
        # What u undoes, the last bury first: each puts one bury back.
        self.undo: list[Callable[[], str]] = []
        self.help_top = 0
        # The ticket d asked about; the next key says yes (y) or no.
        self.deleting = ""
        # The project d asked about on the project list, the same way.
        self.deleting_project = ""
        # The project W hands over, while the agent's name is typed.
        self.handing = ""
        self.project: str | None = None
        self.view: View | None = None
        self.overview: list[Snapshot] = []
        self.chosen = 0
        self.message = ""
        # When reload_if_due checks again; 0 looks then whatever the stamp.
        self.next_refresh = 0.0
        self.dirty = True
        self.show_notes = True
        # The notes last drawn, so a note added since redraws the panel.
        self.shown_note: str | None = None
        self.prefix = Prefix()
        self.size = console.size
        self.styles = Styles(console)
        self.suspend: Callable[[], contextlib.AbstractContextManager[None]] = (
            contextlib.nullcontext
        )

    def tab(self) -> Tab | None:
        if self.tabs is None or not self.tab_list:
            return None
        return self.tab_list[min(self.tab_at, len(self.tab_list) - 1)]

    def show_tab(self, index: int, ticket: str = "") -> None:
        """Switches to tab index (wrapping), keeping each tab's View."""
        if self.tabs is None:
            return
        if not self.tab_list:
            self.tab_list = self.tabs.listing()
        if self.view is not None and self.project is not None:
            self.kept[self.project] = self.view
        self.tab_at = index % max(1, len(self.tab_list))
        self.project, self.view, self.chosen, self.message = None, None, 0, ""
        tab = self.tab()
        if tab is not None and tab.kind == "project":
            try:
                snapshot = self.tabs.load(tab)
            except (OSError, ValueError) as error:
                self.message = str(error)
                return
            view = self.kept.get(tab.name) or self.new_view(tab.name, snapshot)
            self.project, self.view = tab.name, view
            view.reconcile(snapshot)
            if ticket:
                view.reveal(ticket)
                view.reconcile(snapshot)
            # Just loaded: the next look waits its interval, as after any other.
            self.next_refresh = time.monotonic() + self.interval
        else:
            if tab is not None and ticket:
                self.all_now = self.survey_now()
                self.refold()
                self.chosen = next(
                    (i for i, ln in enumerate(self.now_lines) if ln.ticket == ticket),
                    0,
                )
            self.next_refresh = 0
        self.dirty = True

    def new_view(self, name: str, snapshot: Snapshot) -> View:
        """A tab's View: the fold defaults, then the folds saved for it."""
        view = View(snapshot, collapsed=settled(snapshot))
        if self.folds is not None:
            self.folds.restore(name, view)
        return view

    def jump(self, line: NowLine) -> None:
        """Enter on NOW: the item in its tab."""
        assert self.tabs is not None
        home = self.tabs.home(line.project, line.ticket)
        names = [t.name for t in self.tab_list]
        if home not in names:
            self.message = f"no tab holds {line.place}"
            return
        ticket = line.ticket
        tab = self.tab_list[names.index(home)]
        if tab.kind == "project" and line.project not in ("", home):
            ticket = f"{line.project}/{ticket}" if ticket else f"{line.project}/"
        if tab.kind == "project" and line.remote:
            ticket = f"@{line.ticket}"
        self.show_tab(names.index(home), ticket)

    def load_view(self) -> Snapshot:
        """The shown View's tickets: its tab's, or its project's."""
        tab = self.tab()
        if self.tabs is not None and tab is not None and tab.kind == "project":
            return self.tabs.load(tab)
        assert self.project is not None
        return self.load(self.project)

    def where(self) -> tuple[str, str]:
        """The project and ticket of the View's selected row; a nested
        project's or a remote item's row names its own."""
        assert self.view is not None and self.project is not None
        found = next(
            (t for t in self.view.snapshot.tickets if t.id == self.view.selected), None
        )
        if found is not None and found.home:
            return found.home, found.key
        return self.project, self.view.selected

    def survey(self) -> list[Snapshot]:
        result = []
        for name in self.projects():
            try:
                snapshot = self.load(name)
            except (OSError, ValueError) as error:
                snapshot = Snapshot(name, [], 0, 0, error=str(error))
            result.append(snapshot)
        return result

    def survey_now(self) -> list[NowLine]:
        tab = self.tab()
        if self.tabs is not None and tab is not None and tab.kind == "catch":
            return self.tabs.lines(tab)
        return self.now(None) if self.now else []

    def ring(self, now: list[NowLine]) -> None:
        """Rings the terminal bell once for each review newly ready for the
        user; tmux flags the window. config's bell = false turns it off."""
        ready = {(ln.project, ln.ticket) for ln in now if ln.review}
        new = ready - self.rung if self.rung is not None else set()
        self.rung = ready if self.rung is None else self.rung | ready
        if new and self.bell:
            self.console.file.write("\a")
            self.console.file.flush()

    def refold(self) -> None:
        self.now_lines = fold(self.all_now, self.unfolded)
        self.chosen = max(0, min(self.chosen, self.last_entry()))

    def chosen_now(self) -> NowLine | None:
        if self.chosen < len(self.now_lines):
            return self.now_lines[self.chosen]
        return None

    def chosen_strip(self) -> Strip | None:
        index = self.chosen - len(self.now_lines)
        if self.tabs is None:
            index -= len(self.overview)
        return self.strip[index] if 0 <= index < len(self.strip) else None

    def on_now(self) -> bool:
        """NOW is shown: the first tab, or the list without tabs."""
        return self.view is None and (self.tabs is None or self.tab_at == 0)

    def chosen_project(self) -> Snapshot | None:
        if self.tabs is not None:
            return None
        index = self.chosen - len(self.now_lines)
        return self.overview[index] if 0 <= index < len(self.overview) else None

    def last_entry(self) -> int:
        count = len(self.now_lines) + len(self.strip)
        if self.tabs is None:
            count += len(self.overview)
        return max(0, count - 1)

    def focus(self, project: str) -> None:
        """Starts on the tab holding project (track PROJECT)."""
        assert self.tabs is not None
        self.tab_list = self.tabs.listing()
        home = self.tabs.home(project, "")
        names = [t.name for t in self.tab_list]
        self.show_tab(names.index(home) if home in names else 0)

    def open(self, project: str) -> None:
        snapshot = self.load(project)
        self.project, self.view = project, View(snapshot)
        self.view.reconcile(snapshot)
        self.next_refresh = time.monotonic() + self.interval
        self.dirty = True

    def reload_if_due(self) -> None:
        """Every interval: follows the theme, ticks, and looks at the store
        again when it may show something new (see look_due)."""
        at = time.monotonic()
        if at < self.next_refresh:
            return
        asked = not self.next_refresh
        self.next_refresh = at + self.interval
        if self.styles.follow():
            self.dirty = True
        try:
            if self.tick is not None:
                self.tick()
            if not self.look_due(at, asked):
                return
            self.link_cache = None
            if self.status_line is not None:
                text = self.status_line()
                if text != self.status_text:
                    self.status_text, self.dirty = text, True
            if self.tabs is not None:
                listed = self.tabs.listing()
                if listed != self.tab_list:
                    self.tab_list, self.dirty = listed, True
                    self.tab_at = min(self.tab_at, len(listed) - 1)
            if self.view is None or self.project is None:
                # With tabs the project list is drawn nowhere: only the
                # decisions screen (?) reads it.
                overview = (
                    self.survey()
                    if self.tabs is None or self.deciding
                    else self.overview
                )
                now = self.survey_now()
                strip = (
                    self.sessions.listing()
                    if self.sessions is not None and self.on_now()
                    else []
                )
                if strip != self.strip:
                    self.strip, self.dirty = strip, True
                if (overview, now) != (self.overview, self.all_now):
                    self.overview, self.all_now, self.dirty = overview, now, True
                    if self.tab_at == 0:
                        self.ring(now)
                    self.refold()
                self.chosen = max(0, min(self.chosen, self.last_entry()))
            else:
                snapshot = self.load_view()
                if snapshot != self.view.snapshot:
                    self.view.reconcile(snapshot)
                    self.dirty = True
            if self.show_notes and (self.note_now(), self.facts_now()) != (
                self.shown_note,
                self.shown_facts,
            ):
                self.dirty = True
            if self.message.startswith("Refresh failed"):
                self.message, self.dirty = "", True
        except (OSError, ValueError) as error:
            self.message = f"Refresh failed, kept last view: {error}"
            # Try again at the next interval, whatever the stamp says.
            self.stamped, self.dirty = None, True
        self.next_refresh = time.monotonic() + self.interval

    def look_due(self, at: float, asked: bool) -> bool:
        """Looking again is due when a key asked (next_refresh 0), the
        store's stamp moved, or AGES_EVERY passed; always without a stamp.
        Most commits only say an agent is still busy, and one look is
        dearer than a hundred stamps."""
        if self.stamp is None:
            return True
        stamp = self.stamp()
        if not asked and stamp == self.stamped and at - self.looked < AGES_EVERY:
            return False
        self.stamped, self.looked = stamp, at
        return True

    def note_now(self) -> str:
        project, ticket = self.current()
        if self.choosing is not None:
            return (
                "**Which action?** a digit or Enter picks it, then y does it; "
                "Esc closes\n\n" + actions_text(self.choosing, self.choose_at)
            )
        if self.picking is not None:
            return (
                "**Open which link?** a digit or Enter opens it, Esc closes\n\n"
                + links_text(self.picking, self.pick_at)
            )
        try:
            note = self.notes(project, ticket) if project else ""
        except (OSError, ValueError) as error:
            return f"Notes unavailable: {error}"
        found = self.links_now()
        return f"**Links**\n\n{links_text(found)}\n\n---\n\n{note}" if found else note

    def links_now(self) -> list[Any]:
        """The selected row's links; none for a project or on failure."""
        project, ticket = self.current()
        if self.links is None or not project or not ticket:
            return []
        if self.link_cache is not None and self.link_cache[0] == (project, ticket):
            return self.link_cache[1]
        try:
            found = self.links.of(project, ticket)
        except (OSError, ValueError, LookupError, TypeError):
            found = []
        self.link_cache = ((project, ticket), found)
        return found

    def open_link(self, link: Any) -> None:
        assert self.links is not None
        try:
            self.links.opener(link.url)
            self.message = f"opened {link.title or link.url}"
        except OSError as error:
            self.message = str(error)

    def link_key(self, key: str) -> None:
        """o opens the row's main link; O opens the picker of them all."""
        assert self.links is not None
        found = self.links_now()
        if not found:
            self.message = "no links on this row"
        elif key == "o":
            self.open_link(self.links.main(found))
        else:
            self.picking, self.pick_at, self.message = found, 0, ""

    def pick_key(self, key: str) -> None:
        """In the O picker: j and k move, a digit or Enter opens, any
        other key closes."""
        assert self.picking is not None
        last = min(len(self.picking), 9) - 1
        if key in ("j", "down"):
            self.pick_at = min(self.pick_at + 1, last)
            return
        if key in ("k", "up"):
            self.pick_at = max(self.pick_at - 1, 0)
            return
        chosen = None
        if key == "enter":
            chosen = self.pick_at
        elif key.isdigit() and 1 <= int(key) <= last + 1:
            chosen = int(key) - 1
        found, self.picking = self.picking, None
        if chosen is not None:
            self.open_link(found[chosen])

    def actions_now(self) -> list[Any]:
        project, ticket = self.current()
        if self.actions is None or not project:
            return []
        try:
            return self.actions.of(project, ticket)
        except (OSError, ValueError, LookupError) as error:
            self.message = str(error)
            return []

    def action_key(self, key: str) -> None:
        """a asks to take the row's first action that can run; A lists them
        all to pick one."""
        found = self.actions_now()
        if not found:
            self.message = self.message or "no action on this row"
        elif key == "A":
            self.choosing, self.choose_at, self.message = found, 0, ""
        else:
            ready = [c for c in found if c.ready]
            if ready:
                self.ask_action(ready[0])
            else:
                self.message = f"{found[0].verb}: {found[0].unavailable}"

    def ask_action(self, choice: Any) -> None:
        if not choice.ready:
            self.message = f"{choice.verb}: {choice.unavailable}"
            return
        project, ticket = self.current()
        place = (
            f"{project}/{ticket}"
            if ticket and not project.startswith("@")
            else ticket or project
        )
        arg = f" {choice.arg}" if getattr(choice, "arg", "") else ""
        self.confirming = choice
        self.message = (
            f"{choice.verb}{arg} {place}: {choice.action.what}? y does it,"
            " any other key drops it"
        )

    def choose_key(self, key: str) -> None:
        """In the A list: j and k move, a digit or Enter picks (y then does
        it), any other key closes."""
        assert self.choosing is not None
        last = min(len(self.choosing), 9) - 1
        if key in ("j", "down"):
            self.choose_at = min(self.choose_at + 1, last)
            return
        if key in ("k", "up"):
            self.choose_at = max(self.choose_at - 1, 0)
            return
        chosen = None
        if key == "enter":
            chosen = self.choose_at
        elif key.isdigit() and 1 <= int(key) <= last + 1:
            chosen = int(key) - 1
        found, self.choosing = self.choosing, None
        if chosen is not None:
            self.ask_action(found[chosen])

    def confirm_action(self, yes: bool) -> None:
        """y does the chosen action: an open one by its key, the rest
        through actions.run."""
        assert self.confirming is not None and self.actions is not None
        choice, self.confirming = self.confirming, None
        if not yes:
            self.message = "No action taken."
            return
        self.message = ""
        if choice.action.executor == "open":
            self.key(choice.action.how)
            return
        try:
            self.message = self.actions.run(choice)
        except (OSError, ValueError, LookupError) as error:
            self.message = str(error)
        self.next_refresh = 0

    def facts_now(self) -> list[tuple[str, str]]:
        project, ticket = self.current()
        if not self.facts or not project:
            return []
        try:
            return self.facts(project, ticket)
        except (OSError, ValueError):
            return []

    def current(self) -> tuple[str, str]:
        if self.view is not None and self.project is not None:
            return self.where()
        line = self.chosen_now()
        if line is not None:
            return line.project, line.ticket
        chosen = self.chosen_project()
        return (chosen.project if chosen else ""), ""

    def layout(self) -> Layout:
        self.dirty, self.size = False, self.console.size
        if self.show_help:
            text, title = (
                (LEGEND, "legend")
                if self.legend_only
                else (HELP + "\n" + LEGEND, "help")
            )
            layout, self.help_top = help_screen(
                self.console, text, self.help_top, f"track {title}"
            )
            return layout
        if self.deciding:
            return self.decisions_layout()
        note = self.note_now() if self.show_notes or self.picking else None
        self.shown_note = note
        self.shown_facts = self.facts_now() if self.show_notes else []
        message = self.message
        if self.command is not None:
            message = f":{self.command}▏"
        bar = (
            tab_bar(self.tab_list, self.tab_at)
            if self.tabs is not None and self.tab_list
            else None
        )
        if self.handing:
            message = f"hand {self.handing} and all under it to: {self.reason}▏"
        if self.view is None:
            if self.now is None and self.tabs is None:
                return overview_screen(
                    self.console,
                    self.overview,
                    self.chosen,
                    note,
                    message,
                    self.interval,
                )
            project, ticket = self.current()
            return overview_screen(
                self.console,
                [] if self.tabs is not None else self.overview,
                self.chosen,
                note,
                message,
                self.interval,
                now=self.now_lines,
                facts=self.shown_facts,
                bar=bar,
                title=f"{project}/{ticket}" if ticket else project or "plan",
                status=self.status_text,
                strip=self.strip if self.on_now() else [],
            )
        if self.asking:
            return screen(
                self.console,
                self.view,
                note,
                self.reason,
                self.interval,
                self.asking,
                bar=bar,
            )
        return screen(
            self.console,
            self.view,
            note,
            message,
            self.interval,
            bar=bar,
            facts=self.shown_facts,
        )

    def key(self, key: str) -> bool:
        """Handles one key; returns false only when the user quits."""
        self.dirty = True
        view = self.view
        # Search text and a half-typed count or g/z command go to the list,
        # so z r folds rather than refreshes.
        prefix = view.prefix if view is not None else self.prefix
        typing = (view is not None and view.searching) or prefix.active
        project, ticket = self.current()
        if self.show_help:
            self.help_key(key)
        elif self.command is not None:
            return self.command_key(key)
        elif key == ":" and not typing:
            self.command = ""
        elif self.confirming is not None:
            self.confirm_action(key == "y")
        elif self.deleting:
            self.confirm_delete(project, key == "y")
        elif self.deleting_project:
            self.confirm_delete_project(key == "y")
        elif self.handing:
            self.type_owner(key)
        elif self.asking:
            self.type_reason(project, key)
        elif self.picking is not None:
            self.pick_key(key)
        elif self.choosing is not None:
            self.choose_key(key)
        elif self.deciding:
            return self.decision_key(key)
        elif key == "?" and not typing:
            self.deciding, self.decision_at, self.message = True, 0, ""
            if self.view is None and self.tabs is not None:
                self.overview = self.survey()
        elif key in ("tab", "backtab") and not typing and self.tabs is not None:
            self.show_tab(self.tab_at + (1 if key == "tab" else -1))
        elif (
            self.tabs is not None
            and prefix.pending == "g"
            and key in ("t", "T")
            and not (view is not None and view.searching)
        ):
            # gt gT as in vim: next / previous tab, {N}gt the Nth. Digits
            # stay counts (5j), never a tab.
            count = int(prefix.count) if prefix.count else None
            prefix.count = prefix.pending = ""
            if key == "t" and count:
                if 1 <= count <= len(self.tab_list):
                    self.show_tab(count - 1)
            else:
                self.show_tab(self.tab_at + (count or 1) * (1 if key == "t" else -1))
        elif key == "W" and not typing and self.tabs is not None:
            tab = self.tab()
            if tab is not None and tab.kind == "project" and self.tabs.owner:
                self.handing, self.reason = tab.name, ""
            else:
                self.message = "W hands a project tab to another agent"
        elif key in ("e", "E") and self.edit and project and not typing:
            with self.suspend():
                try:
                    self.edit(project, ticket if key == "e" else None)
                except (OSError, ValueError) as error:
                    self.message = str(error)
            self.next_refresh = 0
        elif key == "r" and not typing:
            self.next_refresh = 0
        elif key == "c" and not typing and self.send and project:
            with self.suspend():
                try:
                    self.message = self.send(project, ticket)
                except (OSError, ValueError) as error:
                    self.message = str(error)
            self.next_refresh = 0
        elif key == "R" and not typing and self.review and project and ticket:
            with self.suspend():
                try:
                    self.message = self.review(project, ticket)
                except (OSError, ValueError) as error:
                    self.message = str(error)
            self.next_refresh = 0
        elif key == "n" and not typing:
            self.show_notes = not self.show_notes
        elif key in ("o", "O") and not typing and self.links is not None:
            self.link_key(key)
        elif key in ("a", "A") and not typing and self.actions is not None:
            self.action_key(key)
        elif view is None:
            return self.overview_key(key)
        elif key in ("C-j", "C-k") and not typing:
            self.shift(view, key == "C-j")
        elif key in STATUS_KEYS and not typing and self.status and view.selected:
            if STATUS_KEYS[key] in NEEDS_REASON:
                self.asking, self.reason = STATUS_KEYS[key], ""
            else:
                self.set_status(project, STATUS_KEYS[key], "")
        elif key == "d" and not typing and self.delete and view.selected:
            self.ask_delete(view)
        elif key in ("b", "U") and not typing and self.bury and view.selected:
            self.bury_selected(key == "b")
        elif key == "u" and not typing:
            self.undo_last()
        elif key == "B" and not typing and self.bury:
            self.bury_all(view)
        elif key == "C-b" and not typing and self.act:
            self.message = self.act("C-b", None)  # type: ignore[arg-type]
            self.next_refresh = 0
        elif key in ("escape", "backspace") and not typing and not view.query:
            if self.tabs is not None:
                self.show_tab(0)
                return True
            names = [snapshot.project for snapshot in self.overview]
            if self.project in names:
                self.chosen = len(self.now_lines) + names.index(self.project)
            self.project, self.view, self.next_refresh = None, None, 0
        else:
            folds = set(view.collapsed)
            going = view.key(key)
            if self.folds is not None and self.project is not None:
                if folds != view.collapsed:
                    self.folds.keep(self.project, view)
            return going
        return True

    def bury_selected(self, down: bool) -> None:
        """b buries the selected finished row (or unburies a buried one),
        U unburies it."""
        assert self.view is not None and self.bury is not None
        found = next(
            (t for t in self.view.snapshot.tickets if t.id == self.view.selected), None
        )
        try:
            project, ticket = self.where()
            flag = down and not (found is not None and found.buried)
            self.message = self.bury(project, ticket, flag)
            self.remember(project, ticket, flag)
        except (OSError, ValueError) as error:
            self.message = str(error)
        self.next_refresh = 0

    def bury_all(self, view: View) -> None:
        """B: buries every finished row in the tab that is not buried yet,
        each topmost one (a bury takes its finished children along); one
        u unburies them all."""
        assert self.project is not None and self.bury is not None
        rows = [
            t
            for t in view.snapshot.tickets
            if t.state in ("done", "none")
            and not t.buried
            and (t.key if t.home else not t.id.startswith("@"))
        ]
        ids = {t.id for t in rows}
        names = [
            (t.home, t.key) if t.home else (self.project, t.id)
            for t in rows
            if t.parent not in ids
        ]
        self.bury_these(names)

    def bury_these(self, names: list[tuple[str, str]]) -> None:
        """Buries each (project, ticket); u puts them all back."""
        bury = self.bury
        assert bury is not None
        if not names:
            self.message = "nothing finished to bury"
            return
        done: list[tuple[str, str]] = []
        errors: list[str] = []
        for project, ticket in names:
            try:
                bury(project, ticket, True)
                done.append((project, ticket))
            except (OSError, ValueError) as error:
                errors.append(str(error))
        if done:

            def unbury_all() -> str:
                for project, ticket in done:
                    bury(project, ticket, False)
                return f"unburied {len(done)}"

            self.undo.append(unbury_all)
        self.message = f"buried {len(done)}" + (f"; {errors[0]}" if errors else "")
        self.next_refresh = 0

    def remember(self, project: str, ticket: str, flag: bool) -> None:
        """Keeps how to undo a local bury (flag) or unbury."""
        bury = self.bury
        assert bury is not None
        self.undo.append(lambda: bury(project, ticket, not flag))

    def undo_last(self) -> None:
        """u: puts the last bury or unbury back."""
        if not self.undo:
            self.message = "nothing to undo"
            return
        try:
            self.message = f"undone: {self.undo.pop()()}"
        except (OSError, ValueError) as error:
            self.message = str(error)
        self.next_refresh = 0

    def ask_delete(self, view: View) -> None:
        leaves = [t.id for t in view.snapshot.tickets if t.parent == view.selected]
        project, self.deleting = self.where()
        if project.startswith("@"):
            self.deleting, self.message = "", "b buries a remote item; d is for plans"
            return
        self.message = (
            f"Delete {view.selected}"
            + (f" with {', '.join(leaves)}" if leaves else "")
            + " and their notes? y/n"
        )

    def confirm_delete(self, project: str, yes: bool) -> None:
        ticket, self.deleting = self.deleting, ""
        self.message = ""
        if not yes or self.delete is None or self.view is None:
            return
        try:
            self.delete(project, ticket)
            self.view.reconcile(self.load_view())
        except (OSError, ValueError) as error:
            self.message = str(error)

    def ask_delete_project(self) -> None:
        chosen = self.chosen_project()
        if chosen is None:
            return
        count = len(chosen.tickets)
        self.deleting_project = chosen.project
        self.message = (
            f"Delete project {chosen.project} with {count} "
            f"ticket{'s' if count != 1 else ''} and its notes? y/n"
        )

    def confirm_delete_project(self, yes: bool) -> None:
        name, self.deleting_project = self.deleting_project, ""
        self.message = ""
        if not yes or self.delete_project is None:
            return
        try:
            self.delete_project(name)
            self.overview = self.survey()
            self.chosen = max(0, min(self.chosen, self.last_entry()))
        except (OSError, ValueError) as error:
            self.message = str(error)

    def help_key(self, key: str) -> None:
        """j and k scroll the list; any other key closes it."""
        steps = {"j": 1, "down": 1, "k": -1, "up": -1, "page-down": 10, "page-up": -10}
        if key in steps:
            self.help_top = max(0, self.help_top + steps[key])
        else:
            self.show_help = False

    def command_key(self, key: str) -> bool:
        """Types a : command; Enter runs it. False only when it quits."""
        assert self.command is not None
        if key == "enter":
            command, self.command = self.command.strip(), None
            if command in ("h", "help", "l", "legend"):
                self.show_help, self.help_top = True, 0
                self.legend_only = command in ("l", "legend")
            elif command in ("q", "q!", "qa"):
                return False
            elif command:
                self.message = f"Not a command: {command}"
        elif key in ("escape", "ctrl-c"):
            self.command = None
        elif key == "backspace":
            self.command = self.command[:-1] if self.command else None
        elif len(key) == 1 and key.isprintable():
            self.command += key
        return True

    def type_owner(self, key: str) -> None:
        """Types the agent W hands the tab to; Enter hands it over."""
        if key == "enter":
            name, self.handing = self.handing, ""
            try:
                assert self.tabs is not None and self.tabs.owner is not None
                self.message = self.tabs.owner(name, self.reason.strip())
            except (OSError, ValueError) as error:
                self.message = str(error)
            self.next_refresh = 0
        elif key in ("escape", "ctrl-c"):
            self.handing = ""
        elif key == "backspace":
            self.reason = self.reason[:-1]
        elif len(key) == 1 and key.isprintable():
            self.reason += key

    def type_reason(self, project: str, key: str) -> None:
        if key == "enter" and self.reason.strip():
            status, self.asking = self.asking, ""
            self.set_status(project, status, self.reason)
        elif key in ("escape", "ctrl-c"):
            self.asking = ""
        elif key == "backspace":
            self.reason = self.reason[:-1]
        elif len(key) == 1 and key.isprintable():
            self.reason += key

    def set_status(self, project: str, status: str, reason: str) -> None:
        if self.status is None or self.view is None:
            return
        try:
            project, ticket = self.where()
            if project.startswith("@"):
                raise ValueError("a remote item keeps the forge's state")
            self.status(project, ticket, status, reason)
            self.view.reconcile(self.load_view())
            self.message = ""
        except (OSError, ValueError) as error:
            self.message = str(error)

    def overview_key(self, key: str) -> bool:
        last = self.last_entry()
        if key in ("q", "ctrl-c") and not self.prefix.active:
            return False
        line = self.chosen_now()
        if key == "u" and not self.prefix.active:
            self.undo_last()
            return True
        if key in ("b", "U") and line is not None and not line.remote and self.bury:
            if not self.prefix.active and line.ticket:
                try:
                    flag = key == "b" and not line.buried
                    self.message = self.bury(line.project, line.ticket, flag)
                    self.remember(line.project, line.ticket, flag)
                except (OSError, ValueError) as error:
                    self.message = str(error)
                self.next_refresh = 0
                return True
        if key == "U" and line is not None and line.remote and self.act:
            if line.buried and not self.prefix.active:
                key = "b"  # b on a buried line unburies it
        if key == "B" and not self.prefix.active and self.bury:
            self.bury_these(
                [
                    (n.project, n.ticket)
                    for n in self.now_lines
                    if n.finished and not n.buried and n.ticket
                ]
            )
            return True
        if key in ("b", "C-b") and not self.prefix.active and self.act:
            if key == "C-b" or (line is not None and line.remote):
                try:
                    self.message = self.act(key, line)  # type: ignore[arg-type]
                    if key == "b" and line is not None:
                        act = self.act
                        # A remote bury toggles: doing it again undoes it.
                        self.undo.append(lambda: act("b", line))
                except (OSError, ValueError) as error:
                    self.message = str(error)
                self.next_refresh = 0
            return True
        if key == "d" and not self.prefix.active:
            if self.delete_project and self.chosen_project():
                self.ask_delete_project()
            return True
        parsed = self.prefix.feed(key)
        if parsed is None:
            return True
        count, key = parsed
        session = self.chosen_strip() if self.on_now() else None
        if session is not None and self.sessions is not None and key in ("enter", "gw"):
            # Enter or gw on a session line selects its tmux window.
            try:
                self.message = self.sessions.goto(session)
            except OSError as error:
                self.message = str(error)
            return True
        if key in ("j", "down", "+"):
            self.chosen = min(self.chosen + (count or 1), last)
        elif key in ("k", "up", "-"):
            self.chosen = max(self.chosen - (count or 1), 0)
        elif key in ("gg", "home"):
            self.chosen = min((count or 1) - 1, last)
        elif key in ("G", "end"):
            self.chosen = min(count - 1, last) if count else last
        elif key in ("]r", "[r"):
            marked = [
                i for i, ln in enumerate(self.now_lines) if ln.review or ln.replied
            ]
            found = hop(marked, self.chosen, key == "]r", count or 1)
            if found is None:
                self.message = "nothing ready for your review"
            else:
                self.chosen = found
        elif key in ("enter", "l", "right", " "):
            line, chosen = self.chosen_now(), self.chosen_project()
            try:
                if line is not None and (line.more or line.run):
                    if line.run:
                        self.unfolded.discard(line.run)
                        self.chosen -= sum(
                            ln.run == line.run for ln in self.now_lines[: self.chosen]
                        )
                    else:
                        self.unfolded.add(f"{line.group}|{line.label}")
                    self.refold()
                elif line is not None and self.tabs is not None and self.tab_at == 0:
                    self.jump(line)
                elif line is not None and line.remote:
                    self.message = "o opens it, O picks a link, b buries it"
                elif line is not None:
                    self.open(line.project)
                    if line.ticket and self.view is not None:
                        self.view.selected = line.ticket
                        self.view.reconcile(self.view.snapshot)
                elif chosen is not None:
                    self.open(chosen.project)
            except (OSError, ValueError) as error:
                self.message = str(error)
        return True

    def shift(self, view: View, down: bool) -> None:
        """Moves the selected ticket past its next (or previous) sibling."""
        if self.move is None or self.project is None or view.query:
            return
        lookup = {ticket.id: ticket for ticket in view.snapshot.tickets}
        if view.selected not in lookup or lookup[view.selected].home:
            return
        parent = lookup[view.selected].parent
        siblings = [t.id for t in view.snapshot.tickets if t.parent == parent]
        index = siblings.index(view.selected) + (1 if down else -1)
        if not 0 <= index < len(siblings):
            return
        try:
            self.move(
                self.project,
                view.selected,
                "after" if down else "before",
                siblings[index],
            )
            view.reconcile(self.load_view())
        except (OSError, ValueError) as error:
            self.message = str(error)

    def decisions(self) -> list[Decision]:
        """The project's decisions, or on the project list every project's."""
        if self.view is not None:
            return ordered(list(self.view.snapshot.decisions))
        return ordered([d for s in self.overview for d in s.decisions])

    def decisions_layout(self) -> Layout:
        decisions = self.decisions()
        self.decision_at = max(0, min(self.decision_at, len(decisions) - 1))
        current = decisions[self.decision_at] if decisions else None
        prompt = None
        if self.reply_text is not None and current is not None:
            prompt = f"{current.id} reply: {self.reply_text}"
        layout, self.decision_back = decisions_screen(
            self.console,
            self.project or "all",
            decisions,
            self.decision_at,
            self.message,
            self.view is None,
            prompt,
            self.decision_back,
        )
        return layout

    def decision_key(self, key: str) -> bool:
        """j k move, PgUp PgDn scroll the messages, c types a reply, ? or Esc
        go back."""
        decisions = self.decisions()
        self.decision_at = max(0, min(self.decision_at, len(decisions) - 1))
        current = decisions[self.decision_at] if decisions else None
        if self.reply_text is not None:
            if key == "enter" and self.reply_text.strip() and current:
                text, self.reply_text = self.reply_text, None
                self.reply_to(current, text)
            elif key in ("escape", "ctrl-c"):
                self.reply_text = None
            elif key == "backspace":
                self.reply_text = self.reply_text[:-1]
            elif len(key) == 1 and key.isprintable():
                self.reply_text += key
            return True
        if key == "ctrl-c":
            return False
        if key in ("?", "q", "escape", "backspace"):
            # q leaves the list for the view it came from, as Esc does.
            self.deciding, self.message = False, ""
        elif key in ("j", "down"):
            self.decision_at = min(self.decision_at + 1, max(0, len(decisions) - 1))
            self.decision_back = 0
        elif key in ("k", "up"):
            self.decision_at = max(self.decision_at - 1, 0)
            self.decision_back = 0
        elif key in ("page-up", "page-down"):
            step = 10 if key == "page-up" else -10
            self.decision_back = max(0, self.decision_back + step)
        elif key == "c" and self.reply and current and current.status == "open":
            self.reply_text, self.message = "", ""
        return True

    def reply_to(self, decision: Decision, text: str) -> None:
        if self.reply is None:
            return
        try:
            self.reply(decision.id, text)
            self.message = ""
        except (OSError, ValueError) as error:
            self.message = str(error)
        self.next_refresh = 0
        # The reply greys it and the list reorders once it loads; stay on it.
        self.reload_if_due()
        ids = [d.id for d in self.decisions()]
        if decision.id in ids:
            self.decision_at = ids.index(decision.id)


def settled(snapshot: Snapshot) -> set[str]:
    """The fold defaults: a group drawn dim, or with nothing live below,
    starts folded."""
    from .render import dim

    tickets = snapshot.tickets
    live: set[str] = set()
    lookup = {t.id: t for t in tickets}
    for ticket in tickets:
        if ticket.leaf and ticket.whose is not None and ticket.whose.live:
            at = ticket.parent
            while at and at not in live:
                live.add(at)
                at = lookup[at].parent if at in lookup else ""
    return {t.id for t in tickets if not t.leaf and (t.id not in live or dim(t))}
