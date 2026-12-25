"""Named-reference resolution for "nearest to the Save button".

Exact label match beats prefix, prefix beats fuzzy. A reference that does not
score above 30 is not trusted; the caller treats the relation as unresolved.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass

from .nodes import TreeNode

EXACT_WEIGHT = 100.0
PREFIX_WEIGHT = 60.0


@dataclass
class Resolution:
    node: TreeNode | None
    score: float
    why: str

    @property
    def ok(self) -> bool:
        return self.node is not None


def _norm(s: str) -> str:
    return " ".join(s.lower().replace("&", "and").split())


def score_node(query: str, node: TreeNode) -> tuple[float, str]:
    q, label = _norm(query), _norm(node.label)
    if not label:
        return 0.0, "empty label"
    if q == label:
        return EXACT_WEIGHT, "exact"
    if label.startswith(q) or q.startswith(label):
        return PREFIX_WEIGHT + min(len(label), 40) / 100, "prefix"
    ratio = difflib.SequenceMatcher(None, q, label).ratio()
    if ratio >= 0.72:
        return ratio * PREFIX_WEIGHT, f"fuzzy {ratio:.2f}"
    if q in label:
        return ratio * 40, "substring"
    return 0.0, "no match"


def resolve(query: str, nodes: list[TreeNode], *, min_score: float = 30.0) -> Resolution:
    best, best_score, best_why = None, 0.0, "no candidates"
    for node in nodes:
        score, why = score_node(query, node)
        if score > best_score:
            best, best_score, best_why = node, score, why
    if best is None or best_score < min_score:
        return Resolution(None, best_score, best_why)
    return Resolution(best, best_score, best_why)
