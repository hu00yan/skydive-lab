"""The public decision contract: deterministic first, optional model fallback.

Given an instruction string and a tree of `TreeNode`s, `choose` returns one
`Decision`: either `status == "chosen"` (with node id, rect, role, label and a
reason) or `status == "refused"` (with the reason the tree did not decide).
Nothing here acts, and nothing invents a point: a choice is always a node from
the tree it was given.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence

from ._pruner import Pruned, TreeNode, explain as _explain_pruned, rank
from .adapters import adapt as adapt_tree
from .nodes import Tree

MODEL_CANDIDATE_LIMIT = 51
MODES = ("deterministic", "hybrid")


@dataclass
class ModelChoice:
    """What a fallback hook returns: the node it picked (or None to decline)."""

    node_id: str | None = None
    p: float | None = None
    reason: str = ""


@dataclass
class Decision:
    """One answer: a chosen node, or a refusal that says why."""

    status: str                       # "chosen" | "refused"
    reason: str
    node_id: str | None = None
    role: str | None = None
    label: str | None = None
    rect: tuple[int, int, int, int] | None = None
    path: tuple[int, ...] | None = None
    by: str = "none"                  # "deterministic" | "model" | "none"
    confidence: str = "none"          # "certain" | "assumed" | "none"
    ms: float = 0.0
    model_calls: int = 0
    p: float | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "chosen"

    @property
    def refused(self) -> bool:
        return self.status == "refused"

    def as_dict(self) -> dict:
        return {
            "status": self.status, "reason": self.reason,
            "node_id": self.node_id, "role": self.role, "label": self.label,
            "rect": list(self.rect) if self.rect else None,
            "path": list(self.path) if self.path is not None else None,
            "by": self.by, "confidence": self.confidence,
            "ms": round(self.ms, 2), "model_calls": self.model_calls,
            "p": None if self.p is None else round(self.p, 4),
            "notes": list(self.notes),
        }


def _chosen(node: TreeNode, *, by: str, confidence: str, reason: str,
            started: float, calls: int = 0, p: float | None = None,
            notes: Sequence[str] = ()) -> Decision:
    return Decision(
        status="chosen", reason=reason, node_id=node.id, role=node.role,
        label=node.label, rect=(node.x, node.y, node.w, node.h),
        path=tuple(node.path), by=by, confidence=confidence,
        ms=(time.perf_counter() - started) * 1000, model_calls=calls, p=p,
        notes=list(notes))


def _refused(reason: str, *, started: float, calls: int = 0,
             notes: Sequence[str] = (), confidence: str = "none") -> Decision:
    return Decision(
        status="refused", reason=reason, by="none", confidence=confidence,
        ms=(time.perf_counter() - started) * 1000, model_calls=calls,
        notes=list(notes))


def _as_nodes(tree: Any, adapter=None, platform: str | None = None,
              window=None, screen=(1440, 900), visible_only: bool = False) -> list[TreeNode]:
    if isinstance(tree, Tree):
        nodes = list(tree.nodes)
        if visible_only:
            from .nodes import visible_nodes
            nodes = visible_nodes(nodes, tree.window, tree.screen)
        return nodes
    if isinstance(tree, list) and all(isinstance(x, TreeNode) for x in tree):
        return list(tree)
    if adapter is not None:
        return adapter.adapt(tree, window=window, screen=screen, visible_only=visible_only)
    if platform is not None:
        return adapt_tree(tree, platform=platform, window=window, screen=screen,
                          visible_only=visible_only)
    raise TypeError("tree must be a list[TreeNode], a Tree, or raw data with an adapter")


def _invoke_fallback(model: Any, instruction: str,
                     candidates: list[TreeNode]) -> ModelChoice:
    """Accept a callable, or an object with `.decide` returning `.index`."""
    if hasattr(model, "decide") and callable(model.decide):
        result = model.decide(instruction, candidates)
        if result is None:
            return ModelChoice(None)
        if hasattr(result, "index"):
            if result.index is None:
                return ModelChoice(None, p=getattr(result, "p", None),
                                   reason="model answered none")
            if not (0 <= result.index < len(candidates)):
                return ModelChoice(None, p=getattr(result, "p", None),
                                   reason=f"model index {result.index} out of range")
            node = candidates[result.index]
            return ModelChoice(node.id, p=getattr(result, "p", None),
                               reason=f"model picked {node.role}:{node.label!r}")
        return _coerce_model_result(result, candidates)
    result = model(instruction, candidates)
    return _coerce_model_result(result, candidates)


def _coerce_model_result(result: Any, candidates: list[TreeNode]) -> ModelChoice:
    if result is None:
        return ModelChoice(None, reason="model declined")
    if isinstance(result, ModelChoice):
        return result
    if isinstance(result, str):
        return ModelChoice(result, reason=f"model picked {result}")
    if isinstance(result, int):
        if 0 <= result < len(candidates):
            node = candidates[result]
            return ModelChoice(node.id, reason=f"model picked {node.role}:{node.label!r}")
        return ModelChoice(None, reason=f"model index {result} out of range")
    if isinstance(result, (tuple, list)) and result:
        p = result[1] if len(result) > 1 else None
        return _coerce_model_result(result[0], candidates) if not isinstance(result[0], str) \
            else ModelChoice(str(result[0]), p=p, reason=f"model picked {result[0]}")
    if hasattr(result, "node_id"):
        return ModelChoice(getattr(result, "node_id"), p=getattr(result, "p", None),
                           reason=getattr(result, "reason", ""))
    return ModelChoice(None, reason=f"unreadable fallback result: {result!r}")


def _lookup(chosen: ModelChoice, candidates: list[TreeNode],
            nodes: list[TreeNode]) -> tuple[TreeNode | None, str]:
    if chosen.node_id is None:
        return None, chosen.reason or "fallback answered none"
    by_id = {n.id: n for n in nodes}
    node = by_id.get(chosen.node_id)
    if node is None:
        node = next((n for n in candidates if n.id == chosen.node_id), None)
    if node is None:
        return None, f"fallback chose {chosen.node_id!r}, which is not in the tree"
    return node, chosen.reason or f"fallback chose {node.id}"


def choose(instruction: str, tree: Any, *, adapter=None, platform: str | None = None,
           model: Any = None, min_confidence: str = "certain",
           pointer: tuple[int, int] | None = None, window=None,
           screen: tuple[int, int] = (1440, 900), visible_only: bool = False,
           model_candidate_limit: int = MODEL_CANDIDATE_LIMIT) -> Decision:
    """Decide which node `instruction` names.

    The deterministic pruner runs first. If it proves an answer (and the
    caller accepts its confidence: default `min_confidence="certain"` refuses
    an `assumed` answer), that is the decision and no model is called.
    Otherwise `model`, when supplied, chooses among a shortlist of candidates;
    what it returns is accepted only if that node is in the tree.
    """
    started = time.perf_counter()
    nodes = _as_nodes(tree, adapter=adapter, platform=platform, window=window,
                      screen=screen, visible_only=visible_only)
    if not nodes:
        return _refused("the tree is empty", started=started)

    pruned: Pruned = rank(instruction, nodes, pointer=pointer)
    if pruned.resolved and pruned.target is not None and (
            min_confidence == "assumed" or pruned.confidence == "certain"):
        return _chosen(
            pruned.target, by="deterministic", confidence=pruned.confidence,
            reason=pruned.reason, started=started, notes=pruned.query.notes)

    decline = (pruned.reason if not pruned.resolved
               else f"only an assumed answer ({pruned.reason})")
    if model is None:
        return _refused(f"deterministic declined: {decline}", started=started,
                        notes=pruned.query.notes)

    shortlist = ([c.element for c in pruned.candidates if c.score > 0]
                 or [c.element for c in pruned.candidates] or list(nodes))
    shortlist = shortlist[:model_candidate_limit]
    picked = _invoke_fallback(model, instruction, shortlist)
    node, why = _lookup(picked, shortlist, nodes)
    if node is None:
        return _refused(f"deterministic declined ({decline}); {why}",
                        started=started, calls=1, notes=pruned.query.notes)
    return _chosen(node, by="model", confidence="certain",
                   reason=f"deterministic declined ({decline}); {why}",
                   started=started, calls=1, p=picked.p, notes=pruned.query.notes)


class Policy:
    """One object a loop can hold: deterministic pruner + optional fallback."""

    def __init__(self, model: Any = None, *, adapter=None, platform: str | None = None,
                 min_confidence: str = "certain",
                 pointer: tuple[int, int] | None = None,
                 visible_only: bool = False,
                 model_candidate_limit: int = MODEL_CANDIDATE_LIMIT):
        self.model = model
        self.adapter = adapter
        self.platform = platform
        self.min_confidence = min_confidence
        self.pointer = pointer
        self.visible_only = visible_only
        self.model_candidate_limit = model_candidate_limit
        self.decisions: list[Decision] = []

    def choose(self, instruction: str, tree: Any, *, window=None,
               screen: tuple[int, int] = (1440, 900)) -> Decision:
        decision = choose(
            instruction, tree, adapter=self.adapter, platform=self.platform,
            model=self.model, min_confidence=self.min_confidence,
            pointer=self.pointer, window=window, screen=screen,
            visible_only=self.visible_only,
            model_candidate_limit=self.model_candidate_limit)
        self.decisions.append(decision)
        return decision

    @property
    def model_calls(self) -> int:
        return sum(d.model_calls for d in self.decisions)

    def summary(self) -> dict:
        total = len(self.decisions)
        return {"steps": total,
                "chosen": sum(1 for d in self.decisions if d.ok),
                "refused": sum(1 for d in self.decisions if d.refused),
                "by_deterministic": sum(1 for d in self.decisions if d.by == "deterministic"),
                "by_model": sum(1 for d in self.decisions if d.by == "model"),
                "model_calls": self.model_calls}


def explain(decision: Decision) -> str:
    """One line for a log: what was decided and on what grounds."""
    if decision.refused:
        return f"refused ({decision.reason})"
    return (f"{decision.by}/{decision.confidence} -> "
            f"{decision.role}:{decision.label!r} @{list(decision.rect or ())} "
            f"({decision.reason})")
