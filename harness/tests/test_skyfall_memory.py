"""Memory layer: persistence across processes, eviction, and prompt budget."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from harness import skyfall_memory as mem
from harness.skyfall_memory import Memory, estimate_tokens

ROOT = Path(__file__).resolve().parents[2]


class MemoryCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "memory.sqlite3"

    def tearDown(self) -> None:
        self._tmp.cleanup()


class SummaryTests(MemoryCase):
    def test_roundtrip_and_upsert_keeps_created_at(self) -> None:
        with Memory(self.path) as m:
            first = m.remember_summary("s1", ["attempted: export PDF", "outcome: ok", "pref: keep drafts"], ts=10)
            again = m.remember_summary("s1", "attempted: export PDF\noutcome: ok\npref: keep drafts and plain text", ts=20)
            self.assertEqual(again.created_at, 10)
            self.assertEqual(again.updated_at, 20)
            self.assertEqual(len(again.lines), 3)
            got = m.recall_summary("s1")
            self.assertEqual(len(got), 1)
            self.assertEqual(got[0].lines, again.lines)
            self.assertEqual(first.created_at, 10)

    def test_line_count_is_enforced(self) -> None:
        with Memory(self.path) as m:
            with self.assertRaises(ValueError):
                m.remember_summary("s1", ["", "   "])
            with self.assertRaises(ValueError):
                m.remember_summary("s1", [f"line {i}" for i in range(6)])
            ok = m.remember_summary("s1", [f"line {i}" for i in range(5)])
            self.assertEqual(len(ok.lines), 5)

    def test_query_and_recency_order(self) -> None:
        with Memory(self.path) as m:
            m.remember_summary("a", "exported PDF 100% done", ts=1)
            m.remember_summary("b", "typed into TextEdit", ts=2)
            self.assertEqual([s.session_id for s in m.recall_summary(limit=5)], ["b", "a"])
            hits = m.recall_summary(query="100%")
            self.assertEqual([s.session_id for s in hits], ["a"])
            self.assertEqual(m.recall_summary(query="no_such"), [])


class PinTests(MemoryCase):
    def test_pin_identity_upsert_and_lookup(self) -> None:
        with Memory(self.path) as m:
            m.remember_pin("TextEdit", "sheet", role="button", label="Save", path=(0, 1, 2),
                           rect=(10, 20, 80, 30), ts=100)
            moved = m.remember_pin("TextEdit", "sheet", role="button", label="Save", path=(0, 1, 2),
                                   rect=(12, 22, 80, 30), ts=200)
            self.assertEqual(moved.first_seen, 100)
            self.assertEqual(moved.last_seen, 200)
            got = m.lookup_pin("TextEdit", "sheet", role="button", label="Save", touch=False)
            self.assertIsNotNone(got)
            self.assertEqual(got.rect, (12, 22, 80, 30))
            self.assertEqual(got.path, (0, 1, 2))
            self.assertEqual(m.counts()["pins"], 1)

    def test_lookup_is_scoped_and_returns_most_recent(self) -> None:
        with Memory(self.path) as m:
            m.remember_pin("Finder", "main", role="text", label="first", path=(1,), rect=(0, 0, 5, 5), ts=1)
            m.remember_pin("Finder", "main", role="text", label="second", path=(2,), rect=(0, 0, 5, 5), ts=2)
            m.remember_pin("TextEdit", "main", role="text", label="other", path=(3,), rect=(0, 0, 5, 5), ts=3)
            self.assertEqual(m.lookup_pin("Finder", "main", touch=False).label, "second")
            self.assertEqual(m.lookup_pin("Finder", "main", role="text", label="first", touch=False).label, "first")
            self.assertIsNone(m.lookup_pin("Finder", "sheet"))
            self.assertIsNone(m.lookup_pin("TextEdit", "main", label="first"))
            touched = m.lookup_pin("Finder", "main", role="text", label="first", ts=50)
            self.assertEqual(touched.last_seen, 50)
            self.assertEqual(m.lookup_pin("Finder", "main", touch=False).label, "first")

    def test_pin_validation(self) -> None:
        with Memory(self.path) as m:
            with self.assertRaises(ValueError):
                m.remember_pin("", "main", role="button")
            with self.assertRaises(ValueError):
                m.remember_pin("Finder", "main", role="button", rect=(0, 0, 1))


class FlowTests(MemoryCase):
    def _flow(self, m: Memory, name: str = "save-pdf", ts: float | None = None) -> None:
        m.save_flow(
            name, app="TextEdit",
            description="Export the front document as PDF",
            preconditions=["a document is open", "a save sheet is reachable"],
            states=[{"name": "start", "expect": ["menu bar File"]}, "menu-open", "sheet", "done"],
            transitions=[
                {"from": "start", "to": "menu-open", "action": "click File"},
                {"from": "menu-open", "to": "sheet", "action": "click Export as PDF"},
                {"from": "sheet", "to": "done", "action": "click Save", "expect": "document written"},
            ],
            ts=ts,
        )

    def test_state_machine_roundtrip(self) -> None:
        with Memory(self.path) as m:
            self._flow(m, ts=10)
            got = m.recall_flow("save-pdf")
            self.assertEqual(len(got), 1)
            f = got[0]
            self.assertEqual(f.preconditions, ("a document is open", "a save sheet is reachable"))
            self.assertEqual(f.states, ("start", "menu-open", "sheet", "done"))
            self.assertEqual([t.src for t in f.transitions], ["start", "menu-open", "sheet"])
            self.assertEqual(f.transitions[-1].expect, ("document written",))
            self.assertEqual(f.uses, 1)

    def test_state_machine_validation(self) -> None:
        with Memory(self.path) as m:
            with self.assertRaises(ValueError):
                m.save_flow("bad", app="Finder", states=["a"], transitions=[{"from": "a", "to": "b"}])
            with self.assertRaises(ValueError):
                m.save_flow("bad", app="Finder", states=["a", "b"])
            with self.assertRaises(ValueError):
                m.save_flow("bad", app="Finder", states=[], transitions=[])
            with self.assertRaises(ValueError):
                m.save_flow("bad", app="Finder", states=["a", "a"], transitions=[])
            self.assertEqual(m.counts()["flows"], 0)

    def test_recall_filters_by_app_and_ranks_by_uses(self) -> None:
        with Memory(self.path) as m:
            self._flow(m, "pdf", ts=1)
            m.save_flow("new-doc", app="TextEdit", states=["start", "done"],
                        transitions=[{"from": "start", "to": "done"}], ts=2)
            m.save_flow("trash", app="Finder", states=["only"], ts=3)
            self.assertEqual([f.name for f in m.recall_flow(app="TextEdit", touch=False)], ["new-doc", "pdf"])
            m.recall_flow("pdf", ts=5)
            m.recall_flow("pdf", ts=6)
            self.assertEqual([f.name for f in m.recall_flow(app="TextEdit", touch=False)], ["pdf", "new-doc"])
            self.assertEqual([f.name for f in m.recall_flow(app="Finder")], ["trash"])


class EvictionTests(MemoryCase):
    def test_summaries_evict_oldest(self) -> None:
        with Memory(self.path, max_summaries=3) as m:
            for i in range(5):
                m.remember_summary(f"s{i}", f"attempted {i}", ts=i)
            kept = [s.session_id for s in m.recall_summary(limit=10)]
            self.assertEqual(kept, ["s4", "s3", "s2"])
            self.assertEqual(m.counts()["summaries"], 3)

    def test_updating_a_summary_protects_it_from_eviction(self) -> None:
        with Memory(self.path, max_summaries=2) as m:
            m.remember_summary("old", "attempted 0", ts=1)
            m.remember_summary("new", "attempted 1", ts=2)
            m.remember_summary("old", "attempted 0 again", ts=3)
            m.remember_summary("newest", "attempted 2", ts=4)
            self.assertEqual([s.session_id for s in m.recall_summary(limit=10)], ["newest", "old"])

    def test_pins_evict_least_recently_seen(self) -> None:
        with Memory(self.path, max_pins=2) as m:
            m.remember_pin("Finder", "main", role="button", label="a", path=(0,), rect=(0, 0, 1, 1), ts=1)
            m.remember_pin("Finder", "main", role="button", label="b", path=(0,), rect=(0, 0, 1, 1), ts=2)
            m.lookup_pin("Finder", "main", label="a", ts=10)
            m.remember_pin("Finder", "main", role="button", label="c", path=(0,), rect=(0, 0, 1, 1), ts=11)
            labels = [p.label for p in m.pins()]
            self.assertEqual(labels, ["c", "a"])
            self.assertIsNone(m.lookup_pin("Finder", "main", label="b", touch=False))

    def test_flows_evict_least_used_then_oldest(self) -> None:
        with Memory(self.path, max_flows=2) as m:
            m.save_flow("a", app="TextEdit", states=["x"], ts=1)
            m.save_flow("b", app="TextEdit", states=["x"], ts=2)
            m.recall_flow("a", ts=3)
            m.save_flow("c", app="TextEdit", states=["x"], ts=4)
            self.assertEqual({f.name for f in m.recall_flow(app="TextEdit", touch=False)}, {"a", "c"})
            m.save_flow("d", app="TextEdit", states=["x"], ts=5)
            self.assertEqual({f.name for f in m.recall_flow(app="TextEdit", touch=False)}, {"a", "d"})


class PrefixTests(MemoryCase):
    def _populate(self, m: Memory) -> None:
        for i in range(25):
            m.remember_summary(
                f"session-{i}",
                [
                    f"attempted: export document {i} as PDF from TextEdit",
                    "outcome: verified the save sheet closed and the file existed",
                    "pref: user prefers plain text and no modal dialogs left open",
                ],
                ts=float(i + 1),
            )
        for i in range(40):
            m.remember_pin("TextEdit", f"window-{i % 3}", role="button",
                           label=f"Action button number {i} with a fairly long accessible label",
                           path=(0, i % 7, i), rect=(i * 3, i * 2, 80, 30), ts=float(i + 1))
            m.remember_pin("Finder", "main", role="row", label=f"file {i}", path=(i,),
                           rect=(0, i * 20, 300, 20), ts=float(i + 1))
        for i in range(10):
            m.save_flow(
                f"flow-{i}", app="TextEdit",
                preconditions=[f"document {i} is open", "menu bar is visible"],
                states=["start", "menu", "sheet", "done"],
                transitions=[{"from": "start", "to": "menu"}, {"from": "menu", "to": "sheet"},
                             {"from": "sheet", "to": "done"}],
                ts=float(i + 1),
            )

    def test_prefix_is_bounded_by_token_budget(self) -> None:
        with Memory(self.path) as m:
            self._populate(m)
            for budget in (40, 120, 200, 320):
                out = m.memory_prefix("TextEdit", max_tokens=budget)
                self.assertLessEqual(estimate_tokens(out), budget, f"budget {budget} exceeded")
                self.assertLessEqual(len(out), budget * 12, f"budget {budget} char bound exceeded")
            default = m.memory_prefix()
            self.assertLessEqual(estimate_tokens(default), mem.DEFAULT_PREFIX_TOKENS)
            self.assertLessEqual(len(default), 4000)

    def test_prefix_contents_and_app_scoping(self) -> None:
        with Memory(self.path) as m:
            self._populate(m)
            out = m.memory_prefix("TextEdit", max_tokens=1000)
            self.assertIn("# Skydive memory (app: TextEdit)", out)
            self.assertIn("## Recent sessions", out)
            self.assertIn("## Pins", out)
            self.assertIn("## Flows", out)
            self.assertNotIn("Finder/", out)
            self.assertNotIn("file 3", out)

    def test_prefix_on_empty_store(self) -> None:
        with Memory(self.path) as m:
            self.assertEqual(m.memory_prefix(), "# Skydive memory")
            self.assertEqual(m.memory_prefix(max_tokens=0), "")

    def test_cjk_prefix_respects_budget(self) -> None:
        with Memory(self.path) as m:
            m.remember_summary("中文会话", ["尝试：把文档另存为 PDF 文件", "结果：成功", "偏好：使用纯文本"], ts=1)
            out = m.memory_prefix(max_tokens=60)
            self.assertLessEqual(estimate_tokens(out), 60)
            self.assertIn("中文会话", out)


class PersistenceTests(MemoryCase):
    WRITE = """
