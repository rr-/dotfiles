from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import io
import json
import os
import pty
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from rich.cells import cell_len
from rich.console import Console

import support  # noqa: F401  (keeps the real ~/.config/track out)

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"
sys.path.insert(0, str(ROOT))
from track.tui import render as track_ui  # noqa: E402
from track.tui.app import AGES_EVERY, App  # noqa: E402
from track.tui.model import Snapshot, Ticket, View  # noqa: E402
from track.tui.render import (  # noqa: E402
    PLAIN,
    note_lines,
    overview_screen,
    screen,
    summary,
    task_table,
)
from track.tui.terminal import Keys  # noqa: E402


def ticket(
    name: str,
    parent: str = "",
    depth: int = 0,
    leaf: bool = True,
    state: str = "todo",
    item: str = "Work",
) -> Ticket:
    return Ticket(
        name,
        parent,
        depth,
        state,
        item,
        "M",
        leaf,
        False,
        2 if state == "done" else 0,
        2,
    )


def snapshot() -> Snapshot:
    return Snapshot(
        "demo",
        [
            ticket("root", leaf=False, state="wip"),
            ticket("child", "root", 1, False, "wip"),
            ticket("leaf", "child", 2, state="wip"),
            ticket("other", "root", 1),
        ],
        0,
        4,
    )


def footer(console: Console, app: App) -> str:
    console.file = io.StringIO()
    console.print(app.layout())
    return console.file.getvalue().splitlines()[-1]


