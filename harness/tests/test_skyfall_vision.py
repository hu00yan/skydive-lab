"""Vision fallback: grid mapping, capture checks, wrapper, and the loop integration.

No screen, no model: shots come from `StubGrabber` or a fake `screencapture`
runner, and the grounder is `StubGrounder` with a fixed grid point.
"""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from harness.elements import Element
from harness.policy import Choice, pruner_choice
from harness.skyfall_loop import Change, ListSource, SkyfallLoop, SystemClock
from harness.skyfall_vision import (PNG_1X1, GemmaGrounder, GroundResult, Shot, StubGrabber,
                                    StubGrounder, VisionError, VisionFallback, WindowGrabber,
                                    WindowTarget, _check_frame, grid_to_point, has_labelled,
                                    png_size)


def png_with_size(path: Path, width: int, height: int) -> None:
    head = bytearray(PNG_1X1[:24])
    head[16:24] = struct.pack(">II", width, height)
    path.write_bytes(bytes(head) + PNG_1X1[24:])


def target(x=100, y=50, w=400, h=200, scale=2.0, window_id=7) -> WindowTarget:
    return WindowTarget(window_id=window_id, frame=(x, y, w, h), scale=scale)


class FakeRefuser:
    """A base policy that always refuses, with a reason the wrapper keeps."""

    def __init__(self):
        self.calls = 0

    def choose(self, query, elements):
        self.calls += 1
        return Choice(None, "none", 0.1, detail="tree did not decide")


class FakePicker:
    def choose(self, query, elements):
        return Choice(elements[0], "pruner", 0.1, detail="pruner picked")


class TestGridMapping(unittest.TestCase):
    def test_centre_and_corners(self):
        shot = Shot(Path("x.png"), target(x=100, y=50, w=400, h=200, scale=2.0),
                    width=800, height=400, capture_ms=1.0)
        self.assertEqual(grid_to_point((500, 500), shot), (300, 150))
        self.assertEqual(grid_to_point((0, 0), shot), (100, 50))
        self.assertEqual(grid_to_point((1000, 1000), shot), (500, 250))
        self.assertEqual(grid_to_point((250, 750), shot), (400, 100))

    def test_bad_grid_is_none(self):
        shot = Shot(Path("x.png"), target(), width=800, height=400, capture_ms=0.0)
        self.assertIsNone(grid_to_point(None, shot))
        self.assertIsNone(grid_to_point((-1, 500), shot))
        self.assertIsNone(grid_to_point((500, 1001), shot))

    def test_odd_scale_maps_by_axis(self):
        shot = Shot(Path("x.png"), target(x=0, y=0, w=300, h=100, scale=1.0),
                    width=900, height=300, capture_ms=0.0)
        self.assertEqual(grid_to_point((500, 500), shot), (150, 50))


class TestCaptureChecks(unittest.TestCase):
    def test_png_size_reads_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.png"
            png_with_size(path, 640, 480)
            self.assertEqual(png_size(path), (640, 480))
            path.write_bytes(b"not a png")
            with self.assertRaises(VisionError):
                png_size(path)

    def test_frame_check_accepts_exact_and_refuses_thumbnail(self):
        t = target(w=400, h=200, scale=2.0)
        _check_frame(t, 800, 400, 0.02)
        with self.assertRaises(VisionError):
            _check_frame(t, 156, 78, 0.02)            # the thumbnail macOS hands back
        with self.assertRaises(VisionError):
            _check_frame(t, 400, 200, 0.02)           # half scale: stale frame/scale

    def test_window_grabber_runs_screencapture_and_returns_shot(self):
        with tempfile.TemporaryDirectory() as tmp:
            seen: list[list[str]] = []

            def runner(args):
                seen.append(args)
                Path(args[-1]).write_bytes(b"")
                png_with_size(Path(args[-1]), 800, 400)

            grabber = WindowGrabber(out_dir=Path(tmp), runner=runner)
            shot = grabber.grab(target(), name="s1")
            self.assertEqual(shot.width, 800)
            self.assertEqual(shot.height, 400)
            self.assertEqual(shot.target.window_id, 7)
            self.assertEqual(seen[0][:7], ["screencapture", "-x", "-o", "-t", "png", "-l", "7"])

    def test_window_grabber_refuses_a_thumbnail(self):
        with tempfile.TemporaryDirectory() as tmp:
            def runner(args):
                png_with_size(Path(args[-1]), 156, 78)

            grabber = WindowGrabber(out_dir=Path(tmp), runner=runner)
            with self.assertRaises(VisionError):
                grabber.grab(target(), name="s2")

    def test_stub_grabber_default_size_is_frame_times_scale(self):
        shot = StubGrabber().grab(target(w=400, h=200, scale=2.0))
        self.assertEqual((shot.width, shot.height), (800, 400))
        self.assertEqual(shot.path.read_bytes(), PNG_1X1)


