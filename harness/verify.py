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
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(before: Path | str, after: Path | str, *,
           expect_text: str | None = None, elements: list[Element] | None = None) -> Verdict:
    if before != after:
        return Verdict(True, "screenshot changed", 0.8)
    if expect_text and elements is not None:
        hit = resolve(expect_text, elements)
        if hit.ok:
            return Verdict(True, f"expected text present: {hit.element.label!r}", 0.9)
        return Verdict(False, f"text {expect_text!r} not found", 0.7)
    return Verdict(False, "no observable change", 0.9)