class ViewTests(unittest.TestCase):
    def test_fold_and_navigation_keep_descendants_with_parents(self) -> None:
        view = View(snapshot())
        view.reconcile(view.snapshot)
        self.assertEqual(view.selected, "root")
        view.key("right")
        self.assertEqual(view.selected, "child")
        view.key("left")
        self.assertEqual(
            [task.id for task in view.visible()], ["root", "child", "other"]
        )
        view.key("right")
        view.key("right")
        self.assertEqual(view.selected, "leaf")
        for key in "zM":
            view.key(key)
        self.assertEqual(view.selected, "root")
        for key in "zR":
            view.key(key)
        self.assertEqual(len(view.visible()), 4)
        view.key("G")
        self.assertEqual(view.selected, "other")
        for key in "gg":
            view.key(key)
        self.assertEqual(view.selected, "root")
        self.assertFalse(view.key("q"))

    def test_refresh_preserves_selection_by_id_and_handles_deleted_tasks(self) -> None:
        initial = snapshot()
        view = View(initial, selected="leaf")
        changed = dataclasses.replace(
            initial,
            tickets=[
                initial.tickets[0],
                ticket("new", "root", 1),
                *initial.tickets[1:],
            ],
        )
        view.reconcile(changed)
        self.assertEqual(view.selected, "leaf")
        changed = dataclasses.replace(
            changed, tickets=[task for task in changed.tickets if task.id != "leaf"]
        )
        view.reconcile(changed)
        self.assertEqual(view.selected, "child")
        view.reconcile(Snapshot("demo", [], 0, 0))
        self.assertEqual(view.selected, "")
        self.assertEqual(view.window(3), [])

    def test_search_reveals_matching_descendants_and_ancestors(self) -> None:
        view = View(snapshot(), collapsed={"root"})
        view.key("/")
        for char in "leaf":
            view.key(char)
        self.assertEqual(
            [task.id for task in view.visible()], ["root", "child", "leaf"]
        )
        view.key("enter")
        view.key("escape")
        self.assertEqual([task.id for task in view.visible()], ["root"])
        view.key("/")
        view.key("z")
        self.assertEqual(view.visible(), [])
        view.key("backspace")
        self.assertEqual([task.id for task in view.visible()], ["root"])

    def test_window_scrolls_to_selected_task(self) -> None:
        view = View(snapshot(), selected="other")
        self.assertEqual([task.id for task in view.window(2)], ["leaf", "other"])
        view.key("g")
        view.key("g")
        self.assertEqual([task.id for task in view.window(2)], ["root", "child"])

    def test_zt_zz_zb_scroll_like_vim(self) -> None:
        tickets = [ticket(f"t{n}") for n in range(10)]
        view = View(Snapshot("demo", tickets, 0, 10), selected="t5")
        view.window(4)

        def keys(typed: str) -> list[str]:
            for key in typed:
                view.key(key)
            return [task.id for task in view.window(4)]

        self.assertEqual(keys("zt"), ["t5", "t6", "t7", "t8"])
        self.assertEqual(keys("zb"), ["t2", "t3", "t4", "t5"])
        self.assertEqual(keys("zz"), ["t4", "t5", "t6", "t7"])
        self.assertEqual(view.selected, "t5")

    def test_rich_columns_align_with_wide_text_and_literal_markup(self) -> None:
        tasks = [
            ticket("a", item="日本語 [red]literal[/red]"),
            ticket("long-task-id", item="Latin text"),
            ticket("b", "a", 1),
        ]
        for width in (80, 120):
            output = io.StringIO()
            console = Console(theme=PLAIN, file=output, width=width, color_system=None)
            console.print(task_table(tasks))
            lines = output.getvalue().splitlines()
            self.assertTrue(all(cell_len(line) <= width for line in lines))
            self.assertIn("[red]literal[/red]", output.getvalue())
            self.assertNotIn("Task", output.getvalue())
            wide = next(line for line in lines if "日本語" in line)
            latin = next(line for line in lines if "Latin text" in line)
            self.assertEqual(
                cell_len(wide[: wide.index("日本語")]),
                cell_len(latin[: latin.index("Latin text")]),
            )
            self.assertTrue(latin.startswith("⚪"))

    def test_layout_fits_small_and_large_terminals_and_scrolls_notes(self) -> None:
        for width, height in ((60, 18), (80, 24), (140, 40)):
            output = io.StringIO()
            console = Console(
                theme=PLAIN,
                file=output,
                width=width,
                height=height,
                color_system=None,
            )
            view = View(snapshot(), selected="leaf")
            console.print(
                screen(
                    console, view, "# Evidence\n\n" + "Details. " * 200, "Updated", 1
                )
            )
            self.assertTrue(
                all(cell_len(line) <= width for line in output.getvalue().splitlines())
            )
            self.assertLessEqual(len(output.getvalue().splitlines()), height)
        output = io.StringIO()
        console = Console(file=output, width=30, color_system=None)
        console.print(
            note_lines(console, "\n\n".join(f"line {i}" for i in range(40)), 30, 50, 3)
        )
        self.assertLessEqual(len(output.getvalue().splitlines()), 3)

    def test_the_side_panel_heads_with_the_full_title(self) -> None:
        words = [f"word{i}" for i in range(40)]
        state = Snapshot(
            "demo", [ticket("long", item=" ".join(words)), ticket("b")], 0, 2
        )
        for width in (60, 140):
            output = io.StringIO()
            console = Console(
                theme=PLAIN, file=output, width=width, height=40, color_system=None
            )
            console.print(
                screen(console, View(state, selected="long"), "Notes.", "", 1)
            )
            lines = output.getvalue().splitlines()
            self.assertTrue(all(cell_len(line) <= width for line in lines), width)
            panel = " ".join(
                line.split("│")[-2] for line in lines if line.count("│") >= 2
            ).split()
            # Every word, in order, over several lines, before the notes.
            self.assertEqual(panel[: len(words)], words)
            self.assertEqual(panel[len(words)], "Notes.")
            self.assertGreater(
                sum("word" in line.split("│")[-2] for line in lines if "│" in line), 1
            )
        # The plan, with no ticket selected, gets no title.
        output = io.StringIO()
        console = Console(
            theme=PLAIN, file=output, width=60, height=20, color_system=None
        )
        console.print(screen(console, View(state, selected=""), "Plan.", "", 1))
        self.assertNotIn("word0", output.getvalue().split("╭")[1])

    def test_scrolling_keeps_item_column_in_place(self) -> None:
        tasks = [
            ticket("short", item="FirstItem"),
            ticket("long-task-id", item="LastItem"),
        ]
        positions: list[int] = []
        for task in tasks:
            output = io.StringIO()
            console = Console(theme=PLAIN, file=output, width=100, color_system=None)
            console.print(task_table([task], sizing_tickets=tasks))
            line = output.getvalue().splitlines()[0]
            positions.append(cell_len(line[: line.index(task.item)]))
        self.assertEqual(positions[0], positions[1])

    def test_short_columns_fit_narrow_lists(self) -> None:
        tasks = [
            dataclasses.replace(
                ticket("a-rather-long-id", item="Title " * 20), notes=True
            ),
            dataclasses.replace(ticket("b", item="Short"), notes=True),
        ]
        for width in (20, 30, 50):
            output = io.StringIO()
            console = Console(theme=PLAIN, file=output, width=width, color_system=None)
            console.print(task_table(tasks, compact=True))
            for line in output.getvalue().splitlines():
                self.assertLessEqual(cell_len(line), width)
                self.assertTrue(line.startswith("⚪"))
                self.assertTrue(line.rstrip().endswith("M 🗒"))

    def test_a_status_follows_its_title_in_the_list(self) -> None:
        tasks = [
            dataclasses.replace(ticket("a", item="Port"), status="4/9 pass · PR open"),
            ticket("b", item="Other"),
        ]
        output = io.StringIO()
        console = Console(theme=PLAIN, file=output, width=80, color_system=None)
        console.print(task_table(tasks))
        lines = output.getvalue().splitlines()
        self.assertIn("Port  4/9 pass · PR open", lines[0])
        self.assertNotIn("·", lines[1])

    def test_hidden_ids_size_the_column_whatever_shows(self) -> None:
        hidden = ticket("a-very-long-hidden-id", "root", 1)
        root = ticket("root", leaf=False, item="Root title of forty cells, roughly...")
        tasks = [root, hidden]

        def item_column(width: int, shown: list | None = None) -> int:
            output = io.StringIO()
            console = Console(theme=PLAIN, file=output, width=width, color_system=None)
            console.print(
                task_table(
                    [root],
                    compact=True,
                    sizing_tickets=tasks,
                    shown_tickets=shown or [root],
                )
            )
            line = output.getvalue().splitlines()[0]
            return cell_len(line[: line.index("Root")])

        # Room for both: the column holds still for the hidden id.
        self.assertEqual(item_column(120), 3 + track_ui.id_width(tasks) + 1)
        # Narrow, the title is trimmed rather than the column moving with
        # what is folded: the view never jitters.
        self.assertEqual(item_column(50), item_column(50, tasks))

    def test_project_summary_pads_names_by_terminal_cells(self) -> None:
        positions: list[int] = []
        for name in ("日本語", "latin"):
            text = summary(Snapshot(name, [], 0, 0), name_width=6).plain
            positions.append(cell_len(text[: text.index("[")]))
        self.assertEqual(positions, [7, 7])

    def test_key_reader_decodes_arrows_multiple_keys_and_unicode(self) -> None:
        read_fd, write_fd = os.pipe()
        try:
            os.write(write_fd, "\x1b[Bjk日\x7f\r".encode())
            reader = Keys(read_fd)
            self.assertEqual(
                [reader.read(0) for _ in range(6)],
                ["down", "j", "k", "日", "backspace", "enter"],
            )
            self.assertEqual(reader.read(0), "")
        finally:
            os.close(read_fd)
            os.close(write_fd)

    def test_key_reader_decodes_alt_and_ctrl_keys(self) -> None:
        read_fd, write_fd = os.pipe()
        try:
            os.write(write_fd, b"\x1bw\x1bD\n\x0b")
            reader = Keys(read_fd)
            self.assertEqual(
                [reader.read(0) for _ in range(4)], ["M-w", "M-D", "C-j", "C-k"]
            )
            os.write(write_fd, b"\x1b")
            self.assertEqual(reader.read(0), "escape")
        finally:
            os.close(read_fd)
            os.close(write_fd)

    def test_cli_rejects_invalid_refresh_and_old_subcommands(self) -> None:
        for command in (
            ["--refresh", "nan"],
            ["--refresh", "0"],
            ["th02", "set", "x", "done"],
        ):
            result = subprocess.run(
                [sys.executable, str(BIN / "track"), *command],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)

    def test_overview_lists_projects_and_shows_broken_ones(self) -> None:
        snapshots = [snapshot(), Snapshot("broken", [], 0, 0, error="no table")]
        for width, height in ((60, 18), (140, 40)):
            output = io.StringIO()
            console = Console(
                theme=PLAIN,
                file=output,
                width=width,
                height=height,
                color_system=None,
            )
            console.print(overview_screen(console, snapshots, 1, "# plan", "", 1))
            text = output.getvalue()
            self.assertIn("demo", text)
            self.assertIn("✗ no table", text)
            self.assertLessEqual(len(text.splitlines()), height)


