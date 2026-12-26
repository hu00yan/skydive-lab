"""Tests for the live incremental observation path in `DriverDevice`."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from experiments.observe_bench import FakeAX, FakeDriver, FakeNode  # noqa: E402
from harness import skyfall_notify  # noqa: E402
from harness.driver_macos import flatten  # noqa: E402
from harness.elements import Element  # noqa: E402
from harness.skyfall_agent import DriverDevice  # noqa: E402
from harness.skyfall_observe import IncrementalObserver  # noqa: E402


def make_tree():
    root = FakeNode("AXWindow", title="skyfall-eval", x=0, y=0, w=800, h=600)
    toolbar = root.add(FakeNode("AXGroup", x=0, y=0, w=800, h=40))
    button = toolbar.add(FakeNode("AXRadioButton", title="list view", x=10, y=10,
                                  w=40, h=24, actions=["AXPress"]))
    content = root.add(FakeNode("AXScrollArea", x=0, y=40, w=800, h=560))
    grid = content.add(FakeNode("AXGroup", x=0, y=40, w=800, h=560))
    cells = [grid.add(FakeNode("AXImage", title=name, x=20 + i * 100, y=60,
                               w=80, h=80, actions=["AXPress"]))
             for i, name in enumerate(("alpha.txt", "beta.txt"))]
    return root, button, grid, cells


class FakeEvent:
    def __init__(self, seq, name, element=None):
        self.seq = seq
        self.name = name
        self.element = element


class FakeStream:
    def __init__(self, pid=None):
        self.pid = pid
        self.events = []
        self.raw = 0
        self.dropped = 0
        self.stopped = False
        self.retained = 0

    def start(self):
        return self

    def stop(self):
        self.stopped = True
        self.release_retained()

    def release_retained(self):
        self.retained = 0

    def pump(self, seconds):
        return self.events

    def push(self, name, element=None):
        self.raw += 1
        self.events.append(FakeEvent(self.raw, name, element))


class LiveDriver(FakeDriver):
    def __init__(self, ax, front="Finder"):
        super().__init__(ax)
        self.front = front

    def capabilities(self):
        return SimpleNamespace(tree=True, reason="")

    def frontmost(self):
        return self.front

    def elements(self, **kw):
        raise AssertionError("incremental path must not fall back to elements()")


class FakeActDriver(LiveDriver):
    def __init__(self, ax, front="Finder"):
        super().__init__(ax, front)
        self.acted = []

    def act(self, action, element=None, text=""):
        self.acted.append((action, None if element is None else element.label))
        return {"did": "executed"}


class LiveObserveTests(unittest.TestCase):
    def setUp(self):
        self.root, self.button, self.grid, self.cells = make_tree()
        self.ax = FakeAX(windows=[self.root])
        self.driver = FakeActDriver(self.ax)
        self.streams = []

        def factory(pid, **kw):
            stream = FakeStream(pid)
            self.streams.append(stream)
            return stream

        self._orig = skyfall_notify.NotificationStream
        skyfall_notify.NotificationStream = factory
        self.device = DriverDevice(self.driver, window_bindings={"Finder": "skyfall-eval"},
                                   incremental=True)
        self.cold = self.device.observe()

    def tearDown(self):
        skyfall_notify.NotificationStream = self._orig

    def test_cold_read_then_unchanged_tree_is_carried_without_ax_reads(self):
        self.assertEqual(self.device.last_mode, "cold")
        self.assertTrue(self.device.last_exact)
        self.assertGreater(self.ax.calls, 20)
        self.ax.calls = 0
        again = self.device.observe()
        self.assertEqual(self.device.last_mode, "carry")
        self.assertFalse(self.device.last_exact)
        self.assertEqual(self.ax.calls, 0)
        self.assertEqual([e.label for e in again], [e.label for e in self.cold])

    def test_a_notified_change_rereads_only_that_branch(self):
        self.ax.calls = 0
        self.cells[1].title = "beta-new.txt"
        self.streams[-1].push("AXValueChanged", self.cells[1])
        got = self.device.observe()
        self.assertEqual(self.device.last_mode, "incremental")
        self.assertFalse(self.device.last_exact)
        self.assertIn("beta-new.txt", [e.label for e in got])
        self.assertLess(self.ax.calls, 20)

    def test_full_read_gate_sees_a_change_the_stream_did_not_announce(self):
        self.cells[0].title = "alpha-silent.txt"
        got = self.device.observe()
        self.assertNotIn("alpha-silent.txt", [e.label for e in got])
        self.assertFalse(self.device.last_exact)
        full = self.device.observe(fresh=True)
        self.assertEqual(self.device.last_mode, "cold")
        self.assertTrue(self.device.last_exact)
        self.assertIn("alpha-silent.txt", [e.label for e in full])

    def test_dropped_events_force_a_full_read(self):
        self.streams[-1].dropped = 3
        self.cells[0].title = "alpha-dropped.txt"
        got = self.device.observe()
        self.assertEqual(self.device.last_mode, "cold")
        self.assertTrue(self.device.last_exact)
        self.assertIn("alpha-dropped.txt", [e.label for e in got])

    def test_app_switch_starts_a_fresh_cold_read(self):
        self.streams[-1].push("AXValueChanged", self.cells[0])
        self.driver.front = "TextEdit"
        self.device.observe()
        self.assertEqual(self.device.last_mode, "cold")
        self.assertTrue(self.streams[0].stopped)
        self.assertEqual(len(self.streams), 2)

    def test_stale_target_is_relocated_on_a_full_reread(self):
        target = next(e for e in self.cold if e.label == "beta.txt")
        self.cells[1].x = 500
        self.streams[-1].push("AXLayoutChanged", self.grid)
        receipt = self.device.act("click", target)
        self.assertEqual(receipt.get("did"), "executed")
        self.assertEqual(self.driver.acted[-1], ("click", "beta.txt"))
        fresh = self.device._inc_elements
        moved = next(e for e in fresh if e.label == "beta.txt")
        self.assertEqual(moved.x, 500)

    def test_gone_target_is_not_clicked(self):
        target = next(e for e in self.cold if e.label == "beta.txt")
        self.grid.children = [c for c in self.grid.children if c is not self.cells[1]]
        self.streams[-1].push("AXUIElementDestroyed", self.cells[1])
        receipt = self.device.act("click", target)
        self.assertTrue(receipt.get("stale"))
        self.assertEqual(self.driver.acted, [])

    def test_selected_flag_has_flatten_parity(self):
        self.cells[0].__dict__["selected"] = True
        ax = self.ax

        class SelectedAX(FakeAX):
            def attr(self, element, name):
                if name == "AXSelected":
                    return bool(getattr(element, "selected", False))
                return super().attr(element, name)

        sax = SelectedAX(windows=[self.root])
        obs = IncrementalObserver(FakeDriver(sax))
        got = obs.observe()
        want = flatten(sax, [self.root], app_name="Finder")
        key = lambda els: [(e.role, e.label, e.meta.get("selected")) for e in els]
        self.assertEqual(key(got), key(want))
        self.assertTrue(any(e.meta.get("selected") for e in got))

    def test_env_kill_switch_turns_incremental_off(self):
        from harness.skyfall_agent import incremental_default
        import os
        prev = os.environ.get("SKYFALL_INCREMENTAL")
        try:
            os.environ.pop("SKYFALL_INCREMENTAL", None)
            self.assertFalse(incremental_default())
            os.environ["SKYFALL_INCREMENTAL"] = "1"
            self.assertTrue(incremental_default())
        finally:
            if prev is None:
                os.environ.pop("SKYFALL_INCREMENTAL", None)
            else:
                os.environ["SKYFALL_INCREMENTAL"] = prev


if __name__ == "__main__":
    unittest.main()