class TestFallback(unittest.TestCase):
    def setUp(self):
        self.target = target(x=100, y=50, w=400, h=200, scale=2.0)
        self.shot_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.shot_dir.cleanup)

    def fallback(self, **kw):
        opts = dict(target=lambda: self.target,
                    grabber=StubGrabber(out_dir=Path(self.shot_dir.name), capture_ms=12.0),
                    grounder=StubGrounder(grid=(250, 750), call_ms=1290.0))
        opts.update(kw)
        return VisionFallback(FakeRefuser(), **opts)

    def test_policy_choice_passes_through_without_capture(self):
        grabber = StubGrabber(out_dir=Path(self.shot_dir.name))
        fb = VisionFallback(FakePicker(), target=lambda: self.target, grabber=grabber,
                            grounder=StubGrounder())
        choice = fb.choose("Click Save", [Element("button", "Save", 1, 2, 3, 4, "ax")])
        self.assertEqual(choice.by, "pruner")
        self.assertEqual(grabber.calls, 0)
        self.assertEqual(fb.steps, [])

    def test_labelled_tree_refusal_is_not_sent_to_vision(self):
        grabber = StubGrabber(out_dir=Path(self.shot_dir.name))
        fb = self.fallback(grabber=grabber)
        choice = fb.choose("Click the third one", [Element("button", "Save", 1, 2, 3, 4, "ax")])
        self.assertIsNone(choice.element)
        self.assertEqual(grabber.calls, 0)
        self.assertIn("vision skipped", choice.detail)

    def test_unlabelled_tree_gets_a_point(self):
        fb = self.fallback()
        elements = [Element("group", "", 100, 50, 400, 200, "ax")]
        choice = fb.choose("Click the red button", elements)
        self.assertIsNotNone(choice.element)
        self.assertEqual(choice.by, "vision")
        self.assertEqual(choice.calls, 1)
        el = choice.element
        # grid (y=250, x=750) -> (400, 100), a 2x2 box centred exactly there
        self.assertEqual((el.cx, el.cy), (400, 100))
        self.assertEqual(el.source, "vision")
        step = fb.steps[-1]
        self.assertEqual(step.outcome, "landed")
        self.assertEqual(step.point, (400, 100))
        self.assertEqual(step.capture_ms, 12.0)
        self.assertEqual(step.call_ms, 1290.0)
        self.assertGreaterEqual(step.total_ms, 1290.0)
        self.assertEqual(step.window_id, 7)

    def test_empty_tree_also_falls_back(self):
        fb = self.fallback()
        choice = fb.choose("Click the red button", [])
        self.assertEqual(choice.by, "vision")

    def test_grounder_refusal_is_a_choice_refusal(self):
        fb = self.fallback(grounder=StubGrounder(grid=None, call_ms=5.0))
        choice = fb.choose("Click the red button", [Element("group", "", 0, 0, 9, 9, "ax")])
        self.assertIsNone(choice.element)
        self.assertEqual(fb.steps[-1].outcome, "no-point")
        self.assertIn("vision declined", choice.detail)

    def test_grounder_exception_is_a_refusal(self):
        fb = self.fallback(grounder=StubGrounder(error="engine exploded", call_ms=3.0))
        choice = fb.choose("Click the red button", [Element("group", "", 0, 0, 9, 9, "ax")])
        self.assertIsNone(choice.element)
        self.assertEqual(fb.steps[-1].outcome, "no-point")

    def test_capture_failure_is_recorded_not_raised(self):
        fb = self.fallback(grabber=StubGrabber(error="window not on screen"))
        choice = fb.choose("Click the red button", [Element("group", "", 0, 0, 9, 9, "ax")])
        self.assertIsNone(choice.element)
        self.assertIn("vision capture failed", choice.detail)
        self.assertEqual(fb.steps[-1].outcome, "error")

    def test_no_grounder_declines_cleanly(self):
        fb = VisionFallback(FakeRefuser(), target=lambda: self.target)
        choice = fb.choose("Click it", [Element("group", "", 0, 0, 9, 9, "ax")])
        self.assertIsNone(choice.element)
        self.assertIn("vision unavailable", choice.detail)

    def test_summary_counts_and_latency(self):
        fb = self.fallback()
        for _ in range(3):
            fb.choose("Click the red button", [Element("group", "", 0, 0, 9, 9, "ax")])
        s = fb.summary()
        self.assertEqual((s["attempts"], s["landed"], s["errors"]), (3, 3, 0))
        self.assertEqual(s["capture_p50_ms"], 12.0)
        self.assertEqual(s["call_p50_ms"], 1290.0)


