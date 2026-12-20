"""Run the pre-registered task set on the box: our loop vs the box's own plan tier.

Both strategies get the same hands (box accessibility tree + computer_act by
element index) and the same judge, which reads the resulting observation rather
than trusting either side's own "ok". What differs is who decides and how often
the screen is read: our loop resolves one label per step and re-reads to verify,
the plan tier is handed a whole plan and verifies inside the call.

    python3 -m harness.box_baseline --runs 3
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .box import BoxHands
from .elements import Element
from .loop import AgentLoop
from .planners import ScriptedPlanner, Step
from .simular import SimularClient, get_token
from .target import resolve

TASKS = [
    {"id": "b1-open-menu", "task": "Open the Document menu in Mousepad",
     "success": "an item labelled 'Word Wrap' is visible",
     "ours": [Step("Document", "click", expect="Word Wrap")],
     "box": [{"menu": "Document"}]},
    {"id": "b2-save-as", "task": "Open File > Save As... in Mousepad",
     "success": "a Cancel button is visible",
     "ours": [Step("File", "click", expect="Save As..."), Step("Save As...", "click")],
     "box": [{"menu": "File > Save As..."}]},
    {"id": "b3-open-cancel", "task": "Open File > Save As... and cancel it",
     "success": "no Cancel button and no window titled Save remain",
     "ours": [Step("File", "click"), Step("Save As...", "click"), Step("Cancel", "click")],
     "box": [{"menu": "File > Save As..."}, {"click": "Cancel"}]},
]


@dataclass
class Row:
    task: str
    strategy: str
    ok: bool
    frames: int
    frame_tokens: int
    acts: int
    wall_ms: int
    server_ms: int = 0
    notes: list[str] = field(default_factory=list)


def labelled(elements: list[Element], label: str) -> bool:
    return any(e.label == label for e in elements)


def judge(task_id: str, elements: list[Element], windows: list[dict]) -> bool:
    dialogs = [w for w in windows if "save" in w["title"].lower()]
    if task_id == "b1-open-menu":
        return labelled(elements, "Word Wrap")
    if task_id == "b2-save-as":
        return labelled(elements, "Cancel")
    if task_id == "b3-open-cancel":
        return not labelled(elements, "Cancel") and not dialogs
    raise KeyError(task_id)


def reset(hands: BoxHands) -> None:
    """Close whatever the last task left open, outside the measured window."""
    for _ in range(3):
        hands.act("key", key="escape")
    hands.reset()


def run_ours(hands: BoxHands, task: dict) -> tuple[bool, dict, list[str]]:
    loop = AgentLoop(hands.observe, ScriptedPlanner(task["ours"]), dry_run=False,
                     max_steps=len(task["ours"]) + 1,
                     act=lambda kind, element, text: hands.act(kind, element, text))
    t0 = time.perf_counter()
    result = loop.run(task["task"])
    wall = int((time.perf_counter() - t0) * 1000)
    elements, _ = hands.observe()
    ok = judge(task["id"], elements, hands.windows())
    return ok, {"wall_ms": wall}, result.log


def run_box(hands: BoxHands, task: dict) -> tuple[bool, dict, list[str]]:
    t0 = time.perf_counter()
    plan = hands.client.call("gui_plan", steps=task["box"])
    wall = int((time.perf_counter() - t0) * 1000)
    elements, _ = hands.observe()
    ok = judge(task["id"], elements, hands.windows())
    return ok, {"wall_ms": wall, "server_ms": int(plan.get("ms") or 0)}, [
        f"box plan ok={plan.get('ok')} done={plan.get('done')}",
        (plan.get("escalate") or {}).get("reason", "")][:2]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--out", default="results/box-compare.jsonl")
    ap.add_argument("--tasks", default="", help="comma separated task ids")
    args = ap.parse_args(argv)

    client = SimularClient(token=get_token())
    client.initialize()
    hands = BoxHands(client)
    client.call("box_ensure", wait=True)

    wanted = [t for t in TASKS if not args.tasks or t["id"] in args.tasks.split(",")]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    rows: list[Row] = []
    for run in range(args.runs):
        for task in wanted:
            for strategy, fn in (("ours", run_ours), ("box-plan", run_box)):
                hands.act("launch_app", app="mousepad")
                reset(hands)
                ok, extra, notes = fn(hands, task)
                cost = hands.cost()
                row = Row(task["id"], strategy, ok, cost["frames"], cost["frame_tokens"],
                          cost["acts"], extra["wall_ms"], extra.get("server_ms", 0), notes)
                rows.append(row)
                print(f"run{run + 1} {row.task:<14}{row.strategy:<9}ok={ok!s:<5}"
                      f"frames={row.frames} acts={row.acts} "
                      f"wall={row.wall_ms}ms srv={row.server_ms}ms")
    with out.open("a") as fh:
        for row in rows:
            fh.write(json.dumps(asdict(row), ensure_ascii=False) + "\n")

    for strategy in ("ours", "box-plan"):
        mine = [r for r in rows if r.strategy == strategy]
        wins = sum(1 for r in mine if r.ok)
        print(f"\n{strategy}: {wins}/{len(mine)} reached the end state · "
              f"median {sorted(r.wall_ms for r in mine)[len(mine) // 2]} ms · "
              f"frames {sum(r.frames for r in mine)} · "
              f"frame tokens {sum(r.frame_tokens for r in mine)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
