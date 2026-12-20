"""Deterministic target resolution.

Order is deliberate and is the whole point of the harness: an exact code or
accessibility match always beats a fuzzy one, and a fuzzy one always beats a
model guess. A model coordinate is only accepted when it lands inside a
candidate box that deterministic code already found.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass

from .elements import Element

EXACT_WEIGHT = 100.0
PREFIX_WEIGHT = 60.0


@dataclass
class Resolution:
    element: Element | None
    score: float
    why: str

    @property
    def ok(self) -> bool:
        return self.element is not None


def _norm(s: str) -> str:
    return " ".join(s.lower().replace("&", "and").split())


def score_element(query: str, el: Element) -> tuple[float, str]:
    q, label = _norm(query), _norm(el.label)
    if not label:
        return 0.0, "empty label"
    base = {"code": 10.0, "ax": 6.0, "ocr": 2.0, "model": 0.0}.get(el.source, 0.0)
    if q == label:
        return EXACT_WEIGHT + base, "exact"
    if label.startswith(q) or q.startswith(label):
        return PREFIX_WEIGHT + base + min(len(label), 40) / 100, "prefix"
    ratio = difflib.SequenceMatcher(None, q, label).ratio()
    if ratio >= 0.72:
        return ratio * PREFIX_WEIGHT + base, f"fuzzy {ratio:.2f}"
    if q in label:
        return ratio * 40 + base, "substring"
    return 0.0, "no match"


def resolve(query: str, elements: list[Element], *, min_score: float = 30.0) -> Resolution:
    best, best_score, best_why = None, 0.0, "no candidates"
    for el in elements:
        s, why = score_element(query, el)
        if s > best_score:
            best, best_score, best_why = el, s, why
    if best is None or best_score < min_score:
        return Resolution(None, best_score, best_why)
    return Resolution(best, best_score, best_why)


def accept_model_point(px: int, py: int, candidates: list[Element]) -> Element | None:
    """A model may only pick among boxes we already found -- never invent one."""
    inside = [c for c in candidates if c.contains(px, py)]
    if not inside:
        return None
    return min(inside, key=lambda c: c.area)