import sys
sys.path.insert(0, sys.argv[1])
from harness import skyfall_memory as mem
mem.remember_summary("s-run-1", ["attempted: type into scratch pad", "outcome: verified", "pref: plain text"])
mem.remember_pin("TextEdit", "doc", role="text area", label="scratch", path=(0, 2), rect=(5, 6, 700, 400), ts=1234.0)
mem.save_flow("save-pdf", app="TextEdit", preconditions=["document open"],
              states=["start", "menu", "done"],
              transitions=[{"from": "start", "to": "menu", "action": "click File"},
                           {"from": "menu", "to": "done", "action": "click Export as PDF"}])
print("written")
"""

    READ = """
import json, sys
sys.path.insert(0, sys.argv[1])
from harness import skyfall_memory as mem
pin = mem.lookup_pin("TextEdit", "doc", touch=False)
print(json.dumps({
    "summaries": [(s.session_id, list(s.lines)) for s in mem.recall_summary(limit=5)],
    "pin": [pin.role, pin.label, list(pin.path), list(pin.rect), pin.last_seen] if pin else None,
    "flow": [(f.name, list(f.preconditions), list(f.states)) for f in mem.recall_flow(app="TextEdit", touch=False)],
    "prefix_tokens": mem.estimate_tokens(mem.memory_prefix(max_tokens=200)),
    "prefix": mem.memory_prefix(max_tokens=200),
}))
"""

    def _run(self, code: str) -> str:
        env = dict(os.environ, SKYDIVE_MEMORY_DB=str(self.path))
        proc = subprocess.run([sys.executable, "-c", code, str(ROOT)], env=env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def test_survives_process_restart(self) -> None:
        self.assertEqual(self._run(self.WRITE), "written")
        out = json.loads(self._run(self.READ))
        self.assertEqual(out["summaries"], [["s-run-1", ["attempted: type into scratch pad", "outcome: verified", "pref: plain text"]]])
        self.assertEqual(out["pin"], ["text area", "scratch", [0, 2], [5, 6, 700, 400], 1234.0])
        self.assertEqual(out["flow"], [["save-pdf", ["document open"], ["start", "menu", "done"]]])
        self.assertLessEqual(out["prefix_tokens"], 200)
        self.assertIn("save-pdf", out["prefix"])

    def test_reopen_in_same_process_reads_the_same_rows(self) -> None:
        m = Memory(self.path)
        m.remember_pin("Finder", "main", role="button", label="OK", path=(0,), rect=(1, 2, 3, 4), ts=7)
        m.close()
        with Memory(self.path) as again:
            pin = again.lookup_pin("Finder", "main", touch=False)
            self.assertIsNotNone(pin)
            self.assertEqual((pin.role, pin.label, pin.rect), ("button", "OK", (1, 2, 3, 4)))


class PrefTests(MemoryCase):
    def test_scopes_rank_global_first_and_prefix_includes_them_whole(self) -> None:
        with Memory(self.path) as m:
            m.set_pref("tone", "short answers, no preamble", ts=10)
            m.set_pref("csv-name", "date prefix", scope="TextEdit", ts=20)
            m.set_pref("csv-name", "lower case", scope="Numbers", ts=30)
            got = m.recall_prefs(app="TextEdit")
            self.assertEqual([(p.scope, p.key) for p in got],
                             [("global", "tone"), ("TextEdit", "csv-name")])
            out = m.memory_prefix("TextEdit", max_tokens=400)
            self.assertIn("## Prefs", out)
            self.assertIn("[global] tone: short answers, no preamble", out)
            self.assertIn("[TextEdit] csv-name: date prefix", out)
            self.assertNotIn("Numbers", out)
            finder = m.memory_prefix("Finder", max_tokens=400)
            self.assertIn("[global] tone", finder)
            self.assertNotIn("TextEdit", finder)

    def test_long_pref_is_clipped_at_write_and_never_cut_in_the_prompt(self) -> None:
        long_value = "always " + "very " * 60 + "long"
        with Memory(self.path) as m:
            saved = m.set_pref("style", long_value, ts=1)
            self.assertLessEqual(len(saved.value), mem.MAX_PREF_VALUE_CHARS)
            self.assertTrue(saved.value.endswith("…"))
            for i in range(20):
                m.remember_pin("TextEdit", f"w{i}", role="button",
                               label=f"very long button label number {i}", path=(i,),
                               rect=(0, i, 80, 20), ts=float(i + 2))
            out = m.memory_prefix("TextEdit", max_tokens=90)
            self.assertIn("## Prefs", out)
            self.assertIn(f"style: {saved.value}", out)
            self.assertLessEqual(estimate_tokens(out), 90)

    def test_forget_pref(self) -> None:
        with Memory(self.path) as m:
            m.set_pref("tone", "plain", ts=1)
            self.assertTrue(m.forget_pref("tone"))
            self.assertFalse(m.forget_pref("tone"))
            self.assertEqual(m.recall_prefs(), [])


class TaskTests(MemoryCase):
    def test_partial_updates_and_commit_step(self) -> None:
        with Memory(self.path) as m:
            state = m.save_task("run-1", goal="export the report as PDF", rules=["plain text", "no dialogs"],
                                ts=10)
            self.assertEqual(state.committed_step, 0)
            self.assertEqual(state.created_at, 10)
            m.commit_step("run-1", 1, plan_rev=1, ts=20)
            state = m.commit_step("run-1", 0, next_hint="replan after barge-in", ts=30)
            self.assertEqual(state.committed_step, 1)
            self.assertEqual(state.plan_rev, 1)
            self.assertEqual(state.goal, "export the report as PDF")
            self.assertEqual(state.rules, ("plain text", "no dialogs"))
            self.assertEqual(state.next_hint, "replan after barge-in")
            self.assertEqual(state.created_at, 10)
            self.assertEqual(state.updated_at, 30)
            self.assertEqual(m.recall_task("run-1").status, "active")
            self.assertIsNone(m.recall_task("nope"))

    def test_task_items_upsert_status_and_per_session_cap(self) -> None:
        with Memory(self.path) as m:
            m.add_task_item("run-1", "menu-open", "step", "File menu is open", ts=1)
            m.add_task_item("run-1", "menu-open", "step", "File menu is open", status="done", ts=5)
            other = m.add_task_item("run-2", "note-1", "note", "keep me", ts=6)
            self.assertEqual(other.session_id, "run-2")
            for i in range(mem.MAX_TASK_ITEMS + 5):
                m.add_task_item("run-1", f"item-{i}", "note", f"note {i}", ts=float(10 + i))
            items = m.task_items("run-1", limit=200)
            self.assertEqual(len(items), mem.MAX_TASK_ITEMS)
            self.assertNotIn("menu-open", {i.id for i in items})
            self.assertEqual([i.id for i in m.task_items("run-2")], ["note-1"])
            updated = m.update_task_item("note-1", status="closed", ts=99)
            self.assertEqual((updated.status, updated.updated_at), ("closed", 99))

    def test_task_block_in_prefix_only_with_session_id(self) -> None:
        with Memory(self.path) as m:
            m.save_task("run-1", goal="rename budget.csv", rules=["lower case"], ts=1)
            m.add_task_item("run-1", "step-1", "step", "typed the new name", ts=2)
            m.commit_step("run-1", 1, next_hint="press Return", ts=3)
            without = m.memory_prefix()
            self.assertNotIn("## Task", without)
            with_task = m.memory_prefix(session_id="run-1", max_tokens=300)
            self.assertIn("## Task", with_task)
            self.assertIn("goal: rename budget.csv", with_task)
            self.assertIn("rules: lower case", with_task)
            self.assertIn("plan rev 0, committed step 1, status active, next: press Return", with_task)
            self.assertIn("[open] step: typed the new name", with_task)
            self.assertLessEqual(estimate_tokens(with_task), 300)


class RevisionTests(MemoryCase):
    def test_every_write_bumps_revision_and_stale_base_is_refused(self) -> None:
        with Memory(self.path) as m:
            self.assertEqual(m.revision(), 0)
            m.set_pref("tone", "plain", ts=1)
            m.remember_pin("Finder", "main", role="button", label="ok", path=(0,), rect=(0, 0, 1, 1), ts=2)
            m.save_flow("f", app="Finder", states=["a"], ts=3)
            m.save_task("run-1", goal="g", ts=4)
            m.add_task_item("run-1", "i1", "note", "b", ts=5)
            self.assertEqual(m.revision(), 5)
            base = m.revision()
            m.save_task("run-1", committed_step=1, ts=6, base_revision=base)
            self.assertEqual(m.revision(), 6)
            with self.assertRaises(mem.RevisionConflict):
                m.save_task("run-1", committed_step=2, ts=7, base_revision=base)
            self.assertEqual(m.recall_task("run-1").committed_step, 1)
            with self.assertRaises(mem.RevisionConflict):
                m.save_flow("f", app="Finder", states=["a", "b"],
                            transitions=[{"from": "a", "to": "b"}], ts=8, base_revision=base)
            self.assertEqual(m.recall_flow("f", touch=False)[0].states, ("a",))


class FreshnessTests(MemoryCase):
    def test_pin_ttl_hides_pins_past_max_age(self) -> None:
        with Memory(self.path) as m:
            m.remember_pin("Finder", "main", role="button", label="ok", path=(0,), rect=(0, 0, 1, 1), ts=1000)
            self.assertIsNotNone(m.lookup_pin("Finder", "main", touch=False, max_age=60, now=1050))
            self.assertIsNone(m.lookup_pin("Finder", "main", touch=False, max_age=60, now=1100))
            self.assertEqual(m.pins("Finder", max_age=60, now=1100), [])
            self.assertEqual(len(m.pins("Finder", max_age=60, now=1050)), 1)

    def test_two_pin_misses_tombstone_until_verified_again(self) -> None:
        with Memory(self.path) as m:
            m.remember_pin("Finder", "main", role="button", label="ok", path=(0, 1), rect=(0, 0, 1, 1), ts=1)
            app, window, role, label, path = "Finder", "main", "button", "ok", (0, 1)
            self.assertEqual(m.record_pin_miss(app, window, role=role, label=label, path=path, ts=2), 1)
            self.assertIsNotNone(m.lookup_pin(app, window, role=role, label=label, touch=False))
            self.assertEqual(m.record_pin_miss(app, window, role=role, label=label, path=path, ts=3), 2)
            self.assertIsNone(m.lookup_pin(app, window, role=role, label=label, touch=False))
            self.assertEqual(m.pins(app), [])
            self.assertEqual(m.record_pin_miss(app, window, role=role, label="other", path=path), 0)
            m.remember_pin(app, window, role=role, label=label, path=path, rect=(1, 2, 3, 4), ts=4)
            found = m.lookup_pin(app, window, role=role, label=label, touch=False)
            self.assertEqual((found.fails, found.rect), (0, (1, 2, 3, 4)))

    def test_two_flow_misses_tombstone_a_flow(self) -> None:
        with Memory(self.path) as m:
            m.save_flow("save-pdf", app="TextEdit", states=["a"], ts=1)
            m.record_flow_miss("save-pdf")
            self.assertEqual(len(m.recall_flow("save-pdf", touch=False)), 1)
            m.record_flow_miss("save-pdf")
            self.assertEqual(m.recall_flow("save-pdf", touch=False), [])
            self.assertEqual(m.recall_flow(app="TextEdit", touch=False), [])
            m.save_flow("save-pdf", app="TextEdit", states=["a"], ts=2)
            self.assertEqual(len(m.recall_flow("save-pdf", touch=False)), 1)
            self.assertEqual(m.record_flow_miss("missing"), 0)


class QueryRetrievalTests(MemoryCase):
    def test_query_ranks_matching_pins_flows_and_summaries(self) -> None:
        with Memory(self.path) as m:
            m.remember_pin("Finder", "main", role="button", label="Cancel", path=(0,), rect=(0, 0, 1, 1), ts=1)
            m.remember_pin("Finder", "main", role="row", label="Downloads", path=(1,), rect=(0, 10, 90, 20), ts=2)
            m.save_flow("new-doc", app="TextEdit", description="Make a new document", states=["a"], ts=1)
            for ts in (2, 3, 4):
                m.recall_flow("new-doc", ts=ts)
            m.save_flow("save-pdf", app="TextEdit", description="Export the document as PDF",
                        states=["menu", "sheet", "done"],
                        transitions=[{"from": "menu", "to": "sheet"}, {"from": "sheet", "to": "done"}],
                        ts=5)
            m.remember_summary("s-old", ["task: export a PDF from the menu", "outcome: done"], ts=1)
            m.remember_summary("s-new", ["task: type a note into scratch", "outcome: done"], ts=2)
            top_pin = m.search_pins("Finder", "downloads folder", limit=1)[0]
            self.assertEqual(top_pin.label, "Downloads")
            top_flow = m.recall_flow(app="TextEdit", query="export pdf", limit=1, touch=False)[0]
            self.assertEqual(top_flow.name, "save-pdf")
            top_sum = m.search_summaries("pdf export", limit=1)[0]
            self.assertEqual(top_sum.session_id, "s-old")
            out = m.memory_prefix("Finder", max_tokens=300, query="downloads")
            self.assertIn("'Downloads'", out)
            self.assertLessEqual(estimate_tokens(out), 300)


class MigrationTests(MemoryCase):
    def test_old_pin_and_flow_tables_gain_freshness_columns(self) -> None:
        import sqlite3
        con = sqlite3.connect(str(self.path))
        con.executescript(
            """
            CREATE TABLE pins (id INTEGER PRIMARY KEY AUTOINCREMENT, app TEXT NOT NULL,
                window TEXT NOT NULL, role TEXT NOT NULL, label TEXT NOT NULL, path TEXT NOT NULL,
                rect TEXT NOT NULL, first_seen REAL NOT NULL, last_seen REAL NOT NULL,
                UNIQUE(app, window, role, label, path));
            CREATE TABLE flows (name TEXT PRIMARY KEY, app TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '', preconditions TEXT NOT NULL, states TEXT NOT NULL,
                transitions TEXT NOT NULL, uses INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL, updated_at REAL NOT NULL);
            INSERT INTO pins(app, window, role, label, path, rect, first_seen, last_seen)
                VALUES ('Finder', 'main', 'button', 'ok', '[0]', '[1,2,3,4]', 5, 6);
            INSERT INTO flows(name, app, description, preconditions, states, transitions, uses, created_at, updated_at)
                VALUES ('f', 'Finder', '', '[]', '["a"]', '[]', 0, 5, 6);
            """
        )
        con.commit()
        con.close()
        with Memory(self.path) as m:
            pin = m.lookup_pin("Finder", "main", touch=False)
            self.assertEqual((pin.label, pin.fails, pin.verified_at), ("ok", 0, 0.0))
            self.assertEqual(pin.fresh_at, 6.0)
            flow = m.recall_flow("f", touch=False)[0]
            self.assertEqual(flow.fails, 0)
            self.assertEqual(m.record_pin_miss("Finder", "main", role="button", label="ok", path=(0,)), 1)


if __name__ == "__main__":
    unittest.main()
