from __future__ import annotations

import contextlib
import io
import json
import unittest

from support import NoteFile, StoreCase, seed
from track import changes, cli, text
from track.model import COLUMNS, Plan, TrackError, Word


def row(
    ticket: str, parent: str = "", status: str = "todo", size: str = "M"
) -> dict[str, str]:
    return dict(id=ticket, parent=parent, status=status, size=size, item=ticket)


class PlanTests(StoreCase):
    def write(self, rows: list[dict[str, str]], legacy: bool = False) -> None:
        header = [key for key in COLUMNS if not (legacy and key == "parent")]
        lines = [
            "# demo",
            "",
            "| " + " | ".join(header) + " |",
            "|" + "|".join("---" for _ in header) + "|",
        ]
        lines.extend(
            "| " + " | ".join(item.get(key, "") for key in header) + " |"
            for item in rows
        )
        seed(self.store, "demo", "\n".join(lines) + "\n")
        self.store.commits.clear()

    def plan(self, rows: list[dict[str, str]], legacy: bool = False) -> Plan:
        self.write(rows, legacy)
        return self.load()

    def load(self) -> Plan:
        return self.store.load("demo")

    def notes(self, ticket: str) -> NoteFile:
        return NoteFile(self.store, "demo", ticket)

    def set(self, plan: Plan, ticket: str, status: str, reason: str = "") -> str:
        return changes.set_status(self.store, plan, ticket, status, reason)

    def test_statuses_are_stored_as_words_and_emoji_still_load(self) -> None:
        plan = self.plan([row("a", status="🟢"), row("b")])
        self.assertEqual(plan.row("a")["status"], "done")
        self.set(plan, "b", "agent")
        stored = self.store.plan_document("demo")
        self.assertIn("| done ", stored)
        self.assertIn("| agent ", stored)
        self.assertNotIn("🟢", stored)
        self.assertEqual(self.store.commits, ["demo: b todo→agent·work"])

    def test_leaf_weights_exclude_groups_and_wip_credit(self) -> None:
        plan = self.plan(
            [
                row("root", size="XL"),
                row("done", "root", "done", "M"),
                row("active", "root", "wip", "L"),
                row("held", "root", "hold", "XL"),
                row("none", "root", "none", "XL"),
            ]
        )
        self.assertEqual(plan.points(), (2, 10))
        self.assertEqual(plan.points("done"), (2, 2))
        self.assertEqual(plan.states()["root"], "agent")

    def test_integration_leaf_prevents_group_completion(self) -> None:
        plan = self.plan(
            [
                row("root", status="done"),
                row("impl", "root", "done"),
                row("integration", "root"),
            ]
        )
        self.assertEqual(plan.states()["root"], "todo")
        with self.assertRaises(TrackError):
            self.set(plan, "root", "done")
        self.set(plan, "integration", "done")
        self.assertEqual(self.load().row("root")["status"], "done")
        self.set(plan, "impl", "agent")
        self.assertEqual(self.load().row("root")["status"], "agent")

    def test_work_starts_in_any_order(self) -> None:
        plan = self.plan([row("a"), row("a1", "a", "done"), row("a2", "a"), row("b1")])
        self.set(plan, "b1", "agent")
        self.set(plan, "a2", "agent")
        self.assertEqual(self.load().row("b1")["status"], "agent")

    def test_holding_needs_a_reason(self) -> None:
        plan = self.plan([row("a"), row("b"), row("c")])
        with self.assertRaises(TrackError):
            self.set(plan, "a", "hold")
        with self.assertRaises(TrackError):
            self.set(plan, "b", "none")
        self.set(plan, "a", "hold", "waits on the user")
        self.assertIn("waits on the user", self.notes("a").read_text())
        self.set(plan, "a", "agent")
        self.set(plan, "b", "none", "out of scope")
        self.assertIn("decision", self.notes("b").read_text())

    def test_finished_work_is_done_in_any_order(self) -> None:
        plan = self.plan([row("a"), row("b"), row("c")])
        self.set(plan, "c", "done")
        self.set(plan, "b", "hold", "waits on the user")
        self.set(plan, "b", "done")
        self.assertEqual(self.load().row("a")["status"], "todo")

    def test_any_number_of_leaves_run_at_once(self) -> None:
        plan = self.plan([row(f"t{i}") for i in range(6)])
        for i in range(6):
            self.set(plan, f"t{i}", "agent")
        self.assertEqual(sum(r["status"] == "agent" for r in plan.rows), 6)
        self.set(plan, "t0", "user", "review")
        self.set(plan, "t0", "agent", "land")
        self.set(plan, "t0", "done")

    def test_claims_take_a_reason_word_or_a_line(self) -> None:
        plan = self.plan([row("a"), row("b")])
        with self.assertRaises(TrackError):
            self.set(plan, "a", "user")
        self.set(plan, "a", "user", "pick the music test layout")
        got = self.load().row("a")
        self.assertEqual(
            (got["status"], got["reason"], got.get("why")),
            ("user", "task", "pick the music test layout"),
        )
        self.assertIn("needs the user: pick the music", self.notes("a").read_text())
        self.assertIn("🔴1", text.summary(plan))
        self.set(plan, "a", "user", "review")
        self.assertEqual(self.load().row("a").get("why", ""), "")
        self.set(plan, "a", "done")
        self.assertEqual(self.load().row("a").get("reason", ""), "")

    def test_retired_words_map_and_say_so(self) -> None:
        plan = self.plan([row("a"), row("b")])
        self.assertIn("(review is now user·review)", self.set(plan, "a", "review"))
        self.assertIn("(landing is now agent·land)", self.set(plan, "a", "landing"))
        self.assertIn("(attention is now user·task)", self.set(plan, "b", "attention"))

    def test_groups_roll_up_the_most_pressing(self) -> None:
        plan = self.plan([row("g"), row("g1", "g", "user"), row("g2", "g", "agent")])
        self.assertEqual(plan.states()["g"], "user")
        plan.row("g1")["status"] = Word.DONE
        self.assertEqual(plan.states()["g"], "agent")

    def test_next_lists_the_live_leaves_with_their_glyphs(self) -> None:
        plan = self.plan([row("a"), row("b"), row("c")])
        self.set(plan, "a", "user", "review")
        self.set(plan, "b", "agent", "land")
        self.assertEqual(
            text.next_up(self.load()).splitlines(),
            ["👁 a: a — ready for your review", "🔵 b: b", "⚪ next: c: c"],
        )

    def test_old_emoji_still_load(self) -> None:
        self.assertEqual(Word.parse("🔴"), Word.TODO)
        self.assertEqual(Word.parse("➖"), Word.NONE)
        self.assertEqual(Word.parse("wip"), Word.AGENT)

    def test_rename_project(self) -> None:
        plan = self.plan([row("a")])
        changes.note(self.store, plan, "a", "kept", "decision")
        changes.note(self.store, plan, "", "the plan's own", "decision")
        self.assertEqual(
            changes.rename_project(self.store, "demo", "renamed"),
            "demo: renamed to renamed",
        )
        self.assertEqual(self.store.projects(), ["renamed"])
        self.assertTrue(self.store.plan_document("renamed").startswith("# renamed\n"))
        self.assertTrue(self.store.notes("renamed", "").startswith("# renamed\n"))
        self.assertTrue(self.store.notes("renamed", "a").startswith("# renamed/a\n"))
        with self.assertRaises(TrackError):
            changes.rename_project(self.store, "renamed", "Bad Name")

    def test_next_names_started_then_the_first_todos(self) -> None:
        plan = self.plan(
            [row("a"), row("a1", "a", "done"), row("a2", "a", "agent"), row("b")]
        )
        self.assertEqual(
            text.next_up(plan).splitlines(), ["🔵 a/a2: a2", "⚪ next: b: b"]
        )
        self.assertEqual(
            text.next_up(plan, words=True).splitlines(),
            ["agent a/a2: a2", "todo next: b: b"],
        )

    def test_deep_plans_keep_their_depth(self) -> None:
        depth = 1500
        plan = self.plan(
            [
                row(
                    f"t{index}",
                    f"t{index - 1}" if index else "",
                    "done" if index == depth - 1 else "todo",
                )
                for index in range(depth)
            ]
            + [
                row("mid-leaf", "t1"),
                row("top", ""),
                row("deep", "top"),
                row("x", "deep"),
            ]
        )
        self.assertEqual(len(plan.rows), depth + 4)
        self.assertEqual(plan.row("x")["parent"], "deep")
        self.assertEqual(max(d for _, d in plan.tree()), depth - 1)
        self.assertEqual(plan.states()["t0"], "todo")
        self.store.save(plan)
        loaded = self.load()
        self.assertEqual(max(depth for _, depth in loaded.tree()), depth - 1)
        self.assertEqual(loaded.row("x")["parent"], "deep")

    def test_split_keeps_the_order(self) -> None:
        plan = self.plan(
            [
                row("g"),
                row("work", "g", "agent", "M"),
                row("after", "g"),
                row("solo", size="S"),
            ]
        )
        self.notes("work").parent.mkdir()
        self.notes("work").write_text("# demo/work\n\nso far\n")
        pieces = [
            dict(id="w1", size="S", item="One"),
            dict(id="w2", size="S–M", item="Two"),
        ]
        changes.split(self.store, plan, "work", pieces)
        loaded = self.load()
        self.assertEqual(
            [(r["id"], r["status"]) for r in loaded.rows],
            [
                ("g", "agent"),
                ("w1", "agent"),
                ("w2", "todo"),
                ("after", "todo"),
                ("solo", "todo"),
            ],
        )
        self.assertEqual(self.notes("w1").read_text(), "# demo/w1\n\nso far\n")

    def test_splitting_a_top_level_leaf_makes_it_their_group(self) -> None:
        plan = self.plan([row("solo", size="M")])
        changes.split(
            self.store,
            plan,
            "solo",
            [dict(id="s1", size="S", item="One"), dict(id="s2", size="S", item="Two")],
        )
        loaded = self.load()
        self.assertEqual(loaded.row("s1")["parent"], "solo")
        self.assertEqual(loaded.row("s2")["status"], "todo")

    def test_add_is_always_todo_and_grows_freely(self) -> None:
        plan = self.plan([row("g"), row("a", "g")])
        self.assertEqual(
            changes.add(self.store, plan, "idea", "XL", "Idea", "g"),
            "idea: added, todo",
        )
        plan = self.load()
        self.assertEqual(plan.row("idea")["status"], "todo")
        self.assertEqual(plan.points(), (0, 7))
        changes.update(self.store, plan, "a", {"size": "XL"})
        changes.add(self.store, plan, "boss", "L", "Bosses")
        changes.add(self.store, self.load(), "b1", "M", "One", "boss")
        changes.split(
            self.store,
            self.load(),
            "b1",
            [dict(id=f"b1{c}", size="L", item=c) for c in "ab"],
        )
        # Any depth: adding under a leaf makes it a group.
        changes.add(self.store, self.load(), "deep", "S", "Deep", "b1a")
        self.assertEqual(self.load().row("deep")["parent"], "b1a")
        self.assertEqual(self.load().states()["b1a"], "todo")
        self.assertEqual(self.store.commits[0], "demo: add idea")

    def test_a_stored_proposal_loads_as_todo(self) -> None:
        plan = self.plan([row("g"), row("old", "g", "proposed")])
        self.assertEqual(self.load().row("old")["status"], "todo")
        self.assertEqual(plan.states()["g"], "todo")

    def test_project_notes(self) -> None:
        plan = self.plan([row("a")])
        self.assertEqual(text.show(self.store, plan, ""), "(no project notes)")
        self.assertEqual(
            changes.note(self.store, plan, "", "the plan's own note", "decision"),
            "demo: decision noted",
        )
        stored = text.show(self.store, plan, "")
        self.assertTrue(stored.startswith("# demo\n\n## "))
        self.assertIn("decision\n- the plan's own note", stored)
        self.assertEqual(self.store.commits[-1], "demo: decision")
        self.assertEqual(self.store.noted("demo"), set())

    def test_notes_run_newest_first_under_a_status(self) -> None:
        plan = self.plan([row("a", status="wip")])
        self.notes("a").parent.mkdir()
        self.notes("a").write_text(
            "# demo/a\n\nkept text\n\n## 2026-11-20 10:00 handoff\n- old\n\n"
            "## 2026-11-21 10:00 open\n- newer\n"
        )
        changes.note(self.store, plan, "a", "4/9 scenarios pass", "status")
        changes.note(self.store, plan, "a", "newest", "handoff")
        changes.note(self.store, plan, "a", "PR opened\nwaiting on review", "status")
        stored = self.notes("a").read_text()
        self.assertTrue(
            stored.startswith(
                "# demo/a\n\n**Status:** PR opened  \nwaiting on review\n\n"
                "kept text\n\n## "
            )
        )
        self.assertNotIn("4/9", stored)
        order = [stored.index(t) for t in ("- newest", "- newer", "- old")]
        self.assertEqual(order, sorted(order))
        self.assertEqual(
            self.store.last_note("demo", "a"), "PR opened · waiting on review"
        )
        self.assertEqual(self.store.commits[-1], "demo/a: status")
        self.assertEqual(
            self.store.statuses("demo"), {"a": "PR opened · waiting on review"}
        )
        with self.assertRaises(TrackError):
            changes.note(self.store, plan, "a", "1\n2\n3\n4", "status")

    def test_a_leaf_takes_children_at_any_depth(self) -> None:
        plan = self.plan([row("g"), row("leaf", "g", "agent"), row("other")])
        changes.add(self.store, plan, "deeper", "M", "Deeper", "leaf")
        changes.update(self.store, self.load(), "other", {"parent": "deeper"})
        loaded = self.load()
        self.assertEqual(
            [(r["id"], d) for r, d in loaded.tree()],
            [("g", 0), ("leaf", 1), ("deeper", 2), ("other", 3)],
        )
        self.assertEqual(loaded.states()["g"], "todo")

    def test_legacy_table_loads_and_gains_parent_column_on_reparent(self) -> None:
        plan = self.plan([row("root"), row("child", status="done")], legacy=True)
        self.assertNotIn("parent", plan.header)
        changes.update(self.store, plan, "child", {"parent": "root"})
        loaded = self.load()
        self.assertIn("parent", loaded.header)
        self.assertEqual(loaded.row("child")["parent"], "root")
        self.assertEqual(loaded.states()["root"], "done")
        changes.update(self.store, loaded, "child", {"parent": "-"})
        self.assertEqual(self.load().row("child")["parent"], "")

    def test_cycle_and_missing_parent_are_rejected_without_file_changes(self) -> None:
        plan = self.plan([row("a"), row("b", "a"), row("c", "a")])
        before = self.store.plan_document("demo")
        for ticket, parent in (("a", "c"), ("b", "b"), ("c", "missing")):
            with self.subTest(ticket=ticket, parent=parent):
                with self.assertRaises(TrackError):
                    changes.update(self.store, plan, ticket, {"parent": parent})
                self.assertEqual(self.store.plan_document("demo"), before)
                self.assertEqual(plan.row("a").get("parent", ""), "")
        self.assertEqual(self.store.commits, [])

    def test_hand_edited_invalid_trees_are_rejected(self) -> None:
        for rows in (
            [row("a", "missing")],
            [row("a"), row("a")],
            [row("a", "b"), row("b", "a")],
            [row("a", status="bogus")],
        ):
            with self.subTest(rows=rows), self.assertRaises(TrackError):
                self.plan(rows)

    def test_rename_preserves_child_links_and_notes(self) -> None:
        plan = self.plan([row("a"), row("b", "a"), row("c", "a")])
        self.notes("a").parent.mkdir()
        self.notes("a").write_text("# demo/a\n\nEvidence stays here.\n")
        changes.update(self.store, plan, "a", {"id": "renamed"})
        loaded = self.load()
        self.assertEqual(loaded.row("b")["parent"], "renamed")
        self.assertEqual(loaded.row("c")["parent"], "renamed")
        self.assertFalse(self.notes("a").exists())
        self.assertEqual(
            self.notes("renamed").read_text(),
            "# demo/renamed\n\nEvidence stays here.\n",
        )

    def test_delete_takes_a_group_with_its_leaves_and_notes(self) -> None:
        plan = self.plan([row("a"), row("b", "a"), row("c", "a"), row("d")])
        self.notes("b").parent.mkdir()
        self.notes("b").write_text("# demo/b\n")
        self.assertEqual(changes.deletion(plan, ["a", "b"]), ["a", "b", "c"])
        changes.delete(self.store, plan, ["a"])
        self.assertEqual([r["id"] for r in self.load().rows], ["d"])
        self.assertFalse(self.notes("b").exists())
        self.assertEqual(self.store.commits, ["demo: delete a, b, c"])

    def test_bulk_edits_many_tickets_in_one_commit(self) -> None:
        plan = self.plan([row("a"), row("b", "a"), row("c", "a", size="S")])
        self.notes("b").parent.mkdir()
        self.notes("b").write_text("# demo/b\n\nkept\n")
        changes.bulk(
            self.store,
            plan,
            {
                "a": {"id": "g"},
                "b": {"status": "done", "id": "bb"},
                "c": {"size": "XL", "item": "bigger"},
            },
        )
        loaded = self.load()
        self.assertEqual(loaded.row("bb")["status"], "done")
        self.assertEqual(loaded.row("bb")["parent"], "g")
        self.assertEqual(loaded.row("c")["size"], "XL")
        self.assertTrue(self.notes("bb").exists())
        self.assertEqual(len(self.store.commits), 1)

    def test_bulk_status_sets_the_reason_with_the_word(self) -> None:
        plan = self.plan([row("a"), row("b")])
        changes.set_status(self.store, plan, "b", "user", "ci")
        changes.bulk(self.store, plan, {"a": {"status": "landing"}})
        changes.bulk(self.store, self.load(), {"b": {"status": "done"}})
        loaded = self.load()
        self.assertEqual(
            (loaded.row("a")["status"], loaded.row("a")["reason"]), ("agent", "land")
        )
        self.assertEqual(
            (loaded.row("b")["status"], loaded.row("b").get("reason", "")), ("done", "")
        )

    def test_bulk_keeps_the_tree_shape_and_changes_nothing_on_refusal(self) -> None:
        plan = self.plan([row("a"), row("b", "a"), row("c")])
        for edits in (
            {"a": {"status": "done"}},
            {"a": {"parent": "b"}},  # under its own child: a cycle
            {"c": {"id": "b"}},
            {"c": {"size": "huge"}},
            # Claims a cell cannot give a reason or a range for.
            {"c": {"status": "review"}},
            {"c": {"status": "user"}},
            {"c": {"status": "hold"}},
        ):
            with self.assertRaises(TrackError):
                changes.bulk(self.store, plan, edits)
        self.assertEqual(self.store.commits, [])
        self.assertEqual(self.load().rows, plan.rows)

    def test_move_keeps_groups_together_and_rejects_cross_group_moves(self) -> None:
        plan = self.plan(
            [
                row("a"),
                row("a-child", "a"),
                row("b"),
                row("b-child", "b"),
                row("a-second", "a"),
            ]
        )
        changes.move(self.store, plan, "b", "before", "a")
        self.assertEqual(
            [item["id"] for item in plan.rows],
            ["b", "b-child", "a", "a-child", "a-second"],
        )
        changes.move(self.store, plan, "a-second", "top", None)
        self.assertEqual(
            [item["id"] for item in plan.rows],
            ["b", "b-child", "a", "a-second", "a-child"],
        )
        with self.assertRaises(TrackError):
            changes.move(self.store, plan, "a-child", "before", "b-child")

    def test_json_reports_parent_depth_children_and_leaf_progress(self) -> None:
        self.write([row("a", size="XL"), row("b", "a", "done"), row("c")])
        project = json.loads(text.as_json(self.store, ["demo"]))[0]
        self.assertEqual((project["done"], project["total"]), (2, 4))
        self.assertEqual([ticket["depth"] for ticket in project["tickets"]], [0, 1, 0])
        self.assertEqual(project["tickets"][0]["children"], ["b"])
        self.assertFalse(project["tickets"][0]["leaf"])
        self.assertEqual(project["tickets"][1]["parent"], "a")
        self.assertEqual(project["tickets"][0]["status"], "done")

    def test_brief_lists_active_leaves_without_duplicate_groups(self) -> None:
        plan = self.plan([row("a"), row("b", "a", "wip")])
        output = text.brief(self.store, plan)
        self.assertIn("a/b: b", output)
        self.assertNotIn("🟡 a:", output)

    def test_piped_cli_prints_terse_tree(self) -> None:
        self.write([row("root"), row("child", "root", "done")])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            cli.main(["demo", "--plain"], self.store)
        lines = output.getvalue().splitlines()
        self.assertTrue(lines[0].startswith("demo"))
        self.assertIn("🟢1", lines[0])
        self.assertRegex(lines[1], r"^  🟢 root +100% root$")
        self.assertRegex(lines[2], r"^  🟢   child M +child$")

    def test_agents_read_words(self) -> None:
        plan = self.plan([row("root"), row("child", "root", "done")])
        lines = text.detail(self.store, plan, words=True).splitlines()
        self.assertIn("done 1", lines[0])
        self.assertRegex(lines[2], r"^  done +child M +child$")
        self.assertIn("status=done", text.show(self.store, plan, "child"))

    def test_order_column_sorts_once_then_goes(self) -> None:
        seed(
            self.store,
            "demo",
            "# demo\n\nProse stays.\n\n| id | order | item | size | status |\n"
            "|--|--|--|--|--|\n"
            "| late | 2 | late | M | 🔴 |\n"
            "| none | – | none | M | 🔴 |\n"
            "| early | 1 | early | M | 🔴 |\n\nMore prose.\n",
        )
        plan = self.load()
        self.assertEqual([r["id"] for r in plan.rows], ["early", "late", "none"])
        changes.move(self.store, plan, "none", "top", None)
        stored = self.store.plan_document("demo")
        self.assertNotIn("order", stored)
        self.assertIn("Prose stays.", stored)
        self.assertTrue(stored.endswith("\n\nMore prose.\n"))
        self.assertEqual([r["id"] for r in self.load().rows], ["none", "early", "late"])

    def test_changes_say_what_they_did(self) -> None:
        plan = self.plan([row("root"), row("r1", "root")])
        with self.assertRaisesRegex(TrackError, "^demo: no ticket missing$"):
            plan.row("missing")
        self.assertEqual(
            changes.add(self.store, plan, "c", "M", "C", "root"),
            "c: added, todo",
        )
        self.assertEqual(self.load().row("c")["parent"], "root")

    def test_add_rejects_missing_parent_and_invalid_size(self) -> None:
        plan = self.plan([row("root")])
        for size, parent in (("XL", "missing"), ("bogus", "root")):
            with self.assertRaises(TrackError):
                changes.add(self.store, plan, "child", size, "Child", parent)
        self.assertEqual(self.store.commits, [])

    def test_all_excluded_leaves_produce_excluded_group(self) -> None:
        plan = self.plan([row("root"), row("none", "root", "none")])
        self.assertEqual(plan.states()["root"], "none")
        self.assertEqual(plan.points(), (0, 0))
        plan.row("none")["status"] = "hold"
        self.assertEqual(plan.states()["root"], "hold")
        self.assertEqual(plan.points(), (0, 2))


class PlanTextTest(StoreCase):
    def test_the_ticket_table_is_left_out(self) -> None:
        seed(
            self.store,
            "p",
            "# p\n\n| id | item | status |\n|----|------|--------|\n"
            "| a | a | todo |\n\nWhy we do it.\n",
        )
        self.assertEqual(self.store.plan_text("p"), "# p\n\nWhy we do it.")


if __name__ == "__main__":
    unittest.main()
