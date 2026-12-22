"""Run the same task set through either our shell or an external CUA.

The point is a pre-registered comparison: same tasks, same success rule, same
metric, recorded before either side runs. Results append to results/baseline.jsonl.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .loop import AgentLoop
from .planners import History, Step
from .target import EXACT_WEIGHT, resolve
from .verify import same_frame

# Success is defined by an observable end state, not by "the agent said ok".
TASKS = [
    {"id": "t-click-button", "task": "Click the Save button on the frontmost window",
     "success": "Save button is no longer the frontmost focused control",
     "steps": 1},
    {"id": "t-type-field", "task": "Type 'skydive' into the focused text field",
     "success": "field contains 'skydive'", "steps": 1},
    {"id": "t-two-step", "task": "Open the File menu, then click Save As",
     "success": "a save dialog is frontmost", "steps": 2},
]


@dataclass
class TaskResult:
    task_id: str
    backend: str
    ok: bool
    steps: int
    failures: int
    wall_ms: float
    usd: float = 0.0
    notes: list[str] = field(default_factory=list)


def judge(task: dict, elements, screenshot_before, screenshot_after) -> bool:
    """Deterministic success check. No model in the loop.

    Success specs must match an element label exactly: a fuzzy match on a long
    sentence would let "Save button is no longer focused" pass against a button
    that is still there.
    """
    if not same_frame(screenshot_before, screenshot_after):
        return True
    return resolve(task["success"], elements, min_score=EXACT_WEIGHT).ok


def run_backend(name: str, planner_factory: Callable[[], object], *,
                observe: Callable, tasks: list[dict] | None = None,
                live: bool = False, out: Path = Path("results/baseline.jsonl")) -> list[TaskResult]:
    out.parent.mkdir(parents=True, exist_ok=True)
    results: list[TaskResult] = []
    for task in tasks or TASKS:
        loop = AgentLoop(observe, planner_factory(), dry_run=not live, max_steps=task["steps"] + 2)
        before = observe()[1]
        t0 = time.perf_counter()
        result = loop.run(task["task"])
        wall = (time.perf_counter() - t0) * 1000
        after_elements, after = observe()
        ok = judge(task, after_elements, before, after)
        rec = TaskResult(task["id"], name, ok, result.steps, result.failures, wall,
                         notes=result.log[:6])
        results.append(rec)
        with out.open("a") as fh:
            fh.write(json.dumps(rec.__dict__, ensure_ascii=False) + "\n")
    return results


def summarise(results: list[TaskResult]) -> str:
    ok = sum(1 for r in results if r.ok)
    wall = sorted(r.wall_ms for r in results)
    med = wall[len(wall) // 2] if wall else 0
    return (f"{ok}/{len(results)} tasks reached their end state · "
            f"median {med:.0f} ms · failures {sum(r.failures for r in results)}")