class AppTests(unittest.TestCase):
    def test_z_folds_by_level_like_vim(self) -> None:
        view = View(snapshot(), selected="root")

        def keys(text: str) -> list[str]:
            for key in text:
                view.key(key)
            return [t.id for t in view.visible()]

        self.assertEqual(keys("zM"), ["root"])
        self.assertEqual(keys("zr"), ["root", "child", "other"])
        self.assertEqual(keys("zr"), ["root", "child", "leaf", "other"])
        self.assertEqual(keys("2zm"), ["root"])
        self.assertEqual(keys("zR"), ["root", "child", "leaf", "other"])
        view.selected = "leaf"
        self.assertEqual(keys("zc"), ["root", "child", "other"])
        self.assertEqual(view.selected, "child")
        self.assertEqual(keys("za"), ["root", "child", "leaf", "other"])

    def test_capital_j_and_k_jump_between_siblings(self) -> None:
        view = View(snapshot(), selected="child")
        view.key("J")
        self.assertEqual(view.selected, "other")  # past child's leaf
        view.key("K")
        self.assertEqual(view.selected, "child")
        view.key("K")
        self.assertEqual(view.selected, "root")  # the first: up to the parent
        view.selected = "leaf"
        view.key("J")
        self.assertEqual(view.selected, "other")  # the last: the parent's next
        view.selected = "root"
        view.key("2")
        view.key("J")
        self.assertEqual(view.selected, "root")  # nothing after it

    def test_counts_move_like_vim(self) -> None:
        view = View(snapshot(), selected="root")
        for keys, selected in (
            ("2j", "leaf"),
            ("k", "child"),
            ("G", "other"),
            ("gg", "root"),
            ("3G", "leaf"),
            ("2gg", "child"),
            ("-", "root"),
            ("9j", "other"),
            ("5k", "root"),
        ):
            for key in keys:
                view.key(key)
            self.assertEqual(view.selected, selected, keys)
        view.key("1")
        self.assertTrue(view.prefix.active)
        view.key("escape")
        self.assertFalse(view.prefix.active)
        view.key("j")
        self.assertEqual(view.selected, "child")

    def test_prefixes_keep_app_keys_for_the_list(self) -> None:
        console = Console(file=io.StringIO(), color_system=None)
        app = App(
            console,
            1,
            lambda: ["demo"],
            lambda name: snapshot(),
            lambda name, ticket: "",
            None,
            None,
        )
        app.open("demo")
        assert app.view is not None
        app.view.collapsed.add("root")
        app.next_refresh = 99.0
        for key in "zr":
            app.key(key)
        self.assertEqual(app.next_refresh, 99.0)  # no refresh
        self.assertNotIn("root", app.view.collapsed)

    def test_a_new_note_redraws_without_a_plan_change(self) -> None:
        console = Console(theme=PLAIN, file=io.StringIO(), width=80, height=20)
        notes = {"leaf": "# demo/leaf\n"}
        app = App(
            console,
            1,
            lambda: ["demo"],
            lambda name: snapshot(),
            lambda name, ticket: notes.get(ticket, ""),
            None,
            None,
        )
        app.open("demo")
        assert app.view is not None
        app.view.selected = "leaf"
        app.layout()
        app.next_refresh = 0
        app.reload_if_due()
        self.assertFalse(app.dirty)
        notes["leaf"] = "# demo/leaf\n\n**Status:** 4/9 pass\n"
        app.next_refresh = 0
        app.reload_if_due()
        self.assertTrue(app.dirty)

    def stamped_app(self) -> tuple[App, list[int], list[str]]:
        """An open App whose looks are counted, under a stamp the test sets."""
        loads: list[int] = []
        stamp = ["a"]

        def load(name: str) -> Snapshot:
            loads.append(1)
            return snapshot()

        app = App(
            Console(file=io.StringIO(), color_system=None),
            1,
            lambda: ["demo"],
            load,
            lambda name, ticket: "",
            None,
            None,
            stamp=lambda: stamp[0],
        )
        app.open("demo")
        app.next_refresh = 0
        app.reload_if_due()  # the first look, as the loop's
        loads.clear()
        return app, loads, stamp

    def test_an_unchanged_stamp_skips_the_look(self) -> None:
        app, loads, stamp = self.stamped_app()
        app.next_refresh = 1.0  # due, not asked
        app.reload_if_due()
        self.assertEqual(loads, [])
        self.assertGreater(app.next_refresh, 1.0)  # checks again an interval on
        stamp[0] = "b"
        app.next_refresh = 1.0
        app.reload_if_due()
        self.assertEqual(loads, [1])

    def test_a_key_that_asks_looks_whatever_the_stamp(self) -> None:
        app, loads, stamp = self.stamped_app()
        app.next_refresh = 0
        app.reload_if_due()
        self.assertEqual(loads, [1])

    def test_ages_look_again_after_a_while_unchanged(self) -> None:
        app, loads, stamp = self.stamped_app()
        app.looked -= AGES_EVERY
        app.next_refresh = 1.0
        app.reload_if_due()
        self.assertEqual(loads, [1])

    def test_without_a_stamp_every_interval_looks(self) -> None:
        loads: list[int] = []
        app = App(
            Console(file=io.StringIO(), color_system=None),
            1,
            lambda: ["demo"],
            lambda name: loads.append(1) or snapshot(),
            lambda name, ticket: "",
            None,
            None,
        )
        app.open("demo")
        for _ in range(2):
            app.next_refresh = 1.0
            app.reload_if_due()
        self.assertEqual(len(loads), 3)

    def test_a_failed_look_tries_again_at_the_next_interval(self) -> None:
        app, loads, stamp = self.stamped_app()
        app.load = lambda name: (_ for _ in ()).throw(OSError("busy"))
        stamp[0] = "b"
        app.next_refresh = 1.0
        app.reload_if_due()
        self.assertIn("Refresh failed", app.message)
        app.load = lambda name: loads.append(1) or snapshot()
        app.next_refresh = 1.0
        app.reload_if_due()
        self.assertEqual((loads, app.message), ([1], ""))

    def test_d_deletes_only_after_y(self) -> None:
        deleted: list[str] = []
        console = Console(file=io.StringIO(), color_system=None)
        app = App(
            console,
            1,
            lambda: ["demo"],
            lambda name: snapshot(),
            lambda name, ticket: "",
            None,
            None,
            lambda name, ticket: deleted.append(ticket),
        )
        app.open("demo")
        assert app.view is not None
        app.key("d")
        self.assertIn("Delete root with child", app.message)
        app.key("j")  # anything but y says no, and does nothing else
        self.assertEqual((deleted, app.view.selected, app.message), ([], "root", ""))
        app.key("d")
        app.key("y")
        self.assertEqual(deleted, ["root"])

    def test_d_on_the_project_list_removes_the_project_after_y(self) -> None:
        names = ["demo", "other"]
        console = Console(file=io.StringIO(), color_system=None)
        app = App(
            console,
            1,
            lambda: list(names),
            lambda name: dataclasses.replace(snapshot(), project=name),
            lambda name, ticket: "",
            None,
            None,
            delete_project=names.remove,
        )
        app.overview = app.survey()
        app.key("j")
        app.key("d")
        self.assertIn("Delete project other with 4 tickets", app.message)
        app.key("n")
        self.assertEqual((names, app.message, app.view), (["demo", "other"], "", None))
        app.key("d")
        app.key("y")
        self.assertEqual(names, ["demo"])
        self.assertEqual(([s.project for s in app.overview], app.chosen), (["demo"], 0))

    def test_alt_keys_set_the_status_and_ask_why_for_hold(self) -> None:
        changed: list[tuple[str, str, str]] = []

        def status(name: str, ticket: str, state: str, reason: str) -> None:
            if ticket == "root":
                raise ValueError("root: a group's status comes from its leaves")
            changed.append((ticket, state, reason))

        console = Console(file=io.StringIO(), color_system=None)
        app = App(
            console,
            1,
            lambda: ["demo"],
            lambda name: snapshot(),
            lambda name, ticket: "",
            None,
            None,
            status=status,
        )
        app.open("demo")
        assert app.view is not None
        app.key("M-d")
        self.assertIn("comes from its leaves", app.message)
        app.key("G")
        app.key("M-w")
        self.assertEqual(changed, [("other", "agent", "")])
        app.key("M-h")
        for key in "jk":  # typed into the reason, not moving
            app.key(key)
        app.key("escape")
        self.assertEqual((len(changed), app.view.selected), (1, "other"))
        app.key("M-h")
        app.key("enter")  # no reason yet: keeps asking
        for key in "waits on review":
            app.key(key)
        app.key("enter")
        self.assertEqual(changed[-1], ("other", "hold", "waits on review"))
        self.assertEqual(app.asking, "")

    def test_colon_h_shows_the_keys_and_colon_q_quits(self) -> None:
        console = Console(file=io.StringIO(), color_system=None, width=100, height=12)
        app = App(
            console,
            1,
            lambda: ["demo"],
            lambda name: snapshot(),
            lambda name, ticket: "",
            None,
            None,
        )
        app.open("demo")
        for key in ":x":
            app.key(key)
        self.assertIn(":x▏", footer(console, app))
        app.key("enter")
        self.assertIn("Not a command: x", footer(console, app))
        for key in [":", "h", "enter"]:
            app.key(key)
        console.print(app.layout())
        self.assertIn("movement", console.file.getvalue())
        app.key("j")
        app.key("G")  # closes the list, and does nothing else
        assert app.view is not None
        self.assertEqual((app.show_help, app.view.selected), (False, "root"))
        self.assertIn(":h help", footer(console, app))
        for key in ":q":
            app.key(key)
        self.assertFalse(app.key("enter"))

    def test_capital_r_reviews_the_item_in_a_suspended_terminal(self) -> None:
        reviewed: list[tuple[str, str]] = []
        suspends: list[str] = []
        console = Console(file=io.StringIO(), color_system=None, width=140)

        def review(name: str, ticket: str) -> str:
            reviewed.append((name, ticket))
            return f"{ticket}: approved, landing"

        app = App(
            console,
            1,
            lambda: ["demo"],
            lambda name: snapshot(),
            lambda name, ticket: "",
            None,
            None,
            review=review,
        )

        @contextlib.contextmanager
        def suspend():
            suspends.append("in")
            yield
            suspends.append("out")

        app.suspend = suspend
        app.open("demo")
        app.view.selected = "leaf"  # type: ignore[union-attr]
        app.key("R")
        self.assertEqual(reviewed, [("demo", "leaf")])
        self.assertEqual(suspends, ["in", "out"])
        self.assertEqual(app.message, "leaf: approved, landing")

    def test_shift_moves_past_siblings_only(self) -> None:
        moves: list[tuple[str, ...]] = []
        console = Console(file=io.StringIO(), color_system=None)
        app = App(
            console,
            1,
            lambda: ["demo"],
            lambda name: snapshot(),
            lambda name, ticket: "",
            None,
            lambda *move: moves.append(move),
        )
        app.open("demo")
        assert app.view is not None
        app.view.selected = "child"
        app.key("C-j")
        app.key("C-k")
        self.assertEqual(
            moves,
            [("demo", "child", "after", "other")],
        )
        self.assertEqual(app.view.selected, "child")

    def test_n_toggles_the_notes_panel(self) -> None:
        asked: list[str] = []
        output = io.StringIO()
        console = Console(
            theme=PLAIN, file=output, width=140, height=20, color_system=None
        )
        app = App(
            console,
            1,
            lambda: ["demo"],
            lambda name: snapshot(),
            lambda name, ticket: asked.append(ticket) or "# Secret note",
            None,
            None,
        )
        app.open("demo")
        console.print(app.layout())
        self.assertIn("Secret note", output.getvalue())
        app.key("n")
        asked.clear()
        output.truncate(0)
        console.print(app.layout())
        self.assertNotIn("Secret note", output.getvalue())
        self.assertEqual(asked, [])
        app.key("n")
        output.truncate(0)
        console.print(app.layout())
        self.assertIn("Secret note", output.getvalue())

    def test_styles_follow_the_desktop_theme(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "theme"
            (root / "light.track.rich.ini").write_text(
                "[styles]\ntrack.selected = #000000 on #dcdcdc\n"
            )
            (root / "dark.track.rich.ini").write_text(
                "[styles]\ntrack.selected = #eeeeee on #262626\n"
            )
            marker.write_text("light\n")
            with (
                patch.object(track_ui, "THEME_MARKER", marker),
                patch.object(track_ui, "THEME_DIR", root),
            ):
                console = Console(file=io.StringIO())
                styles = track_ui.Styles(console)
                light = console.get_style("track.selected")
                self.assertEqual(light.bgcolor.triplet.hex, "#dcdcdc")
                self.assertFalse(styles.follow())
                marker.write_text("dark\n")
                self.assertTrue(styles.follow())
                self.assertEqual(
                    console.get_style("track.selected").bgcolor.triplet.hex, "#262626"
                )
                self.assertEqual(track_ui.code_theme, "ansi_dark")
                marker.unlink()
                self.assertTrue(styles.follow())
                self.assertIn("underline", str(console.get_style("track.selected")))


class LinkKeyTests(unittest.TestCase):
    """o and O on any row: a project's ticket, and a line of NOW."""

    def app(self, opened: list[str], asked: list[tuple[str, str]]) -> App:
        from track.links import ATTACHED, CHILD, OWN, Link, main
        from track.tui.app import Links
        from track.tui.model import NowLine

        found = [
            Link("https://x/pr/2", "pr 2 done", CHILD),
            Link("https://x/pr/3", "pr 3", CHILD, live=True),
            Link("https://doc", "", ATTACHED),
        ]

        def of(name: str, ticket: str) -> list[Link]:
            asked.append((name, ticket))
            if name.startswith("@"):
                return [Link("https://issue/1", "ENT-1", OWN)]
            return found if ticket == "leaf" else []

        line = NowLine("🔴", "nh", "@nh-linear", "ENT-1", "t", "1d", url="u")
        console = Console(file=io.StringIO(), color_system=None, width=140)
        return App(
            console,
            1,
            lambda: ["demo"],
            lambda name: snapshot(),
            lambda name, ticket: "the notes",
            None,
            None,
            now=lambda identity: [line],
            links=Links(of, main, opened.append),
        )

    def test_o_opens_the_main_link_and_o_picks(self) -> None:
        opened: list[str] = []
        app = self.app(opened, [])
        app.open("demo")
        assert app.view is not None
        app.view.selected = "leaf"
        self.assertIn("**Links**", app.note_now())
        self.assertIn("2. pr 3 `https://x/pr/3`", app.note_now())
        app.key("o")
        self.assertEqual(opened, ["https://x/pr/3"])
        app.key("O")
        self.assertIn("**›** pr 2 done", app.note_now())
        app.key("j")
        app.key("j")
        app.key("enter")
        self.assertEqual(opened[-1], "https://doc")
        self.assertIsNone(app.picking)
        app.key("O")
        app.key("2")  # a digit opens, rather than switching tabs
        self.assertEqual(opened[-1], "https://x/pr/3")
        app.key("O")
        app.key("escape")
        self.assertIsNone(app.picking)
        self.assertEqual(app.project, "demo")  # escape only closed the picker
        app.view.selected = "child"
        app.key("o")
        self.assertEqual(app.message, "no links on this row")
        self.assertEqual(len(opened), 3)

    def test_o_on_now_opens_a_remote_lines_link(self) -> None:
        opened: list[str] = []
        asked: list[tuple[str, str]] = []
        app = self.app(opened, asked)
        app.reload_if_due()
        app.key("o")
        self.assertEqual(opened, ["https://issue/1"])
        self.assertIn(("@nh-linear", "ENT-1"), asked)


class LiveTerminalTests(unittest.TestCase):
    def test_refresh_resize_navigation_and_terminal_restoration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_path = Path(directory) / "view.json"
            data_path.write_text(json.dumps({"item": "BeforeRefresh"}))
            script = """
import json,sys
sys.path.insert(0,sys.argv[1])
from track.tui.model import Ticket,Snapshot
from track.tui.app import run
from pathlib import Path
path=Path(sys.argv[2])
def load(name: str) -> Snapshot:
    item=json.loads(path.read_text())["item"]
    return Snapshot(name,[Ticket("live","",0,"wip",item,"M",True,True,0,2)],0,2)
def notes(project: str, ticket: str) -> str:
    return "# Live evidence\\n\\nAuto-refresh test"
run("demo",0.1,lambda:["demo"],load,notes)
"""
            master, slave = pty.openpty()
            original_settings = termios.tcgetattr(slave)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 140, 0, 0))
            process = subprocess.Popen(
                [sys.executable, "-c", script, str(ROOT), str(data_path)],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                env={**os.environ, "TERM": "xterm-256color", "PYTHONUNBUFFERED": "1"},
            )
            captured = bytearray()

            def until(marker: bytes) -> None:
                deadline = time.monotonic() + 5
                while marker not in captured and time.monotonic() < deadline:
                    ready, _, _ = select.select([master], [], [], 0.1)
                    if ready:
                        captured.extend(os.read(master, 65536))
                    if process.poll() is not None:
                        break
                self.assertIn(marker, captured)

            try:
                until(b"BeforeRefresh")
                data_path.write_text(json.dumps({"item": "AfterRefresh"}))
                until(b"AfterRefresh")
                data_path.write_text("not valid json")
                until(b"Refresh failed")
                self.assertIsNone(process.poll())
                data_path.write_text(json.dumps({"item": "RecoveredRefresh"}))
                until(b"RecoveredRefresh")
                fcntl.ioctl(
                    slave, termios.TIOCSWINSZ, struct.pack("HHHH", 20, 70, 0, 0)
                )
                os.write(master, b"/live\r\x1b[Bq")
                deadline = time.monotonic() + 5
                while process.poll() is None and time.monotonic() < deadline:
                    if select.select([master], [], [], 0.1)[0]:
                        captured.extend(os.read(master, 65536))
                process.wait(timeout=1)
                self.assertEqual(process.returncode, 0)
                while select.select([master], [], [], 0)[0]:
                    captured.extend(os.read(master, 65536))
                self.assertIn(b"\x1b[?1049h", captured)
                self.assertIn(b"\x1b[?1049l", captured)
                self.assertNotIn(b"Traceback", captured)
                self.assertEqual(termios.tcgetattr(slave), original_settings)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)
                os.close(master)
                os.close(slave)


