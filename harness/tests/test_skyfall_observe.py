"""Tests for the incremental observation cache (`harness.skyfall_observe`)."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from experiments.observe_bench import (FakeAX, FakeDriver, FakeNode, ax_from_nodes,  # noqa: E402
                                       load_surfaces)
from harness.driver_macos import WindowMismatch, flatten  # noqa: E402
from harness.skyfall_loop import Change  # noqa: E402
from harness.skyfall_observe import (ChangeHint, IncrementalObserver,  # noqa: E402
                                     hint_from_change)


def key_of(elements):
    return [(e.role, e.label, e.x, e.y, e.w, e.h, e.meta.get("path"),
             e.meta.get("window"), e.meta.get("window_index"),
             tuple(e.meta.get("actions") or ()), e.meta.get("value"),
             bool(e.meta.get("focused"))) for e in elements]


def make_window(title="skyfall-eval"):
    root = FakeNode("AXWindow", title=title, x=0, y=0, w=800, h=600,
                    actions=["AXRaise"])
    toolbar = root.add(FakeNode("AXGroup", x=0, y=0, w=800, h=40))
    button = toolbar.add(FakeNode("AXRadioButton", title="list view", x=10, y=10,
                                  w=40, h=24, actions=["AXPress"]))
    content = root.add(FakeNode("AXScrollArea", x=0, y=40, w=800, h=560))
    grid = content.add(FakeNode("AXGroup", x=0, y=40, w=800, h=560))
    cells = [grid.add(FakeNode("AXImage", title=name, x=20 + i * 100, y=60,
                               w=80, h=80, actions=["AXPress"]))
             for i, name in enumerate(("alpha.txt", "beta.txt"))]
    return root, button, grid, cells


def make_panel(title="View Options"):
    root = FakeNode("AXWindow", title=title, x=820, y=50, w=200, h=300,
                    actions=["AXRaise"])
    box = root.add(FakeNode("AXGroup", x=820, y=50, w=200, h=300))
    box.add(FakeNode("AXCheckBox", title="Show item info", value=False,
                     x=830, y=60, w=180, h=24, actions=["AXPress"]))
    return root, box.children[0]


class ColdReadTests(unittest.TestCase):
    def test_cold_read_matches_flatten(self):
        root, button, grid, cells = make_window()
        ax = FakeAX(windows=[root])
        obs = IncrementalObserver(FakeDriver(ax))
        got = obs.observe()
        want = flatten(ax, [root], app_name="Finder")
        self.assertEqual(key_of(got), key_of(want))
        self.assertEqual(obs.stats.mode, "cold")
        self.assertTrue(obs.warm)

    def test_non_finite_geometry_is_skipped_without_stopping_the_read(self):
        root = FakeNode("AXWindow", title="System Settings", x=0, y=0, w=800, h=600)
        root.add(FakeNode("AXGroup", title="ghost", x=float("inf"), y=0.0, w=10, h=10))
        root.add(FakeNode("AXGroup", title="endless", x=0.0, y=0.0,
                          w=float("inf"), h=10))
        root.add(FakeNode("AXButton", title="General", x=20, y=20, w=80, h=24,
                          actions=["AXPress"]))
        ax = FakeAX(windows=[root])
        obs = IncrementalObserver(FakeDriver(ax))
        got = obs.observe()
        want = flatten(ax, [root], app_name="Finder")
        labels = [e.label for e in got]
        self.assertIn("General", labels)
        self.assertNotIn("ghost", labels)
        self.assertNotIn("endless", labels)
        self.assertEqual(key_of(got), key_of(want))

    def test_frozen_snapshot_tree_has_parity(self):
        surfaces = load_surfaces()
        payload = json.loads((ROOT / "results/policy-trees.json").read_text())
        for name, ax in surfaces.items():
            obs = IncrementalObserver(FakeDriver(ax), depth=14, limit=400)
            got = obs.observe()
            want = flatten(ax, ax.app_root.windows, app_name="Finder", depth=14, limit=400)
            self.assertEqual(key_of(got), key_of(want), name)
            frozen = payload["surfaces"][name]["nodes"]
            self.assertEqual(
                [(e.role, e.label, e.x, e.y, e.w, e.h) for e in got],
                [(n["role"], n["label"], n["x"], n["y"], n["w"], n["h"]) for n in frozen],
                name)


class IncrementalTests(unittest.TestCase):
    def setUp(self):
        self.root, self.button, self.grid, self.cells = make_window()
        self.panel, self.checkbox = make_panel()
        self.ax = FakeAX(windows=[self.root, self.panel])
        self.obs = IncrementalObserver(FakeDriver(self.ax))
        self.full = self.obs.observe()
        self.full_calls = self.ax.calls

    def test_leaf_change_reads_only_the_leaf_branch(self):
        self.ax.calls = 0
        self.cells[1].title = "beta-renamed.txt"
        got = self.obs.observe([ChangeHint("AXValueChanged", self.cells[1])])
        self.assertEqual(self.obs.stats.mode, "incremental")
        self.assertEqual(self.obs.stats.nodes_read, 1)
        self.assertLess(self.ax.calls, self.full_calls // 3)
        self.assertIn("beta-renamed.txt", [e.label for e in got])
        self.assertEqual(key_of(got), key_of(flatten(self.ax, [self.root, self.panel],
                                                     app_name="Finder")))
        # untouched elements keep their cached handle objects
        before = {e.label: e.meta["handle"] for e in self.full}
        after = {e.label: e.meta["handle"] for e in got}
        self.assertIs(after["alpha.txt"], before["alpha.txt"])
        self.assertIs(after["Show item info"], before["Show item info"])

    def test_leaf_change_makes_the_new_value_visible(self):
        self.checkbox.value = True
        got = self.obs.observe([ChangeHint("AXValueChanged", self.checkbox)])
        hit = next(e for e in got if e.label == "Show item info")
        self.assertTrue(hit.meta.get("value"))
        self.assertEqual(self.obs.stats.nodes_read, 1)

    def test_branch_change_reads_the_branch_not_the_window(self):
        self.ax.calls = 0
        self.cells[0].x = 300
        self.cells[1].title = "beta2.txt"
        got = self.obs.observe([ChangeHint("AXLayoutChanged", self.grid)])
        # grid + its two cells + the panel? no: only the grid branch (3 nodes)
        self.assertEqual(self.obs.stats.nodes_read, 3)
        self.assertLess(self.ax.calls, self.full_calls)
        self.assertEqual(key_of(got), key_of(flatten(self.ax, [self.root, self.panel],
                                                     app_name="Finder")))
        self.assertIn("beta2.txt", [e.label for e in got])

    def test_new_element_climbs_to_its_cached_parent(self):
        new = FakeNode("AXImage", title="gamma.txt", x=220, y=60, w=80, h=80,
                       actions=["AXPress"])
        self.grid.add(new)
        self.ax.calls = 0
        got = self.obs.observe([ChangeHint("AXCreated", new)])
        calls = self.ax.calls
        self.assertEqual(self.obs.stats.mode, "incremental")
        self.assertIn("gamma.txt", [e.label for e in got])
        self.assertGreater(self.obs.stats.nodes_kept, 0)
        self.assertLess(calls, self.full_calls)
        self.assertEqual(key_of(got), key_of(flatten(self.ax, [self.root, self.panel],
                                                     app_name="Finder")))

    def test_destroyed_element_rereads_its_parent(self):
        gone = self.cells[1]
        self.grid.children.remove(gone)
        gone.parent = None
        got = self.obs.observe([ChangeHint("AXUIElementDestroyed", gone)])
        self.assertEqual(self.obs.stats.mode, "incremental")
        self.assertNotIn("beta.txt", [e.label for e in got])
        self.assertEqual(key_of(got), key_of(flatten(self.ax, [self.root, self.panel],
                                                     app_name="Finder")))
        self.assertEqual(self.obs.stats.nodes_read, 2)  # grid + remaining cell

    def test_window_only_hint_reads_only_that_window(self):
        self.ax.calls = 0
        self.checkbox.title = "Show item info (panel)"
        got = self.obs.observe([ChangeHint("AXLayoutChanged", window="View Options")])
        self.assertEqual(self.obs.stats.mode, "window")
        self.assertEqual(self.obs.stats.nodes_read, 3)  # panel root, box, checkbox
        self.assertGreater(self.obs.stats.nodes_kept, 5)
        self.assertIn("Show item info (panel)", [e.label for e in got])
        self.assertEqual(key_of(got), key_of(flatten(self.ax, [self.root, self.panel],
                                                     app_name="Finder")))

    def test_window_list_only_hint_reads_no_nodes(self):
        self.ax.calls = 0
        got = self.obs.observe([ChangeHint("AXFocusedWindowChanged")])
        self.assertEqual(self.obs.stats.nodes_read, 0)
        self.assertEqual(self.obs.stats.mode, "incremental")
        self.assertEqual(key_of(got), key_of(self.full))

    def test_new_window_is_read_and_cached_window_is_kept(self):
        extra_root, _cb = make_panel("Extra")
        self.ax.app_root.windows.append(extra_root)
        self.ax.calls = 0
        got = self.obs.observe([ChangeHint("AXWindowCreated")])
        self.assertEqual(self.obs.stats.fresh_roots, 1)
        self.assertEqual(self.obs.stats.nodes_read, 3)
        self.assertEqual(len(got), len(self.full) + 2)
        self.assertEqual(key_of(got), key_of(flatten(self.ax, [self.root, self.panel,
                                                               extra_root],
                                                     app_name="Finder")))

    def test_window_title_change_rereads_that_window(self):
        self.panel.title = "View Options 2"
        got = self.obs.observe([ChangeHint("AXTitleChanged", self.panel)])
        self.assertEqual(self.obs.stats.fresh_roots, 1)
        self.assertIn("View Options 2", [e.meta.get("window") for e in got])
        self.assertEqual(key_of(got), key_of(flatten(self.ax, [self.root, self.panel],
                                                     app_name="Finder")))

    def test_unknown_hint_falls_back_to_a_full_read(self):
        stranger = FakeNode("AXGroup")
        self.ax.calls = 0
        got = self.obs.observe([ChangeHint("AXValueChanged", stranger)])
        self.assertEqual(self.obs.stats.mode, "fallback")
        self.assertEqual(self.obs.stats.nodes_read, self.obs._count_nodes())
        self.assertEqual(key_of(got), key_of(self.full))

    def test_no_hint_on_a_warm_cache_reads_full(self):
        self.cells[0].title = "alpha-new.txt"
        self.ax.calls = 0
        got = self.obs.observe(None)
        self.assertEqual(self.obs.stats.mode, "full")
        self.assertEqual(self.ax.calls, self.full_calls)
        self.assertIn("alpha-new.txt", [e.label for e in got])

    def test_bound_window_reads_only_the_bound_root(self):
        obs = IncrementalObserver(FakeDriver(self.ax))
        got = obs.observe(window="View Options")
        labels = [e.label for e in got]
        self.assertIn("Show item info", labels)
        self.assertNotIn("alpha.txt", labels)
        obs.observe([ChangeHint("AXValueChanged", self.checkbox)], window="View Options")
        self.assertEqual(obs.stats.nodes_read, 1)
        with self.assertRaises(WindowMismatch):
            obs.observe(window="not a window")

    def test_hint_from_change_maps_the_loop_change(self):
        change = Change(1.0, "ax", "AXValueChanged",
                        {"element": self.cells[0], "window": "skyfall-eval"})
        hint = hint_from_change(change)
        self.assertEqual(hint.name, "AXValueChanged")
        self.assertIs(hint.element, self.cells[0])
        self.assertEqual(hint.window, "skyfall-eval")

    def test_invalidate_makes_the_next_read_cold(self):
        self.obs.invalidate()
        self.assertFalse(self.obs.warm)
        self.obs.observe()
        self.assertEqual(self.obs.stats.mode, "cold")


class FrozenCostTests(unittest.TestCase):
    def test_leaf_change_on_frozen_finder_tree_is_small(self):
        surfaces = load_surfaces()
        ax = surfaces["Hybrid Folder"]
        obs = IncrementalObserver(FakeDriver(ax), depth=14, limit=400)
        obs.observe()
        full_calls = ax.calls
        self.assertGreaterEqual(full_calls, 600)
        root = ax.app_root.windows[0]
        leaf = root
        stack = [root]
        while stack:
            node = stack.pop()
            if not node.children:
                leaf = node
                break
            stack.extend(node.children)
        ax.calls = 0
        obs.observe([ChangeHint("AXValueChanged", leaf)])
        self.assertLessEqual(ax.calls, 20)
        self.assertEqual(obs.stats.nodes_read, 1)


if __name__ == "__main__":
    unittest.main()
