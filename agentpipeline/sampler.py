"""Change detection: decide *when* a new frame is worth sending upstream.

This is the single cheapest latency/cost win over "stream everything": a
static desktop costs zero tokens, and a scrolling list costs one frame.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from .frames import Frame

TILE = 32  # pixels per visual token at patch 16 x spatial_merge 2


@dataclass
class ChangeReport:
    changed_tiles: int
    total_tiles: int
    ratio: float
    bbox: tuple[int, int, int, int] | None
    keyframe: bool
    reason: str
    diff_ms: float

    @property
    def should_send(self) -> bool:
        return self.keyframe or self.changed_tiles > 0


@dataclass
class TileDiffSampler:
    """Per-tile luma diff with idle debounce and forced keyframes.

    Three independent triggers, matching the reference design:
      * pixel diff above `threshold` on a `TILE` grid (screen actually moved)
      * an action receipt (the model did something, verify it landed)
      * a heartbeat keyframe every `heartbeat_ms` while the user is talking
    """

    width: int
    height: int
    threshold: int = 12
    min_ratio: float = 0.02
    heartbeat_ms: int = 4000
    sample_stride: int = 4
    _prev: list[int] | None = None
    _last_sent_ns: int = field(default=0)

    def __post_init__(self) -> None:
        self.cols = (self.width + TILE - 1) // TILE
        self.rows = (self.height + TILE - 1) // TILE
        self._grid = self._tile_means

    def _tile_means(self, frame: Frame) -> list[int]:
        """Mean luma per tile from a sparse sample grid.

        Production does this on the GPU as part of the downscale; the point
        of the sparse pattern is that tile granularity buys 32x fewer samples
        than pixels at identical accuracy for "did this region change".
        """
        rgb = frame.rgb
        w, h = frame.width, frame.height
        step = max(TILE // self.sample_stride, 1)
        xs_by_tile = [[x for x in range(tx * TILE, min((tx + 1) * TILE, w), step)]
                      for tx in range(self.cols)]
        means: list[int] = []
        for ty in range(self.rows):
            y0 = ty * TILE
            rows = [y for y in (y0, y0 + TILE // 2, y0 + TILE - 1) if y < h]
            totals = [0] * self.cols
            counts = [0] * self.cols
            for y in rows:
                base = y * w * 3
                for tx, xs in enumerate(xs_by_tile):
                    total = 0
                    for x in xs:
                        i = base + x * 3
                        total += (rgb[i] * 77 + rgb[i + 1] * 150 + rgb[i + 2] * 29) >> 8
                    totals[tx] += total
                    counts[tx] += len(xs)
            means.extend((totals[i] // counts[i]) if counts[i] else 0
                         for i in range(self.cols))
        return means

    def observe(self, frame: Frame, *, action_receipt: bool = False,
                user_speaking: bool = False) -> ChangeReport:
        t0 = time.perf_counter()
        grid = self._tile_means(frame)
        prev, self._prev = self._prev, grid
        now_ns = time.time_ns()

        if prev is None:
            report = ChangeReport(0, len(grid), 1.0,
                                  (0, 0, self.width, self.height), True,
                                  "first frame", 0.0)
        else:
            changed = [i for i, (a, b) in enumerate(zip(prev, grid))
                       if abs(a - b) >= self.threshold]
            ratio = len(changed) / len(grid)
            bbox = self._bbox(changed) if changed else None
            idle_ms = (now_ns - self._last_sent_ns) / 1e6
            if action_receipt:
                keyframe, reason = True, "action receipt"
            elif user_speaking and idle_ms >= self.heartbeat_ms:
                keyframe, reason = True, "speech heartbeat"
            elif ratio >= self.min_ratio:
                keyframe, reason = False, f"tiles {len(changed)}"
            else:
                keyframe, reason = False, "idle"
                changed, bbox = [], None
            report = ChangeReport(len(changed), len(grid), ratio, bbox,
                                  keyframe, reason, 0.0)

        if report.should_send:
            self._last_sent_ns = now_ns
        report.diff_ms = (time.perf_counter() - t0) * 1000
        return report

    def _bbox(self, changed: list[int]) -> tuple[int, int, int, int]:
        xs = [i % self.cols for i in changed]
        ys = [i // self.cols for i in changed]
        return (min(xs) * TILE, min(ys) * TILE,
                (max(xs) + 1) * TILE, (max(ys) + 1) * TILE)