if __name__ == "__main__":
    unittest.main()


# What the user saw as confetti: dots cut to …, empty headings, finished
# groups among the live ones.


def test_a_wide_dot_is_drawn_whole() -> None:
    wide = dataclasses.replace(ticket("pmd-names"), glyph="🔴❓")
    console = Console(file=io.StringIO(), color_system=None, width=100)
    console.print(task_table([wide, ticket("other")]))
    first = console.file.getvalue().splitlines()[0]
    assert first.startswith("🔴❓"), first
    assert "…" not in first


def test_finished_groups_go_last_and_all_show() -> None:
    from track import config, tree
    from track import state as states
    from track.live import lines_of

    def node(key: str, word: str) -> tree.Node:
        return tree.Node("private", "@x", key, key, key, states.State(word))

    cfg = config.parse({"identity": {"private": {"short": "priv"}}})
    groups = [
        tree.Group("Old", "2020-01-01", [node("A-1", "done"), node("A-2", "done")]),
        tree.Group("Live", "", [node("B-1", "agent")]),
        tree.Group("Older", "2020-01-01", [node("C-1", "done")]),
    ]
    lines = lines_of(cfg, groups)
    assert lines[0].group == "Live"
    finished = lines[1:]
    assert [line.ticket for line in finished] == ["A-1", "A-2", "C-1"]
    assert not any(line.overdue for line in finished)
    assert all(line.settled for line in finished)
    # Each keeps its own heading; none fold into … N done.
    assert not any(line.group.startswith("Finished") for line in finished)


