"""Which half decides where a step lands.

Two backends already answer "which element" and neither is good at what the
other is good at:

    harness/prune.py     geometry, arithmetic over the boxes the tree reports.
                         Exact, ~0 ms, no model -- and only as good as its
                         vocabulary: an instruction that names something it
                         cannot parse ("the button that shows the files as
                         icons") is unresolved, never guessed.
    harness/skyfall.py   semantics, the on-device Gemma policy. 84-207 ms, and
                         structurally blind to geometry: its prompt carries
                         `id role "label"` and no coordinates, so every
                         relational case answers `none`.

This module composes them behind one contract -- `choose(query, elements)` ->
`Choice` -- so a caller (the loop, an experiment, the live check) can be run
three ways over the same tree and the same instruction:

    pruner   geometry only
    model    the on-device decision only
    hybrid   geometry first, the model only where the pruner declines

The order is not a matter of taste. The pruner either proves an answer from the
tree or says it cannot; the model always produces a probability, so asking it
first would spend 100 ms to overrule something that was already exact.
`min_confidence` keeps the distinction exact: "assumed" means one clause of the
instruction (usually a colour) could not be checked against the tree, so a
hybrid at `certain` hands that case to the model rather than assuming.

A policy proposes; it never acts, and it never invents a point. It returns one
of the elements it was given, or nothing.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from .elements import Element
from .prune import explain as explain_prune
from .prune import rank as rank_prune

MODES = ("pruner", "model", "hybrid")


@dataclass
class Choice:
    element: Element | None
    by: str                     # "pruner" | "model" | "none"
    ms: float
    calls: int = 0              # model calls spent on this step
    p: float | None = None      # the model's probability, when it was asked
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.element is not None

    def as_dict(self) -> dict:
        el = self.element
        return {"by": self.by, "ms": round(self.ms, 1), "calls": self.calls,
                "p": None if self.p is None else round(self.p, 4),
                "detail": self.detail,
                "target": None if el is None else {
                    "label": el.label, "role": el.role,
                    "x": el.x, "y": el.y, "w": el.w, "h": el.h}}


def pruner_choice(query: str, elements: list[Element], *,
                  min_confidence: str = "certain",
                  pointer: tuple[int, int] | None = None) -> Choice:
    started = time.perf_counter()
    pruned = rank_prune(query, elements, pointer=pointer)
    ms = (time.perf_counter() - started) * 1000
    if pruned.resolved and (min_confidence == "assumed" or pruned.confidence == "certain"):
        return Choice(pruned.target, "pruner", ms, detail=explain_prune(pruned))
    return Choice(None, "none", ms, detail=f"pruner declined: {explain_prune(pruned)}")


def model_choice(model, query: str, elements: list[Element], *,
                 min_p: float = 0.0) -> Choice:
    """One scoring pass over the candidate ids; `none` is a real answer."""
    if not elements:
        return Choice(None, "none", 0.0, detail="no candidates to choose from")
    started = time.perf_counter()
    decision = model.decide(query, elements)
    ms = (time.perf_counter() - started) * 1000
    if decision.index is None or decision.p < min_p:
        return Choice(None, "none", ms, calls=1, p=decision.p,
                      detail=(f"model answered none (p={decision.p:.3f})"
                              if decision.index is None else
                              f"model p={decision.p:.3f} below min_p={min_p}"))
    return Choice(elements[decision.index], "model", ms, calls=1, p=decision.p,
                  detail=f"model picked id {decision.index} at p={decision.p:.3f}")


def hybrid_choice(model, query: str, elements: list[Element], *,
                  min_confidence: str = "certain",
                  pointer: tuple[int, int] | None = None,
                  min_p: float = 0.0) -> Choice:
    """Geometry decides when it can; the model decides among what is left."""
    started = time.perf_counter()
    pruned = rank_prune(query, elements, pointer=pointer)
    if pruned.resolved and (min_confidence == "assumed" or pruned.confidence == "certain"):
        ms = (time.perf_counter() - started) * 1000
        return Choice(pruned.target, "pruner", ms, detail=explain_prune(pruned))
    # The pruner still narrows even when it will not commit: the candidates it
    # scored above zero are the pool the model gets, so the model is never asked
    # to pick between two things the instruction already ruled out.
    shortlist = ([c.element for c in pruned.candidates if c.score > 0]
                 or [c.element for c in pruned.candidates] or list(elements))
    narrowed = model_choice(model, query, shortlist[:51], min_p=min_p)
    ms = (time.perf_counter() - started) * 1000
    narrowed.ms = ms
    narrowed.detail = (f"pruner declined ({pruned.reason}); "
                       f"model over {len(shortlist[:51])} candidates: {narrowed.detail}")
    return narrowed


class Policy:
    """One object the loop can hold, whatever the mode."""

    def __init__(self, mode: str = "hybrid", model=None, *,
                 min_confidence: str = "certain",
                 pointer: tuple[int, int] | None = None, min_p: float = 0.0):
        if mode not in MODES:
            raise ValueError(f"unknown policy {mode!r}; expected one of {MODES}")
        if mode in ("model", "hybrid") and model is None:
            raise ValueError(f"policy {mode!r} needs an on-device model")
        self.mode = mode
        self.model = model
        self.min_confidence = min_confidence
        self.pointer = pointer
        self.min_p = min_p
        self.choices: list[Choice] = []

    def choose(self, query: str, elements: list[Element]) -> Choice:
        if self.mode == "pruner":
            choice = pruner_choice(query, elements, min_confidence=self.min_confidence,
                                   pointer=self.pointer)
        elif self.mode == "model":
            choice = model_choice(self.model, query, elements, min_p=self.min_p)
        else:
            choice = hybrid_choice(self.model, query, elements,
                                   min_confidence=self.min_confidence,
                                   pointer=self.pointer, min_p=self.min_p)
        self.choices.append(choice)
        return choice

    @property
    def model_calls(self) -> int:
        return sum(c.calls for c in self.choices)

    def summary(self) -> dict:
        total = len(self.choices)
        return {"mode": self.mode, "steps": total,
                "resolved": sum(1 for c in self.choices if c.ok),
                "by_pruner": sum(1 for c in self.choices if c.by == "pruner"),
                "by_model": sum(1 for c in self.choices if c.by == "model"),
                "model_calls": self.model_calls}


def evaluate(policy: Policy, query: str, elements: list[Element],
             truth: Element | None) -> dict:
    """One proposal measured against the element the instruction actually names.

    Grounding error is the distance between the centre of what the policy chose
    and the centre of the truth box: 0 px when it chose the element itself,
    and the distance between two boxes when it chose the wrong one.
    """
    choice = policy.choose(query, elements)
    payload = choice.as_dict()
    payload["query"] = query
    payload["truth"] = None if truth is None else {
        "label": truth.label, "role": truth.role,
        "x": truth.x, "y": truth.y, "w": truth.w, "h": truth.h}
    if choice.element is None:
        payload["err_px"] = None
        payload["correct"] = False
    else:
        got = choice.element
        payload["correct"] = (got is truth or
                              (got.role == truth.role and got.label == truth.label
                               and (got.x, got.y) == (truth.x, truth.y)))
        payload["err_px"] = round(((got.cx - truth.cx) ** 2 +
                                   (got.cy - truth.cy) ** 2) ** 0.5, 1)
    return payload