class TestLoopIntegration(unittest.TestCase):
    def test_loop_acts_at_the_grounded_point_and_verifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = WindowTarget(window_id=9, frame=(100, 50, 400, 200), scale=2.0)
            fb = VisionFallback(
                FakeRefuser(), target=lambda: target,
                grabber=StubGrabber(out_dir=Path(tmp), capture_ms=5.0),
                grounder=StubGrounder(grid=(250, 750), call_ms=100.0))

            clicked: list[tuple[str, int, int]] = []
            state = {"done": False}

            def observe():
                els = [Element("group", "", 100, 50, 400, 200, "ax")]
                if state["done"]:
                    els.append(Element("text", "Done", 10, 10, 50, 20, "ax"))
                return els

            def act(action):
                clicked.append((action.kind, action.element.cx, action.element.cy))
                state["done"] = True

            loop = SkyfallLoop("Click the red button", source=ListSource([Change(0.0, "fake")]),
                               observe=observe, policy=fb, act=act, clock=SystemClock())
            records = loop.run_once()
            self.assertEqual(len(records), 1)
            rec = records[0]
            self.assertEqual(rec.outcome, "verified")
            self.assertEqual(rec.by, "vision")
            self.assertEqual(rec.calls, 1)
            self.assertEqual(clicked, [("click", 400, 100)])
            self.assertEqual(rec.target["x"] + rec.target["w"] // 2, 400)
            self.assertEqual(rec.target["y"] + rec.target["h"] // 2, 100)
            self.assertEqual(len(fb.steps), 1)


class TestHasLabelled(unittest.TestCase):
    def test_empty_labels_are_not_labels(self):
        self.assertFalse(has_labelled([]))
        self.assertFalse(has_labelled([Element("group", "", 0, 0, 1, 1, "ax")]))
        self.assertTrue(has_labelled([Element("group", "", 0, 0, 1, 1, "ax"),
                                      Element("button", "Go", 0, 0, 1, 1, "ax")]))


class TestGemmaGrounder(unittest.TestCase):
    class FakeModel:
        def __init__(self, grid=(250, 750), raw="[250, 750]"):
            self.grid = grid
            self.raw = raw
            self.calls = 0
            self.closed = False

        def ground(self, path, target):
            self.calls += 1
            self.last = (path, target)
            return self.grid, self.raw, 1234.0

        def close(self):
            self.closed = True

    def test_ground_maps_grid_to_screen_point(self):
        fake = self.FakeModel(grid=(250, 750))
        grounder = GemmaGrounder(model=fake)
        shot = StubGrabber().grab(target(x=100, y=50, w=400, h=200, scale=2.0))
        result = grounder.ground(shot, "the red button")
        self.assertEqual(result.point, (400, 100))
        self.assertEqual(result.grid, (250, 750))
        self.assertEqual(result.call_ms, 1234.0)
        self.assertEqual(result.error, "")
        self.assertEqual(fake.calls, 1)
        self.assertEqual(fake.last[1], "the red button")
        self.assertEqual(grounder.calls, 1)

    def test_unparseable_reply_is_a_no_point(self):
        grounder = GemmaGrounder(model=self.FakeModel(grid=None, raw="I cannot see the image."))
        shot = StubGrabber().grab(target())
        result = grounder.ground(shot, "the red button")
        self.assertIsNone(result.point)
        self.assertIn("no usable point", result.error)

    def test_model_exception_is_reported_not_raised(self):
        class Boom:
            def ground(self, path, target):
                raise RuntimeError("vision backend missing")

        grounder = GemmaGrounder(model=Boom())
        shot = StubGrabber().grab(target())
        result = grounder.ground(shot, "the red button")
        self.assertIsNone(result.point)
        self.assertIn("vision backend missing", result.error)
        self.assertEqual(grounder.calls, 0)


class LinkVisionTests(unittest.TestCase):
    def test_crops_the_image_only_link_frame_and_grounds_it(self):
        from harness.elements import Element
        from harness.skyfall_vision import ImageLinkVision

        seen = []

        class Recorder:
            def grab(self, target, name="shot"):
                seen.append((target.frame, name))
                return StubGrabber().grab(target, name=name)

        links = [
            Element("link", "go.svg", 229, 267, 80, 40, "ax", 1.0,
                    {"image_only": True, "actions": ["AXPress"]}),
            Element("link", "Back to home", 229, 380, 89, 19, "ax", 1.0, {}),
        ]
        vision = ImageLinkVision(grabber=Recorder(), grounder=StubGrounder(grid=(500, 500)),
                                 scale=2.0)
        choice = vision("arrow link", links)
        self.assertIsNotNone(choice.element)
        self.assertEqual(choice.element.label, "go.svg")
        self.assertEqual(choice.by, "vision")
        self.assertEqual(choice.calls, 1)
        self.assertEqual(seen, [((229, 267, 80, 40), "link-vision-1")])
        summary = vision.summary()
        self.assertEqual(summary["attempts"], 1)
        self.assertEqual(summary["landed"], 1)
        self.assertEqual(summary["hit_rate"], 1.0)

    def test_no_image_only_link_means_no_capture(self):
        from harness.elements import Element
        from harness.skyfall_vision import ImageLinkVision

        class Never:
            def grab(self, target, name="shot"):
                raise AssertionError("no capture expected")

        links = [Element("link", "Plain details link", 229, 330, 100, 19, "ax", 1.0, {})]
        vision = ImageLinkVision(grabber=Never(), grounder=StubGrounder())
        self.assertIsNone(vision("arrow link", links))

    def test_region_grabber_screencaptures_the_frame_rect(self):
        from harness.skyfall_vision import RegionGrabber

        calls = []

        def runner(args):
            calls.append(args)
            png_with_size(Path(args[-1]), 160, 80)

        with tempfile.TemporaryDirectory() as tmp:
            grabber = RegionGrabber(out_dir=Path(tmp), runner=runner)
            shot = grabber.grab(target(x=100, y=50, w=80, h=40, scale=2.0))
        self.assertEqual(calls[0][-2], "100,50,80,40")
        self.assertEqual((shot.width, shot.height), (160, 80))
        self.assertEqual(shot.frame, (100, 50, 80, 40))


if __name__ == "__main__":
    unittest.main()
