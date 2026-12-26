#!/usr/bin/env python3
"""Replay vs fresh on the same 3-step task, plus a two-process memory check.

Offline only (DemoDevice). Each observe call costs READ_COST_S so the latency
column shows the read saving mechanically; the read counts themselves do not
depend on that cost. Writes results/skyfall-memory/measure.json.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.skyfall_agent import (DemoDevice, Plan, PlanStep, ScriptPlanner,
                                   SkyfallAgent, SkyfallMemoryLibrary)
from harness.skyfall_memory import Memory

READ_COST_S = 0.15
TASK = "skylive memory-measure: finder column view then icon view"
PLAN = Plan([PlanStep("open", app="Finder"),
             PlanStep("click", target="下载"),
             PlanStep("click", target="文稿")], source="script")


class SlowCountingDevice(DemoDevice):
    def __init__(self, read_cost: float = READ_COST_S):
        super().__init__()
        self.read_cost = read_cost
        self.observed = 0

    def observe(self):
        self.observed += 1
        if self.read_cost:
            time.sleep(self.read_cost)
        return super().observe()


class CountingPlanner:
    def __init__(self, plan: Plan):
        self.inner = ScriptPlanner(plan)
        self.calls = 0

    def plan(self, instruction, prefix=""):
        self.calls += 1
        return self.inner.plan(instruction, prefix=prefix)

    def replan(self, instruction, plan, index, failure):
        return None


def arm(name: str, db: Path, memory: Memory) -> dict:
    device = SlowCountingDevice()
    planner = CountingPlanner(PLAN)
    library = SkyfallMemoryLibrary(memory)
    result = SkyfallAgent(device, planner=planner, library=library).run(TASK)
    return {
        "arm": name,
        "status": result.status,
        "plan_source": result.plan_source,
        "verified_steps": sum(1 for s in result.steps if s.get("verified")),
        "steps": len(result.steps),
        "planner_calls": planner.calls,
        "reads": result.reads,
        "device_observes": device.observed,
        "pins_reused": result.pins_reused,
        "pins_learned": result.pins_learned,
        "step_by": [s.get("by") for s in result.steps],
        "wall_ms": round(result.wall_ms, 1),
        "reused": result.reused,
        "recorded": result.recorded,
        "flow_id": result.flow_id,
    }


def cross_session() -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "memory.sqlite3"
        env = {**os.environ, "SKYDIVE_MEMORY_DB": str(db)}
        instr = "打开 Finder 的下载文件夹"
        outs = []
        for _ in range(2):
            proc = subprocess.run(
                [sys.executable, "-m", "harness.skyfall_agent", instr, "--json"],
                cwd=ROOT, capture_output=True, text=True, timeout=120, env=env)
            outs.append(json.loads(proc.stdout))
        mem = Memory(db)
        counts = mem.counts()
        summaries = mem.recall_summary(limit=5)
        mem.close()
        return {
            "process1": {"status": outs[0]["status"], "reused": outs[0]["reused"],
                         "recorded": outs[0]["recorded"], "reads": outs[0]["reads"],
                         "summary_id": outs[0]["summary_id"]},
            "process2": {"status": outs[1]["status"], "reused": outs[1]["reused"],
                         "plan_source": outs[1]["plan_source"],
                         "reads": outs[1]["reads"], "pins_reused": outs[1]["pins_reused"],
                         "summary_id": outs[1]["summary_id"],
                         "prefix_lines": outs[1]["memory_prefix"].splitlines(),
                         "prefix_has_recent_sessions":
                             "## Recent sessions" in outs[1]["memory_prefix"],
                         "prefix_has_task": instr in outs[1]["memory_prefix"]},
            "store": {"counts": counts,
                      "summary_line_counts": [len(s.lines) for s in summaries]},
        }


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "memory.sqlite3"
        memory = Memory(db)
        fresh = arm("fresh", db, memory)
        replay = arm("replay", db, memory)
        memory.close()
        memory = Memory(db)
        counts = memory.counts()
        memory.close()
    out = {"read_cost_s": READ_COST_S, "fresh": fresh, "replay": replay,
           "store_after": counts, "cross_session": cross_session()}
    (Path(__file__).parent / "measure.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
