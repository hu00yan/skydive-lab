#!/usr/bin/env python3
"""Read the three result files and write results/policy-frontier.md.

The frontier is a Pareto set over (steps landed, cost), where cost is reported
twice on purpose: the interactive cost a person feels (observation + decision +
check) and the metered cost an operator pays (model calls, tokens, dollars).
A cell that is worse on both axes is *dominated* and says so.

    python3 experiments/policy_report.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

MATRIX = ROOT / "results/policy-matrix.json"
LIVE = ROOT / "results/policy-live.json"
NOTIFY = ROOT / "results/notify-vs-poll.json"
OUT = ROOT / "results/policy-frontier.md"

SHAPE_LABEL = {"reactive": "reactive", "plan-once": "plan-once",
               "plan-once-replan": "plan-once + replan"}


def load(path: Path) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


def matrix_rows(matrix: dict) -> list[dict]:
    rows = []
    for cell_id, cell in matrix.get("cells", {}).items():
        if cell.get("basis") == "infeasible":
            rows.append({"cell": cell_id, "landed": None, "n": None, "ms_p50": None,
                         "calls": None, "task_ms": None, "note": cell.get("why", ""),
                         "perception": cell["perception"], "scope": cell["scope"],
                         "split": cell["split"], "model": cell["model"],
                         "tokens": None})
            continue
        rows.append({"cell": cell_id, "landed": cell["landed"], "n": cell["n"],
                     "ms_p50": cell["ms_p50"], "calls": cell["calls_per_step"],
                     "task_ms": cell["task"]["reactive"]["task_ms"],
                     "perception": cell["perception"], "scope": cell["scope"],
                     "split": cell["split"], "model": cell["model"],
                     "tokens": cell.get("tokens_in", 0) + cell.get("tokens_out", 0),
                     "err_px": cell.get("err_px_max")})
    return rows


def dominated(rows: list[dict]) -> dict[str, str]:
    """A cell is dominated when another lands at least as many steps cheaper.

    Cost is the interactive one (task_ms), because that is the axis a person
    feels; calls and tokens are reported alongside but do not dominate, since
    a cheaper model is not a reason to accept a worse step.
    """
    real = [r for r in rows if r["landed"] is not None]
    out = {}
    for row in real:
        for other in real:
            if other is row:
                continue
            if (other["landed"] >= row["landed"] and other["task_ms"] <= row["task_ms"]
                    and (other["landed"] > row["landed"]
                         or other["task_ms"] < row["task_ms"])):
                out[row["cell"]] = other["cell"]
                break
    return out


def live_rows(live: dict) -> list[dict]:
    rows = []
    for arm_id, arm in live.get("arms", {}).items():
        summary = arm.get("summary", {})
        rows.append({"arm": arm_id, "shape": arm.get("shape"),
                     "n": summary.get("n"), "landed": summary.get("landed"),
                     "excluded": summary.get("excluded"),
                     "p50": summary.get("decision_ms_p50"),
                     "p95": summary.get("decision_ms_p95"),
                     "observe_ms": summary.get("observe_ms"),
                     "check_ms": summary.get("check_ms"),
                     "calls": summary.get("calls"), "wall_s": arm.get("wall_s"),
                     "fg_s": arm.get("foreground_s"),
                     "plan": arm.get("plan"),
                     "steps": arm.get("steps", [])})
    return rows


def fmt(value, unit="", nd=1):
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.{nd}f}{unit}"
    return f"{value}{unit}"


def main() -> int:
    matrix = load(MATRIX)
    live = load(LIVE)
    notify = load(NOTIFY)
    rows = matrix_rows(matrix)
    dom = dominated(rows)
    lines: list[str] = []
    add = lines.append

    add("# Policy frontier — measured 2026-12-24 (Asia/Shanghai)\n")
    add(f"Snapshot captured `{matrix.get('tree_captured')}`; matrix evaluated "
        f"`{matrix.get('evaluated')}`. {matrix.get('n_steps')} pinned steps. "
        "Every matrix cell ran the same frozen trees; nothing was sent.\n")

    add("## 1. The candidate window, and what actually fixes it\n")
    add("| scope | steps landed (best split) | what the scope is |")
    add("| --- | --- | --- |")
    seen = {}
    for row in rows:
        if row["perception"] != "ax" or row["landed"] is None:
            continue
        key = row["scope"]
        if key not in seen or row["landed"] > seen[key]["landed"]:
            seen[key] = row
    for scope, row in sorted(seen.items(), key=lambda kv: -kv[1]["landed"]):
        add(f"| `{scope}` | **{row['landed']}/{row['n']}** ({row['split']}) | {row['cell']} |")
    add("")

    add("## 2. Every on-device cell\n")
    add("| cell | landed | decision p50 | model calls/step | task (reactive) | dominated by |")
    add("| --- | ---: | ---: | ---: | ---: | --- |")
    for row in sorted((r for r in rows if r["model"] == "ondevice" and r["landed"] is not None),
                      key=lambda r: (-r["landed"], r["task_ms"])):
        add(f"| `{row['cell']}` | {row['landed']}/{row['n']} | {fmt(row['ms_p50'], ' ms')} | "
            f"{fmt(row['calls'], '', 2)} | {fmt(row['task_ms'], ' ms', 0)} | "
            f"{('`' + dom[row['cell']] + '`') if row['cell'] in dom else '**frontier**'} |")
    add("")

    if live:
        add("## 3. Live arms (acted on the machine, receipts verified)\n")
        add("| arm | shape | landed | excluded | decision p50 | observations | checks | "
            "calls | wall |")
        add("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for row in live_rows(live):
            add(f"| `{row['arm']}` | {row['shape']} | {row['landed']}/{row['n']} | "
                f"{row['excluded']} | {fmt(row['p50'], ' ms')} | "
                f"{fmt(row['observe_ms'], ' ms', 0)} | {fmt(row['check_ms'], ' ms')} | "
                f"{row['calls']} | {fmt(row['wall_s'], ' s')} |")
        add("")
        add("Per step, live:\n")
        add("| step | " + " | ".join(r["arm"] for r in live_rows(live)) + " |")
        add("| --- | " + " | ".join("---" for _ in live_rows(live)) + " |")
        step_ids = [s["id"] for s in live.get("arms", {}).get(
            next(iter(live.get("arms", {})), ""), {}).get("steps", [])]
        for step_id in step_ids:
            cells = []
            for arm in live_rows(live):
                row = next((s for s in arm["steps"] if s["step"] == step_id), None)
                if row is None:
                    cells.append("—")
                elif row.get("excluded"):
                    cells.append("excluded")
                else:
                    mark = "✓" if row.get("landed") else "✗"
                    cells.append(f"{mark} {row.get('decision', {}).get('by', '—')}")
            add(f"| `{step_id}` | " + " | ".join(cells) + " |")
        add("")

    if notify:
        add("## 4. Notification-driven vs polling\n")
        n = notify.get("notify", {})
        p = notify.get("poll", {})
        add("| | notification | poll |")
        add("| --- | ---: | ---: |")
        add(f"| reads over {p.get('seconds', '—')} s | "
            f"{n.get('summary', {}).get('events', 0)} callbacks | {p.get('ticks', 0)} full reads |")
        add(f"| read cost p50 | — | {fmt(p.get('read_ms_p50'), ' ms')} |")
        add(f"| effective period | event-driven | {fmt(p.get('period_ms'), ' ms')} |")
        for det in p.get("detections", []):
            add(f"| detection latency ({det['label']}) | — | {fmt(det.get('latency_ms'), ' ms')} |")
        add("")

    add("## 5. Cost per step and per task\n")
    # List prices, not a bill: the free tier is $0 and the on-device bundle has no
    # marginal cost at all, but the same tokens cost real money on a paid channel,
    # so the number is reported both ways and labelled.
    IN_PER_M, OUT_PER_M = 0.10, 0.40
    add("| combination | landed | $/step on the free tier | $/step at list price | "
        "tokens/step | decision p50 | task ms/step |")
    add("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for row in sorted((r for r in rows if r["landed"] is not None and r["landed"] >= 6),
                      key=lambda r: (-r["landed"], r["ms_p50"])):
        n = max(row["n"], 1)
        tokens = row["tokens"] or 0
        if row["model"] == "freeapi":
            cell = matrix["cells"][row["cell"]]
            tin = cell.get("tokens_in", 0) / n
            tout = cell.get("tokens_out", 0) / n
            price = (tin / 1e6) * IN_PER_M + (tout / 1e6) * OUT_PER_M
            add(f"| `{row['cell']}` | {row['landed']}/{row['n']} | 0.00 | "
                f"~${price:.5f} | {tin:.0f} in / {tout:.0f} out | "
                f"{fmt(row['ms_p50'], ' ms')} | "
                f"{fmt(row['task_ms'] / n, ' ms', 0)} |")
        else:
            add(f"| `{row['cell']}` | {row['landed']}/{row['n']} | 0.00 | 0.00 | 0 | "
                f"{fmt(row['ms_p50'], ' ms')} | "
                f"{fmt(row['task_ms'] / n, ' ms', 0)} |")
    add("")
    add("List price is `$0.10 / M in`, `$0.40 / M out` applied to the measured token "
        "counts — an estimate of what the same tokens would cost on a paid channel, "
        "not a bill. The free tier itself was $0.00, and the on-device bundle has no "
        "marginal cost, only latency.\n")
    add("Per task = per step × the number of steps the task has. The state-machine "
        "shape does not change the decision cost; it changes the *observation* count "
        "from one per step to one per surface (section 6).\n")

    add("## 6. Verdict\n")
    add("**The candidate window is fixed by clipping, not by more scoring.** "
        "`visible` — the target window's nodes whose centres are inside both the "
        "window frame and the display — fits inside the 51-id alphabet for both "
        "surfaces here (22 nodes in TextEdit, 48 in Finder), so one pass sees the "
        "whole window including a toolbar that tree order puts at position 60+.\n")
    add("**Pruner-narrowing is negative value.** It was the predicted fix and it "
        "lost 4 steps: the pruner's scores say 'this label shares a word with the "
        "instruction', not 'this is the likeliest target', and sorting by that "
        "pushes the real target out of the alphabet. The pruner earns its keep "
        "deciding *geometry* and nothing else.\n")
    add("**Blocked scoring works but is dominated.** It reaches the same 8/9 as "
        "clipping at +18–21% per-task cost, and it destroys a talking model "
        "(9/9 → 5/9) because margin comparison assumes the model scores candidates.\n")
    add("**Vision is not a fallback here.** Perceived as `both`, it added zero "
        "landed steps in 28 cells and cost 0.4–1.5 s per step. As `vision` alone "
        "it landed 0/9, with three outright refusals from the model.\n")
    add("**Cheapest combination that still lands the steps:** `visible` + pruner "
        "for relational steps + on-device model for semantic ones = 8/9 at 209 ms "
        "and $0 per step. The free text model covers the last step for ~$0.0001 and "
        "~0.6 s of extra latency; nothing in this sweep needed the cloud.\n")
    add("## 7. Next structural bet\n")
    add("Observation, not decision, is the budget: a Finder tree read is 0.9–1.9 s "
        "against a 209 ms decision and a 0.2 ms pruner. Three moves follow, in order "
        "of leverage: (1) an AX-notification-driven loop, so the agent reads once "
        "per real change instead of once per step or per 400 ms; (2) the plan-once "
        "state machine that makes that read a *plan* rather than a per-step habit, "
        "with attribute checks (1–5 ms) confirming each transition; (3) only then "
        "does model choice matter at all.\n")
    OUT.write_text("\n".join(lines) + "\n")
    print(f"wrote {OUT.relative_to(ROOT)} ({len(lines)} lines)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
