"""Did the action actually change what we expected?

Deterministic check first: the same target query must now resolve to a
different element, or the expected text must appear. Only when both fail does
a caller need to escalate to a model.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from .elements import Element
from .target import resolve


@dataclass
class Verdict:
    changed: bool
    reason: str
    confidence: float


def digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def same_frame(before: Path | str, after: Path | str) -> bool:
    """Two frames are the same when they hash the same, not when the paths match.

    Each observation writes a new file, so comparing paths says "changed" every
    time; comparing bytes is what makes a verification step mean something.
    """
    if before == after:
        return True
    try:
        return digest(before) == digest(after)
    except OSError:
        return False


def verify(before: Path | str, after: Path | str, *,
           expect_text: str | None = None, elements: list[Element] | None = None) -> Verdict:
    if not same_frame(before, after):
        return Verdict(True, "screenshot changed", 0.8)
    if expect_text and elements is not None:
        hit = resolve(expect_text, elements)
        if hit.ok:
            return Verdict(True, f"expected text present: {hit.element.label!r}", 0.9)
        return Verdict(False, f"text {expect_text!r} not found", 0.7)
    return Verdict(False, "no observable change", 0.9)