def test_colon_legend_opens_the_legend_alone() -> None:
    console = Console(file=io.StringIO(), color_system=None, width=100, height=40)
    app = App(
        console,
        1,
        lambda: ["demo"],
        lambda name: snapshot(),
        lambda name, ticket: "",
        None,
        None,
    )
    app.open("demo")
    assert ":l legend" in footer(console, app)
    for key in [":", "l", "e", "g", "e", "n", "d", "enter"]:
        app.key(key)
    console.file = io.StringIO()
    console.print(app.layout())
    shown = console.file.getvalue()
    assert "track legend" in shown
    assert "➖  none" in shown
    assert "movement" not in shown


class BuryKeyTests(unittest.TestCase):
    def test_b_buries_the_selected_row_and_U_unburies_it(self) -> None:
        console = Console(file=io.StringIO(), color_system=None)
        calls: list[tuple[str, str, bool]] = []

        def bury(name: str, ticket: str, down: bool) -> str:
            calls.append((name, ticket, down))
            return "ok"

        app = App(
            console,
            1,
            lambda: ["demo"],
            lambda name: snapshot(),
            lambda name, ticket: "",
            None,
            None,
            bury=bury,
        )
        app.open("demo")
        assert app.view is not None
        app.view.selected = "root"
        app.key("b")
        app.key("U")
        self.assertEqual(calls, [("demo", "root", True), ("demo", "root", False)])


