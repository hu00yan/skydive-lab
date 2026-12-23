"""The harness shell: observe -> resolve -> act -> verify -> escalate.

Deterministic layers do the work. The planner is consulted only for intent and,
when labels are ambiguous, for choosing among candidates that already exist.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .act import Action, perform
from .elements import Element
from .planners import History, Step
from .prune import explain as explain_prune
from .prune import rank as rank_prune
from .screen import observe as screen_observe
from .target import accept_model_point, resolve
from .verify import same_frame


FOCUS_ACTIONS = {"type", "key", "open", "scroll"}


@dataclass
class LoopResult:
    done: bool
    steps: int
    failures: int
    log: list[str] = field(default_factory=list)


class AgentLoop:
    def __init__(self, observe=None, planner=None, *, dry_run: bool = True,
                 max_steps: int = 6, max_failures: int = 2, min_score: float = 30.0,
                 act=None, driver=None, prune: bool = False,
                 prune_min_confidence: str = "assumed", pointer=None,
                 policy=None):
        self.driver = driver
        self.notes: list[str] = []
        if driver is not None:
            observe = observe or (lambda: screen_observe(driver=driver, notes=self.notes))
            act = act or (lambda kind, element, text: driver.act(kind, element, text))
        self.observe = observe          # () -> (elements, screenshot path)
        self.planner = planner
        self.act = act                  # (kind, element, text) -> dict; None = local mouse
        self.dry_run = dry_run
        self.max_steps = max_steps
        self.max_failures = max_failures
        self.min_score = min_score
        # Relational resolution ("the smaller of the two") happens between the
        # label match and the planner: the tree decides, and the model is asked
        # only when it cannot. Off by default so existing callers are unchanged.
        self.prune = prune
        self.prune_min_confidence = prune_min_confidence
        self.pointer = pointer
        # A policy backend (`harness.policy.Policy`) decides geometry and
        # semantics over the same tree; the planner is asked only when it
        # declines. Off by default so existing callers are unchanged.
        self.policy = policy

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
            if step.action in FOCUS_ACTIONS:
                element = None
                log.append(f"step {n}: {step.action} acts on focus, no target to resolve")
            else:
                hit = resolve(step.target, elements, min_score=self.min_score)
                if hit.ok:
                    element = hit.element
                    log.append(f"step {n}: resolved {hit.why} -> {element}")
                else:
                    element = self._prune(step.target, elements, log, n)
                if element is None:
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

            before = shot
            if self.dry_run:
                result = perform(Action(step.action, element, step.text, True))
            elif self.act is None:
                result = perform(Action(step.action, element, step.text, False), self.driver)
            else:
                result = self.act(step.action, element, step.text)
            where = (element.label or str(element)) if element is not None else "(focus)"
            log.append(f"step {n}: {result['did']} {step.action} on {where!r}")
            history.add(step, "dry-run" if self.dry_run else "ok")

            if step.expect and not self.dry_run:
                elements2, shot2 = self.observe()
                if resolve(step.expect, elements2).ok or not same_frame(before, shot2):
                    log.append(f"step {n}: verified {step.expect!r}")
                else:
                    log.append(f"step {n}: verification failed for {step.expect!r}")
                    history.add(step, "failed-verify")
            if history.failures >= self.max_failures:
                log.append("too many failures; stopping for a human")
                break
        return LoopResult(done=bool(history.steps), steps=len(history.steps),
                          failures=history.failures, log=log)

    def _prune(self, target: str, elements: list[Element], log: list[str],
               n: int) -> Element | None:
        """Ask the policy (or the bare pruner), before the planner."""
        if self.policy is not None:
            choice = self.policy.choose(target, elements)
            if choice.element is not None:
                log.append(f"step {n}: policy {self.policy.mode}/{choice.by} -> "
                           f"{choice.element} in {choice.ms:.0f} ms ({choice.detail})")
                return choice.element
            log.append(f"step {n}: policy {self.policy.mode} declined "
                       f"({choice.detail}); asking the planner")
            return None
        if not self.prune:
            return None
        pruned = rank_prune(target, elements, pointer=self.pointer)
        if pruned.resolved and (self.prune_min_confidence == "assumed"
                                or pruned.confidence == "certain"):
            log.append(f"step {n}: pruner {explain_prune(pruned)}")
            return pruned.target
        log.append(f"step {n}: pruner {explain_prune(pruned)}; asking the planner")
        return None


def guarded_click_from_model(px: int, py: int, candidates: list[Element]) -> Element | None:
    """Public entry point for 'the model said click here'. Returns None if invented."""
    return accept_model_point(px, py, candidates)
