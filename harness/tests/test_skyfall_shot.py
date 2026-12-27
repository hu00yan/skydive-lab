"""Scoped screenshot observations: rect math, capture args, crop mapping."""

from __future__ import annotations

import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from harness import skyfall_shot
from harness.skyfall_shot import (Rect, ShotCapturer, ShotObservation, app_rect,
                                  crop_observation, crop_png, mean_abs_diff,
                                  rgba_pixels, window_rect)
from harness.skyfall_vision import VisionError, png_size


def write_png(path: Path, width: int, height: int, colour=(255, 0, 0)) -> None:
    rows = b"".join(b"\x00" + bytes(colour) * 3 * width for _ in range(height))
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(
            ">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head)
                     + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class TestRects(unittest.TestCase):
    def test_union_and_clamp(self):
        a, b = Rect(10, 20, 100, 50), Rect(80, 40, 100, 100)
        self.assertEqual(a.union(b), Rect(10, 20, 170, 120))
        self.assertEqual(Rect(-10, -5, 50, 50).clamp(Rect(0, 0, 1000, 800)),
                         Rect(0, 0, 40, 45))
        self.assertEqual(Rect(10, 20, 30, 40).to_pixels(2.0), (20, 40, 60, 80))


class TestCapture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.calls: list[tuple[list[str], Path]] = []

    def tearDown(self):
        self.tmp.cleanup()

    def runner(self, args: list[str], path: Path):
        self.calls.append((list(args), path))
        # screencapture -R x,y,w,h is at 2x pixels; a window capture matches its rect.
        if "-R" in args:
            x, y, w, h = (int(v) for v in args[args.index("-R") + 1].split(","))
            write_png(path, w * 2, h * 2)
        else:
            write_png(path, 200, 100)

    def test_screen_scope(self):
        cap = ShotCapturer(self.dir, runner=self.runner)
        area = Rect(0, 0, 1000, 800)
        with mock.patch.object(skyfall_shot, "screen_rect", return_value=(area, 2.0)):
            obs = cap.capture("screen")
        self.assertEqual(obs.scope, "screen")
        self.assertEqual(obs.rect, area)
        self.assertEqual(self.calls[0][0], [])
        self.assertEqual(obs.bytes, obs.path.stat().st_size)

    def test_region_and_app_scopes(self):
        cap = ShotCapturer(self.dir, runner=self.runner)
        with mock.patch.object(skyfall_shot, "screen_rect", return_value=(Rect(0, 0, 1000, 800), 2.0)):
            obs = cap.capture("region", rect=Rect(100, 50, 300, 200))
            self.assertEqual((obs.width, obs.height), (600, 400))
            self.assertEqual(self.calls[-1][0], ["-R", "100,50,300,200"])
            wins = [{"id": 7, "layer": 0, "owner": "TextEdit", "bounds": (10, 10, 100, 100)},
                    {"id": 8, "layer": 0, "owner": "TextEdit", "bounds": (200, 300, 50, 60)},
                    {"id": 9, "layer": 1, "owner": "TextEdit", "bounds": (0, 0, 5, 5)}]
            with mock.patch.object(skyfall_shot, "cg_windows", return_value=wins):
                obs = cap.capture("app", app="textedit")
            self.assertEqual(obs.rect, Rect(10, 10, 240, 350))
            self.assertEqual(obs.window_ids, (7, 8))
            self.assertEqual(self.calls[-1][0], ["-R", "10,10,240,350"])

    def test_window_scope(self):
        cap = ShotCapturer(self.dir, runner=self.runner)
        wins = [{"id": 42, "layer": 0, "owner": "TextEdit", "bounds": (20, 30, 100, 50)}]
        with mock.patch.object(skyfall_shot, "screen_rect", return_value=(Rect(0, 0, 1000, 800), 2.0)), \
             mock.patch.object(skyfall_shot, "cg_windows", return_value=wins):
            obs = cap.capture("window", window_id=42)
        self.assertEqual(obs.rect, Rect(20, 30, 100, 50))
        self.assertEqual(self.calls[-1][0], ["-o", "-l", "42"])

    def test_window_missing(self):
        with mock.patch.object(skyfall_shot, "cg_windows", return_value=[]):
            with self.assertRaises(VisionError):
                window_rect(42)

    def test_app_missing(self):
        with mock.patch.object(skyfall_shot, "cg_windows", return_value=[]):
            with self.assertRaises(VisionError):
                app_rect("NoSuchApp")


class TestCrop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_crop_png_keeps_pixels(self):
        src, dst = self.dir / "src.png", self.dir / "dst.png"
        write_png(src, 80, 60)
        crop_png(src, dst, 10, 5, 30, 20)
        self.assertEqual(png_size(dst), (30, 20))
        self.assertEqual(rgba_pixels(dst)[:2], (30, 20))
        self.assertEqual(mean_abs_diff(src, src), 0.0)
        with self.assertRaises(VisionError):
            mean_abs_diff(src, dst)

    def test_crop_observation_maps_points_back(self):
        src = self.dir / "screen.png"
        write_png(src, 2000, 1600)  # 1000x800 points at 2x
        full = ShotObservation(scope="screen", path=src, rect=Rect(0, 0, 1000, 800),
                               width=2000, height=1600, capture_ms=1.0, source="screencapture")
        obs = crop_observation(full, Rect(100, 50, 300, 200), path=self.dir / "crop.png")
        self.assertEqual(obs.source, "crop")
        self.assertEqual((obs.width, obs.height), (600, 400))
        self.assertEqual(obs.rect, Rect(100, 50, 300, 200))
        # centre of the crop in pixels -> display points
        self.assertEqual(obs.to_points(300, 200), (250, 150))

    def test_crop_outside_raises(self):
        src = self.dir / "screen.png"
        write_png(src, 200, 160)
        full = ShotObservation(scope="screen", path=src, rect=Rect(0, 0, 100, 80),
                               width=200, height=160, capture_ms=1.0, source="screencapture")
        with self.assertRaises(VisionError):
            crop_observation(full, Rect(120, 90, 20, 20), path=self.dir / "bad.png")
        # a rect that hangs over the edge is clipped to what the image covers
        edge = crop_observation(full, Rect(90, 70, 50, 50), path=self.dir / "edge.png")
        self.assertEqual((edge.width, edge.height), (20, 20))


if __name__ == "__main__":
    unittest.main()
