"""Visual budget: pixels <-> tokens, cruise vs inspect, region crops.

The model side never sees a full Retina screen. At patch 16 x merge 2 one
visual token is 32 x 32 px, so a 2560 x 1440 desktop is 80 x 45 = 3,600
tokens at native size, 1,152 at half scale and 288 at quarter scale.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

PIXELS_PER_TOKEN = 32


def tokens_for(width: int, height: int) -> int:
    return math.ceil(width / PIXELS_PER_TOKEN) * math.ceil(height / PIXELS_PER_TOKEN)


def pixels_for_tokens(tokens: int, aspect: float) -> tuple[int, int]:
    """Largest 32-aligned box with this aspect ratio inside a token budget."""
    w_tok = math.sqrt(tokens * aspect)
    h_tok = tokens / w_tok
    return (max(int(w_tok), 1) * PIXELS_PER_TOKEN,
            max(int(h_tok), 1) * PIXELS_PER_TOKEN)


@dataclass(frozen=True)
class FramePlan:
    width: int
    height: int
    tokens: int
    scale: float
    tier: str


class TileBudgetScaler:
    """Two-tier budget: cheap cruise frames, on-demand high-res inspect."""

    def __init__(self, source_width: int, source_height: int,
                 cruise_tokens: int = 768, inspect_tokens: int = 2048,
                 hard_cap: int = 4096):
        self.source_width = source_width
        self.source_height = source_height
        self.cruise_tokens = cruise_tokens
        self.inspect_tokens = inspect_tokens
        self.hard_cap = hard_cap
        self.aspect = source_width / source_height

    def cruise(self, region: tuple[int, int, int, int] | None = None) -> FramePlan:
        """A cruise frame: whole screen, or just the changed region."""
        if region is not None:
            x0, y0, x1, y1 = region
            w, h = max(x1 - x0, PIXELS_PER_TOKEN), max(y1 - y0, PIXELS_PER_TOKEN)
            scale = min(1.0, math.sqrt(self.cruise_tokens / tokens_for(w, h)))
            return FramePlan(_align(w * scale), _align(h * scale),
                             tokens_for(_align(w * scale), _align(h * scale)),
                             scale, "region")
        scale = min(1.0, math.sqrt(self.cruise_tokens / tokens_for(self.source_width,
                                                                  self.source_height)))
        w, h = _align(self.source_width * scale), _align(self.source_height * scale)
        return FramePlan(w, h, tokens_for(w, h), scale, "cruise")

    def inspect(self, region: tuple[int, int, int, int]) -> FramePlan:
        x0, y0, x1, y1 = region
        w, h = max(x1 - x0, PIXELS_PER_TOKEN), max(y1 - y0, PIXELS_PER_TOKEN)
        scale = min(1.0, math.sqrt(self.inspect_tokens / tokens_for(w, h)))
        w, h = _align(w * scale), _align(h * scale)
        tokens = min(tokens_for(w, h), self.hard_cap)
        return FramePlan(w, h, tokens, scale, "inspect")


def _align(v: float) -> int:
    return max(int(round(v / PIXELS_PER_TOKEN)) * PIXELS_PER_TOKEN, PIXELS_PER_TOKEN)