def test_u_undoes_the_last_burials_one_by_one() -> None:
    console = Console(file=io.StringIO(), color_system=None)
    calls: list[tuple[str, str, bool]] = []

    def bury(name: str, ticket: str, down: bool) -> str:
        calls.append((name, ticket, down))
        return f"{ticket} {'buried' if down else 'unburied'}"

    app = App(
        console,
        1,
        lambda: ["demo"],
        lambda name: snapshot(),
        lambda name, ticket: "",
        None,
        None,
        bury=bury,
    )
    app.open("demo")
    assert app.view is not None
    for row in ("leaf", "other"):
        app.view.selected = row
        app.key("b")
    app.key("u")
    assert app.message == "undone: other unburied"
    app.key("u")
    app.key("u")
    assert app.message == "nothing to undo"
    assert calls == (
        [
            ("demo", "leaf", True),
            ("demo", "other", True),
            ("demo", "other", False),
            ("demo", "leaf", False),
        ]
    )


def test_a_landed_ticket_reads_as_finished_not_bold() -> None:
    # glossary-renames: agent·land, its PR merged, so its dot said
    # done·merged while the row stayed bold at 0%.
    from track.markdown import parse_plan
    from track.state import State, Word
    from track.tui.model import snapshot as make
    from track.tui.render import row

    landed = State(Word.DONE, "merged", "merged")
    plan, _ = parse_plan(
        "# p\n\n| id | parent | item | size | status |\n|---|---|---|---|---|\n"
        "| t | | T | S | landing |\n",
        "p",
    )
    (found,) = make(plan, set(), {}, (), "private", {"t": landed}).tickets
    assert found.percent == "100%"
    drawn = row(dataclasses.replace(found, leaf=False), set())
    assert drawn[1].style == "track.dim"


