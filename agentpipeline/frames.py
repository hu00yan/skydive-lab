"""Frame sources: synthetic scene, macOS screencapture, pluggable backends.

A Frame is a flat RGB byte buffer plus geometry. Everything downstream
(sampler, budget scaler) works on that representation only, so a Windows
(DXGI) or iOS (ReplayKit) backend slots in without touching the pipeline.
"""

from __future__ import annotations

import random
import struct
import subprocess
import tempfile
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Frame:
    width: int
    height: int
    rgb: bytes
    ts_ns: int

    def luma_row(self, y: int, step: int = 1) -> bytes:
        base = y * self.width * 3
        row = self.rgb[base:base + self.width * 3]
        if step == 1:
            return bytes((row[i] * 77 + row[i + 1] * 150 + row[i + 2] * 29) >> 8
                         for i in range(0, len(row), 3))
        return bytes((row[i] * 77 + row[i + 1] * 150 + row[i + 2] * 29) >> 8
                     for i in range(0, len(row), 3 * step))


def parse_bmp(data: bytes) -> Frame:
    """Parse a 24/32-bit uncompressed BMP into a Frame (stdlib only)."""
    if data[:2] != b"BM":
        raise ValueError("not a BMP")
    pixel_offset = struct.unpack("<I", data[10:14])[0]
    width = struct.unpack("<i", data[18:22])[0]
    raw_height = struct.unpack("<i", data[22:26])[0]
    bpp = struct.unpack("<H", data[28:30])[0]
    if bpp not in (24, 32):
        raise ValueError(f"unsupported bpp {bpp}")
    height = abs(raw_height)
    bottom_up = raw_height > 0
    stride = ((width * bpp // 8) + 3) & ~3
    px = bpp // 8
    out = bytearray(width * height * 3)
    for row in range(height):
        src_row = (height - 1 - row) if bottom_up else row
        start = pixel_offset + src_row * stride
        line = data[start:start + width * px]
        dst = row * width * 3
        if px == 3:
            for x in range(width):
                s = x * 3
                out[dst + x * 3 + 0] = line[s + 2]
                out[dst + x * 3 + 1] = line[s + 1]
                out[dst + x * 3 + 2] = line[s + 0]
        else:
            for x in range(width):
                s = x * 4
                out[dst + x * 3 + 0] = line[s + 2]
                out[dst + x * 3 + 1] = line[s + 1]
                out[dst + x * 3 + 2] = line[s + 0]
    return Frame(width, height, bytes(out), time.time_ns())


class SyntheticScene:
    """A cheap stand-in for a desktop: static chrome, one moving sprite.

    Lets the sampler be tested and benchmarked without Screen Recording
    permission, and gives a repeatable change pattern (cursor drift plus
    periodic menu pop) so the change detector is exercised both ways.
    """

    def __init__(self, width: int = 2560, height: int = 1440, seed: int = 7):
        self.width = width
        self.height = height
        self.rng = random.Random(seed)
        self._background = self._make_background()
        self.tick = 0

    def _make_background(self) -> bytearray:
        buf = bytearray(self.width * self.height * 3)
        for y in range(self.height):
            band = 236 if y < self.height // 12 else 248
            base = y * self.width * 3
            buf[base:base + self.width * 3] = bytes([band, band - 2, band - 4]) * self.width
        for ry in range(200, 1100, 44):
            base = ry * self.width * 3
            buf[base:base + 800 * 3] = bytes([90, 96, 104]) * 800
        return buf

    def capture(self) -> Frame:
        buf = bytearray(self._background)
        self.tick += 1
        cx = 300 + (self.tick * 37) % (self.width - 600)
        cy = 300 + (self.tick * 17) % (self.height - 600)
        for dy in range(24):
            base = ((cy + dy) * self.width + cx) * 3
            buf[base:base + 24 * 3] = bytes([18, 18, 20]) * 24
        if self.tick % 5 == 0:
            base = (160 * self.width + 1400) * 3
            buf[base:base + 520 * 3] = bytes([60, 120, 220]) * 520
        return Frame(self.width, self.height, bytes(buf), time.time_ns())


class ScreenCaptureCLI:
    """macOS ScreenCaptureKit via the `screencapture` CLI (BMP, no deps).

    Requires Screen Recording permission for the host process. Warm up once
    before the first frame: the first invocation pays a 150-300 ms cold start.
    """

    def __init__(self, display: int = 1):
        self.display = display
        self._tmp = tempfile.NamedTemporaryFile(suffix=".bmp", delete=False).name

    def capture(self) -> Frame:
        subprocess.run(
            ["screencapture", "-x", "-t", "bmp", f"-D{self.display}", self._tmp],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        with open(self._tmp, "rb") as fh:
            return parse_bmp(fh.read())

    def warmup(self) -> None:
        try:
            self.capture()
        except Exception:
            pass
