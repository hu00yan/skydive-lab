"""The harness shell: observe -> resolve -> act -> verify -> escalate.

Deterministic layers do the work. The planner is consulted only for intent and,
when labels are ambiguous, for choosing among candidates that already exist.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .act import Action, perform
from .elements import Element
from .planners import History, Step
from .target import accept_model_point, resolve


@dataclass
class LoopResult:
    done: bool
    steps: int
    failures: int
    log: list[str] = field(default_factory=list)


class AgentLoop:
    def __init__(self, observe, planner, *, dry_run: bool = True,
                 max_steps: int = 6, max_failures: int = 2, min_score: float = 30.0,
                 act=None):
        self.observe = observe          # () -> (elements, screenshot path)
        self.planner = planner
        self.act = act                  # (kind, element, text) -> dict; None = local mouse
        self.dry_run = dry_run
        self.max_steps = max_steps
        self.max_failures = max_failures
        self.min_score = min_score

    def run(self, task: str) -> LoopResult:
        history = History()
        log: list[str] = []
        for n in range(1, self.max_steps + 1):
            step: Step | None = self.planner.next_step(task, history)
            if step is None:
                if history.steps:
                    log.append(f"step {n}: planner has nothing further; stopping")
                break
            elements, shot = self.observe()
            hit = resolve(step.target, elements, min_score=self.min_score)
            if not hit.ok:
                picked = self.planner.choose(step.target, elements)
                if picked is None:
                    history.add(step, "unresolved")
                    log.append(f"step {n}: no deterministic match for {step.target!r} "
                               f"({hit.why}); planner declined")
                    if history.failures >= self.max_failures:
                        log.append("escalation budget exhausted; stopping")
                        break
                    continue
                log.append(f"step {n}: resolved by planner choice -> {picked}")
                element = picked
            else:
                element = hit.element
                log.append(f"step {n}: resolved {hit.why} -> {element}")

            before = shot
            if self.act is None:
                result = perform(Action(step.action, element, step.text, self.dry_run))
            else:
                result = self.act(step.action, element, step.text)
            log.append(f"step {n}: {result['did']} {step.action} on {element.label!r}")
            history.add(step, "dry-run" if self.dry_run else "ok")

            if step.expect and not self.dry_run:
                elements2, shot2 = self.observe()
                if resolve(step.expect, elements2).ok or shot2 != before:
                    log.append(f"step {n}: verified {step.expect!r}")
                else:
                    log.append(f"step {n}: verification failed for {step.expect!r}")
                    history.add(step, "failed-verify")
            if history.failures >= self.max_failures:
                log.append("too many failures; stopping for a human")
                break
        return LoopResult(done=bool(history.steps), steps=len(history.steps),
                          failures=history.failures, log=log)


def guarded_click_from_model(px: int, py: int, candidates: list[Element]) -> Element | None:
    """Public entry point for 'the model said click here'. Returns None if invented."""
    return accept_model_point(px, py, candidates)
