"""Crop observation path: ScreenCaptureKit helper protocol and crop-vision policy."""

from __future__ import annotations

import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from harness.elements import Element
from harness.skyfall_clip import ClipCapturer, ClipShot, CropVisionPolicy, clip_to_shot
from harness.skyfall_shot import Rect
from harness.skyfall_vision import Shot, StubGrounder, WindowTarget, png_size


def write_png(path: Path, width: int, height: int) -> None:
    rows = b"".join(b"\x00" + b"\xff\x00\x00" * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(
            ">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head)
                     + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


FAKE_HELPER = r'''
import json, struct, sys, zlib
def write_png(path, w, h):
    rows = b"".join(b"\x00" + b"\xff\x00\x00" * w for _ in range(h))
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    head = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    open(path, "wb").write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
for line in sys.stdin:
    req = json.loads(line)
    if req.get("cmd") == "quit": break
    scope = req["scope"]
    if scope == "region":
        r = req["rect"]; w, h = r[2] * 2, r[3] * 2
    else:
        r = [0, 0, 100, 60]; w, h = 200, 120
    write_png(req["out"], w, h)
    print(json.dumps({"ok": True, "scope": scope, "out": req["out"], "width": w, "height": h,
                      "rect": r, "scale": 2.0, "capture_ms": 7.5, "encode_ms": 1.5,
                      "bytes": 123}), flush=True)
'''


class FakeBase:
    def __init__(self, choice=None):
        self.choice = choice
        self.last = choice
        self.calls = 0

    def choose(self, query, elements):
        self.calls += 1
        return self.choice


class PickingBase(FakeBase):
    def __init__(self, element):
        super().__init__()
        self.element = element

    def choose(self, query, elements):
        self.calls += 1
        return type("C", (), {"element": self.element, "detail": "picked", "calls": 0,
                              "by": "pruner"})()


class RefusingBase(FakeBase):
    def choose(self, query, elements):
        self.calls += 1
        return type("C", (), {"element": None, "detail": "refused", "calls": 0,
                              "by": "none"})()


class TestClipCapturer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.helper = self.dir / "fake-helper"
        self.helper.write_text(f"#!{sys.executable}\n" + FAKE_HELPER)
        self.helper.chmod(0o755)
        self.cap = ClipCapturer(self.dir / "shots", helper=self.helper)

    def tearDown(self):
        self.cap.close()
        self.tmp.cleanup()

    def test_region_capture(self):
        shot = self.cap.capture("region", rect=Rect(10, 20, 30, 40), name="r")
        self.assertEqual(shot.source, "screencapturekit")
        self.assertEqual(shot.rect, Rect(10, 20, 30, 40))
        self.assertEqual((shot.width, shot.height), (60, 80))
        self.assertEqual(png_size(shot.path), (60, 80))
        self.assertGreater(shot.roundtrip_ms, 0)
        self.assertEqual(shot.capture_ms, 7.5)
        self.assertEqual(shot.scale, 2.0)

    def test_window_capture_uses_cg_bounds(self):
        wins = [{"id": 42, "layer": 0, "owner": "TextEdit", "bounds": (20, 30, 100, 50)}]
        with mock.patch("harness.skyfall_shot.cg_windows", return_value=wins):
            shot = self.cap.capture("window", window_id=42, name="w")
        self.assertEqual(shot.window_ids, (42,))
        self.assertEqual(shot.scope, "window")
        # the window server's bounds win over the helper's own rect
        self.assertEqual(shot.rect, Rect(20, 30, 100, 50))

    def test_clip_to_shot_maps_grid_into_rect(self):
        shot = self.cap.capture("region", rect=Rect(100, 200, 300, 150), name="m")
        vision_shot = clip_to_shot(shot)
        self.assertIsInstance(vision_shot, Shot)
        self.assertEqual(vision_shot.target.frame, (100, 200, 300, 150))
        grounder = StubGrounder(grid=(500, 500))
        result = grounder.ground(vision_shot, "button")
        self.assertEqual(result.point, (250, 275))


class TestCropVisionPolicy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.capturer = mock.Mock()

    def tearDown(self):
        self.tmp.cleanup()

    def _shot(self, rect=Rect(20, 30, 100, 50), wid=42):
        path = self.dir / "crop.png"
        write_png(path, 200, 100)
        return ClipShot(scope="window", path=path, rect=rect, width=200, height=100,
                        capture_ms=7.0, source="screencapturekit", bytes=4321,
                        window_ids=(wid,), scale=2.0, encode_ms=1.0, roundtrip_ms=9.0)

    def test_base_pick_skips_the_crop(self):
        base = PickingBase(Element("button", "Save", 10, 10, 20, 20, "ax"))
        grounder = StubGrounder(grid=(500, 500))
        policy = CropVisionPolicy(base, capturer=self.capturer, grounder=grounder)
        choice = policy.choose("Save", [Element("button", "Save", 10, 10, 20, 20, "ax")])
        self.assertEqual(choice.element.label, "Save")
        self.capturer.capture.assert_not_called()
        self.assertEqual(grounder.calls, [])

    def test_refusal_crops_the_window_and_grounds(self):
        self.capturer.capture.return_value = self._shot()
        grounder = StubGrounder(grid=(500, 500), call_ms=1500.0)
        policy = CropVisionPolicy(RefusingBase(), capturer=self.capturer, grounder=grounder)
        with mock.patch.object(CropVisionPolicy, "_window_for_query",
                               return_value=(42, Rect(20, 30, 100, 50), "window")):
            choice = policy.choose("arrow link", [Element("button", "Reload", 0, 0, 20, 20, "ax")])
        self.assertEqual(choice.by, "vision-crop")
        # centre of the 20,30,100,50 window in display points
        self.assertEqual((choice.element.x + 1, choice.element.y + 1), (70, 55))
        step = policy.steps[-1]
        self.assertEqual(step["outcome"], "landed")
        self.assertEqual(step["trigger"], "no-match")
        self.assertEqual(step["bytes"], 4321)

    def test_element_region_is_preferred_when_smaller(self):
        self.capturer.capture.return_value = self._shot(rect=Rect(0, 0, 600, 400))
        self.capturer.crop.return_value = self._shot(rect=Rect(100, 100, 80, 40))
        grounder = StubGrounder(grid=(500, 500))
        policy = CropVisionPolicy(RefusingBase(), capturer=self.capturer, grounder=grounder)
        els = [Element("link", "Vision lab link", 100, 100, 80, 40, "ax")]
        with mock.patch.object(CropVisionPolicy, "_window_for_query",
                               return_value=(42, Rect(100, 100, 80, 40), "window")):
            choice = policy.choose("Vision lab link", els)
        self.capturer.crop.assert_called_once()
        self.assertEqual((choice.element.x + 1, choice.element.y + 1), (140, 120))

    def test_element_match_needs_every_query_word(self):
        policy = CropVisionPolicy(RefusingBase(), capturer=self.capturer,
                                  grounder=StubGrounder(grid=(500, 500)))
        wins = [{"id": 42, "layer": 0, "owner": "Safari", "bounds": (0, 0, 1000, 800)}]
        els = [Element("link", "Notify Lab", 229, 133, 149, 38, "ax"),
               Element("link", "Vision lab", 300, 200, 120, 30, "ax")]
        with mock.patch("harness.skyfall_clip.cg_windows", return_value=wins):
            wid, rect, _ = policy._window_for_query("Vision lab", els)
        self.assertEqual(wid, 42)
        self.assertEqual(rect, Rect(300, 200, 120, 30))

    def test_big_tree_trigger_label(self):
        self.capturer.capture.return_value = self._shot()
        grounder = StubGrounder(grid=(0, 0))
        policy = CropVisionPolicy(RefusingBase(), capturer=self.capturer, grounder=grounder,
                                  max_nodes=3)
        elements = [Element("group", "x", 0, 0, 5, 5, "ax") for _ in range(5)]
        with mock.patch.object(CropVisionPolicy, "_window_for_query",
                               return_value=(42, Rect(20, 30, 100, 50), "window")):
            policy.choose("Q", elements)
        self.assertEqual(policy.steps[-1]["trigger"], "big-tree")


if __name__ == "__main__":
    unittest.main()