def test_a_change_request_never_reads_as_a_ticket() -> None:
    # MRs nested under local tickets looked like tickets themselves.
    from track.tui.render import row

    mr = dataclasses.replace(
        ticket("@Cirno-Labs/opentouhou#440", "t", 1),
        key="Cirno-Labs/opentouhou#440",
        kind="mr",
    )
    own = ticket("t", leaf=False)
    mr_id, mr_title = row(mr, set())[1:3]
    assert mr_id.plain.strip() == "⑂ opentouhou#440"
    assert mr_id.style == mr_title.spans[0].style == "track.dim"
    own_id = row(own, set())[1]
    assert "⑂" not in own_id.plain
    assert own_id.style == "track.group"


def test_a_ticket_holding_only_its_mrs_is_not_bold() -> None:
    # Once MRs nested under local tickets, most rows turned bold as groups.
    from track.tui.render import row

    holder = dataclasses.replace(ticket("t", leaf=False), only_mrs=True)
    group = ticket("g", leaf=False)
    assert row(holder, set())[1].style == ""
    assert all(s.style != "track.group" for s in row(holder, set())[2].spans)
    assert row(group, set())[1].style == "track.group"


def test_a_finished_group_dims_its_title_too() -> None:
    # stg and pc98, all done, kept a bold title beside a dim id.
    from track.state import State, Word
    from track.tui.render import row

    done = dataclasses.replace(
        ticket("stg", leaf=False, state="agent"), whose=State(Word.DONE, own=False)
    )
    drawn = row(done, set())
    assert drawn[1].style == "track.dim"
    assert {s.style for s in drawn[2].spans} == {"track.dim"}


def test_a_dim_group_starts_folded_even_with_something_live_below() -> None:
    # The user: "collapse dim stuff by default".
    from track.state import State, Word
    from track.tui.app import settled
    from track.tui.model import Snapshot

    done = dataclasses.replace(
        ticket("g", leaf=False, state="done"), whose=State(Word.DONE, own=False)
    )
    working = ticket("w", leaf=False, state="wip")
    below = [
        dataclasses.replace(ticket(f"{p}x", p, 1), whose=State(Word.AGENT, "work"))
        for p in ("g", "w")
    ]
    folds = settled(Snapshot("demo", [done, below[0], working, below[1]], 0, 0))
    assert folds == {"g"}


def test_a_dim_group_saved_open_still_starts_folded(tmp_path) -> None:
    from track.state import State, Word
    from track.tui.model import Folds, Snapshot, View

    done = dataclasses.replace(
        ticket("g", leaf=False, state="done"), whose=State(Word.DONE, own=False)
    )
    found = Snapshot("demo", [done, ticket("gx", "g", 1)], 0, 0)
    view = View(found)
    folds = Folds(tmp_path / "tui.json")
    folds.keep("demo", view)  # saved with g open
    again = View(found)
    Folds(tmp_path / "tui.json").restore("demo", again)
    assert again.collapsed == {"g"}


def test_bracket_r_jumps_between_reviews_unfolding_them() -> None:
    from track.state import State, Word

    review = State(Word.USER, "review")
    tickets = [
        ticket("a"),
        ticket("g", leaf=False),
        dataclasses.replace(ticket("g1", "g", 1), whose=review),
        dataclasses.replace(ticket("b"), whose=State(Word.USER, "read")),
        dataclasses.replace(ticket("c"), whose=review),
    ]
    view = View(Snapshot("p", tickets, 0, 5), selected="a", collapsed={"g"})
    for key in "]r":
        view.key(key)
    assert view.selected == "g1"
    assert "g" not in view.collapsed
    for key in "]r":
        view.key(key)
    assert view.selected == "b"  # a review reply to read (↩)
    for key in "]r":
        view.key(key)
    assert view.selected == "c"
    for key in "]r":
        view.key(key)
    assert view.selected == "g1"  # wraps round
    for key in "[r":
        view.key(key)
    assert view.selected == "c"
    for key in "3]r":
        view.key(key)
    assert view.selected == "c"


def test_age_takes_a_time_with_a_zone() -> None:
    from track import live

    assert live.age("2000-01-01T00:00:00Z").endswith("d")
