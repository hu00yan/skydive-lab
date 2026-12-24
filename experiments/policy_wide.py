#!/usr/bin/env python3
"""The 36-step frozen-snapshot benchmark: pins, three arms, one table.

Everything here reads the frozen capture from 2026-12-23T16:16:33Z
(`results/policy-trees.json`); nothing is captured, raised, clicked or typed.
The tally is the snapshot-basis tally: the decision ran, nothing was sent.

    python3 experiments/policy_wide.py --pins    # build + self-check the pins
    python3 experiments/policy_wide.py --run     # pruner | on-device | hybrid
    python3 experiments/policy_wide.py --report  # markdown from the json

All three arms see the same candidate window (`visible`: the window tree
clipped to the window frame and the display) and the same pins. The hybrid is
"pruner first; if it declines, the on-device model over the same window" --
no pruner re-ranking, because the 2026-12-24 frontier measured that as negative.
The scroll steps are scored at `visible` (where they are unreachable by
construction) and probed again on the full window tree (`focus`).
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from experiments.wide_steps import EXCLUDED, STEPS  # noqa: E402
from harness import candidates as cand_mod  # noqa: E402
from harness.pins import Node, Pin, build, resolve, selector_from_dict  # noqa: E402
from harness.prune import rank  # noqa: E402

TREES = ROOT / "results/policy-trees.json"
PINS = ROOT / "results/policy-wide-pins.json"
OUT = ROOT / "results/policy-wide.json"
MD = ROOT / "results/policy-wide.md"
DEFAULT_MODEL = (Path.home() / ".capy/work/skyfall-eval/models/"
                 "gemma-4-E2B-skyfall_coreai_4k.litertlm")
CACHE = Path.home() / ".capy/work/skyfall-eval/litert-cache"

ARMS = ("pruner", "ondevice", "hybrid")
ORIGINAL_NINE = {"te_focus", "te_type", "te_second_checkbox", "te_leftmost_checkbox",
                 "te_smallest_button", "finder_file", "finder_back", "finder_share",
                 "finder_listview"}

# Pre-registered in docs/benchmarks.md at commit 067f480, before `--run`.
PREDICTED = {
    "pruner": {"visible": 15, "focus_scroll": 0,
               "family": {"semantic": 3, "relational": 12, "typing": 0, "scroll": 0}},
    "ondevice": {"visible": 18, "focus_scroll": 2,
                 "family": {"semantic": 17, "relational": 0, "typing": 1, "scroll": 0}},
    "hybrid": {"visible": 30, "focus_scroll": 2,
               "family": {"semantic": 17, "relational": 12, "typing": 1, "scroll": 0}},
}


def nodes_of(payload: dict, title: str) -> list[Node]:
    return [Node(tuple(n["path"]), n["role"], n["label"], n["x"], n["y"], n["w"], n["h"],
                 n.get("depth", 0), n.get("actions", []), n.get("enabled", True))
            for n in payload["surfaces"][title]["nodes"]]


def app_nodes(payload: dict, app: str) -> list[Node]:
    return [Node(tuple(n["path"]), n["role"], n["label"], n["x"], n["y"], n["w"], n["h"],
                 n.get("depth", 0)) for n in payload["app_wide"][app]]


def _selector_pool(selector, nodes: list[Node]) -> list[Node]:
    return [n for n in nodes
            if (selector.role is None or n.role == selector.role)
            and (selector.label is None or n.label.lower() == selector.label.lower())
            and (selector.label_contains is None
                 or selector.label_contains.lower() in n.label.lower())]


# ------------------------------------------------------------------ pin build
def build_wide(payload: dict) -> dict:
    trees = {title: nodes_of(payload, title) for title in payload["surfaces"]}
    out = {"built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "tree_captured": payload["captured"], "trees": str(TREES.relative_to(ROOT)),
           "n_steps": len(STEPS), "steps": {}, "survivors": [], "dropped": {},
           "excluded": {}}
    for step in STEPS:
        nodes = trees[step["window"]]
        pin, why = build(step, nodes)
        if pin is None:
            out["dropped"][step["id"]] = why
            continue
        pin.ignore_label = bool(step.get("ignore_label"))
        # Self-check: the rule and the pin must agree on the frozen tree.
        check = resolve(pin, nodes)
        entry = pin.as_dict()
        entry.update({
            "ask": step["ask"], "verb": step["verb"], "family": step["family"],
            "text": step.get("text"),
            "expect_answer": f"{pin.role}:{pin.label} @{list(pin.path)} "
                             f"rect={pin.w}x{pin.h}+{pin.x}+{pin.y}",
        })
        for key in ("readback", "readback_from", "requires_scroll", "note"):
            if step.get(key) is not None:
                entry[key] = step[key]
        entry["self_check"] = {k: v for k, v in check.items() if k != "node"}
        out["steps"][step["id"]] = entry
        if check["ok"]:
            out["survivors"].append(step["id"])
        else:
            out["dropped"][step["id"]] = check["why"]
    out["n_survivors"] = len(out["survivors"])

    for item in EXCLUDED:
        nodes = trees[item["window"]]
        sel = item["selector"]
        pool = _selector_pool(sel, nodes)
        entry = {"ask": item["ask"], "app": item["app"], "window": item["window"],
                 "why": item["why"], "matching": [f"{n.role}:{n.label}" for n in pool],
                 "n_matching": len(pool),
                 "selector": sel.as_dict()}
        if item["why"] == "tie":
            pin, why = build(dict(item, id=item["id"]), nodes)
            entry["selector_check"] = why or ("built (unexpected)" if pin else "")
        out["excluded"][item["id"]] = entry
    return out


# ------------------------------------------------------------------ arm logic
class Env:
    def __init__(self, payload: dict, pins_payload: dict):
        self.payload = payload
        self.pins = {k: Pin.from_dict(v) for k, v in pins_payload["steps"].items()}
        self.trees = {t: nodes_of(payload, t) for t in payload["surfaces"]}
        self.frames = {t: tuple(e["frame"]) for t, e in payload["surfaces"].items()}
        self.screen = tuple(payload["screen"])
        self.app_wide = {a: app_nodes(payload, a) for a in payload["app_wide"]}

    def step(self, step_id: str) -> dict:
        for s in STEPS:
            if s["id"] == step_id:
                return s
        raise KeyError(step_id)

    def candidates(self, step_id: str, scope: str):
        pin = self.pins[step_id]
        return cand_mod.select(self.trees[pin.window], self.app_wide[pin.app], scope,
                               self.step(step_id)["ask"],
                               window=self.frames[pin.window], screen=self.screen)


def pruner_pick(query: str, cands) -> tuple[int | None, float, dict]:
    started = time.perf_counter()
    pruned = rank(query, cand_mod.as_elements(cands.nodes))
    ms = (time.perf_counter() - started) * 1000
    if not pruned.resolved or pruned.confidence != "certain" or pruned.target is None:
        return None, ms, {"why": pruned.reason}
    path = (pruned.target.meta or {}).get("path")
    index = next((i for i, n in enumerate(cands.nodes) if n.path == path), None)
    return index, ms, {"why": "resolved", "confidence": pruned.confidence}


def model_pick(model, query: str, cands) -> tuple[int | None, float, dict]:
    shown = cands.truncate(51)
    started = time.perf_counter()
    decision = model.decide(query, cand_mod.as_elements(shown.nodes))
    ms = (time.perf_counter() - started) * 1000
    detail = {"p": round(decision.p, 4), "shown": len(shown.nodes),
              "margin": None if decision.margin is None else round(decision.margin, 3)}
    if decision.index is None:
        return None, ms, detail | {"why": "none"}
    return decision.index, ms, detail


def evaluate_row(env: Env, pin: Pin, step: dict, arm: str, scope: str, model) -> dict:
    check = resolve(pin, env.trees[pin.window])
    row = {"step": pin.step, "family": step["family"], "app": pin.app,
           "scope": scope, "pin_ok": check["ok"], "pin_mode": check["mode"],
           "truth": {"role": pin.role, "label": pin.label, "path": list(pin.path),
                     "rect": [pin.x, pin.y, pin.w, pin.h]}}
    if not check["ok"]:
        row.update(landed=False, note=f"pin not verifiable: {check['why']}", err_px=None,
                   ms=0.0, calls=0)
        return row
    truth = check["node"]
    cands = env.candidates(pin.step, scope)
    chosen, ms, detail, calls = None, 0.0, {}, 0
    if arm == "pruner":
        index, ms, detail = pruner_pick(step["ask"], cands)
        if index is not None:
            chosen = cands.nodes[index]
    elif arm == "ondevice":
        index, ms, detail = model_pick(model, step["ask"], cands)
        calls = 1
        if index is not None:
            chosen = cands.nodes[index]
    else:  # hybrid: pruner first, model over the SAME visible window otherwise
        index, ms, detail = pruner_pick(step["ask"], cands)
        if index is not None:
            chosen = cands.nodes[index]
            detail["by"] = "pruner"
        else:
            index, m2, d2 = model_pick(model, step["ask"], cands)
            ms += m2
            calls = 1
            detail = detail | {"model": d2, "by": "model"}
            if index is not None:
                chosen = cands.nodes[index]
    row.update(ms=round(ms, 1), calls=calls,
               candidates=len(cands.nodes), detail=detail)
    if chosen is None:
        row.update(landed=False, by="none", err_px=None)
        if step["family"] == "scroll":
            row["note"] = ("target is below the visible fold; the visible candidate "
                           "window cannot contain it and no arm has a scroll verb")
        return row
    same = (chosen.path == pin.path and chosen.role == pin.role
            and (pin.ignore_label or chosen.label == pin.label))
    err = 0.0 if same else round(((chosen.cx - truth.cx) ** 2
                                  + (chosen.cy - truth.cy) ** 2) ** 0.5, 1)
    row.update(landed=same, chosen=f"{chosen.role}:{chosen.label}",
               chosen_path=list(chosen.path), err_px=err)
    return row


def summarise(rows: list[dict], arm: str, scope: str) -> dict:
    def pct(vals, q):
        if not vals:
            return 0.0
        vals = sorted(vals)
        return round(vals[min(len(vals) - 1, int(round(q * (len(vals) - 1))))], 1)

    ms = [r["ms"] for r in rows if r.get("pin_ok")]
    wrong = [r for r in rows if r.get("err_px") not in (None, 0.0)]
    return {
        "arm": arm, "scope": scope, "n": len(rows),
        "landed": sum(1 for r in rows if r["landed"]),
        "wrong_grounded": len(wrong),
        "err_px_max": max((r["err_px"] for r in wrong), default=0.0),
        "declined": sum(1 for r in rows if r["landed"] is False and r.get("err_px") is None),
        "calls_total": sum(r.get("calls", 0) for r in rows),
        "ms_p50": pct(ms, 0.5), "ms_p95": pct(ms, 0.95),
        "rows": rows,
    }


def run_arms(payload: dict, pins_payload: dict, model_path: str, cache: str) -> dict:
    env = Env(payload, pins_payload)
    from harness.skyfall import SkyfallModel
    started = time.perf_counter()
    model = SkyfallModel(model_path, cache_dir=cache)
    load_ms = (time.perf_counter() - started) * 1000
    out = {"evaluated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "basis": "snapshot", "tree_captured": payload["captured"],
           "n_steps": len(STEPS), "model_load_ms": round(load_ms),
           "hybrid": "pruner-certain first; on-device model over the same visible window "
                     "when it declines (no pruner re-ranking)",
           "arms": {}, "scroll_full_tree": {}}
    try:
        for arm in ARMS:
            rows = []
            for step in STEPS:
                rows.append(evaluate_row(env, env.pins[step["id"]], step, arm, "visible", model))
            out["arms"][arm] = summarise(rows, arm, "visible")
            s = out["arms"][arm]
            print(f"{arm:<9} visible landed {s['landed']:>2}/{s['n']} "
                  f"p50 {s['ms_p50']:>7.1f} ms calls {s['calls_total']:>2} "
                  f"wrong {s['wrong_grounded']}", flush=True)
        scroll_steps = [s for s in STEPS if s["family"] == "scroll"]
        for arm in ARMS:
            rows = [evaluate_row(env, env.pins[step["id"]], step, arm, "focus", model)
                    for step in scroll_steps]
            out["scroll_full_tree"][arm] = summarise(rows, arm, "focus")
            s = out["scroll_full_tree"][arm]
            print(f"{arm:<9} focus   scroll  {s['landed']:>2}/{s['n']}", flush=True)
    finally:
        model.close()
    return out


# ------------------------------------------------------------------ report
def build_report(result: dict, pins_payload: dict) -> str:
    lines = [
        "# The 36-step frozen-snapshot benchmark",
        "",
        f"Snapshot `{result['tree_captured']}`; evaluated `{result['evaluated']}`. "
        f"All arms: basis `snapshot` (decision ran, nothing sent). "
        f"Model load {result['model_load_ms']} ms.",
        "",
        "## Arm totals at the `visible` window",
        "",
        "| arm | landed | wrong (grounded elsewhere) | declined | p50 ms | p95 ms | calls |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for arm in ARMS:
        s = result["arms"][arm]
        lines.append(f"| `{arm}` | **{s['landed']}/{s['n']}** | {s['wrong_grounded']} | "
                     f"{s['declined']} | {s['ms_p50']} | {s['ms_p95']} | "
                     f"{s['calls_total']} |")
    lines += ["", "## Prediction check (pre-registered before the run)", "",
              "| arm | predicted visible | measured visible | predicted scroll (focus) | measured scroll (focus) |",
              "| --- | ---: | ---: | ---: | ---: |"]
    for arm in ARMS:
        s = result["arms"][arm]
        f = result["scroll_full_tree"][arm]
        lines.append(f"| `{arm}` | {PREDICTED[arm]['visible']}/{s['n']} | "
                     f"**{s['landed']}/{s['n']}** | "
                     f"{PREDICTED[arm]['focus_scroll']}/{f['n']} | {f['landed']}/{f['n']} |")
    lines += ["", "| family | arm | predicted | measured |", "| --- | --- | ---: | ---: |"]
    for fam in ("semantic", "relational", "typing", "scroll"):
        for arm in ARMS:
            got = sum(1 for r in result["arms"][arm]["rows"]
                      if r["family"] == fam and r["landed"])
            lines.append(f"| {fam} | `{arm}` | {PREDICTED[arm]['family'][fam]} | {got} |")
    lines += ["", "## By family (`visible`)", "",
              "| family | n | pruner | on-device | hybrid |", "| --- | ---: | ---: | ---: | ---: |"]
    families = []
    for step in STEPS:
        if step["family"] not in families:
            families.append(step["family"])
    for fam in families:
        row = [fam]
        n = sum(1 for s in STEPS if s["family"] == fam)
        row.append(str(n))
        for arm in ARMS:
            row.append(str(sum(1 for r in result["arms"][arm]["rows"]
                               if r["family"] == fam and r["landed"])))
        lines.append("| " + " | ".join(row) + " |")
    for label, keep in (("original 9", True), ("new 27", False)):
        parts = [f"| {label} | "
                 f"{sum(1 for s in STEPS if (s['id'] in ORIGINAL_NINE) == keep)} |"]
        for arm in ARMS:
            rows = [r for r in result["arms"][arm]["rows"]
                    if (r["step"] in ORIGINAL_NINE) == keep]
            parts.append(f" {sum(1 for r in rows if r['landed'])}/{len(rows)} |")
        lines.append("".join(parts).replace("| |", "|").replace("| | ", "| "))
    lines += ["", "## Scroll steps on the full window tree (`focus`)", "",
              "| arm | landed | p50 ms | calls |", "| --- | ---: | ---: | ---: |"]
    for arm in ARMS:
        s = result["scroll_full_tree"][arm]
        lines.append(f"| `{arm}` | {s['landed']}/{s['n']} | {s['ms_p50']} | "
                     f"{s['calls_total']} |")
    lines += ["", "## Per-step results (`visible`)", "",
              "| step | family | truth | pruner | on-device | hybrid |",
              "| --- | --- | --- | --- | --- | --- |"]
    by_step = {arm: {r["step"]: r for r in result["arms"][arm]["rows"]} for arm in ARMS}
    for step in STEPS:
        sid = step["id"]
        pin = pins_payload["steps"].get(sid, {})
        truth = f"{pin.get('role')}:{pin.get('label')}"
        cells = []
        for arm in ARMS:
            r = by_step[arm][sid]
            if r["landed"]:
                cell = "✅"
            elif r.get("err_px"):
                cell = f"❌ {r.get('chosen')} ({r['err_px']} px)"
            else:
                cell = "—"
            cells.append(cell)
        lines.append(f"| `{sid}` | {step['family']} | {truth} | " + " | ".join(cells) + " |")
    lines += ["", "## Excluded candidates (ambiguous, not guessed)", "",
              "| candidate | why | matching nodes |", "| --- | --- | --- |"]
    for sid, ex in pins_payload.get("excluded", {}).items():
        lines.append(f"| `{sid}` | {ex['why']} | "
                     f"{', '.join(ex['matching']) or ex.get('selector_check', '')} |")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pins", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--model", default=str(DEFAULT_MODEL))
    ap.add_argument("--cache", default=str(CACHE))
    args = ap.parse_args()
    payload = json.loads(TREES.read_text())
    if args.pins:
        pins = build_wide(payload)
        PINS.write_text(json.dumps(pins, indent=1, ensure_ascii=False))
        print(f"wrote {PINS.relative_to(ROOT)}: "
              f"{pins['n_survivors']}/{pins['n_steps']} survive")
        for sid, entry in pins["steps"].items():
            print(f"  ✓ {sid:<26} {entry['role']}:{entry['label']!r} "
                  f"path={entry['path']} rect={entry['w']}x{entry['h']}+{entry['x']}+{entry['y']}")
        for sid, why in pins["dropped"].items():
            print(f"  ✗ {sid:<26} DROPPED: {why}")
        for sid, entry in pins["excluded"].items():
            print(f"  ⊘ {sid:<26} EXCLUDED: {entry['why']} "
                  f"({', '.join(entry['matching']) or entry.get('selector_check', '')})")
    if args.run:
        pins_payload = json.loads(PINS.read_text())
        result = run_arms(payload, pins_payload, args.model, args.cache)
        OUT.write_text(json.dumps(result, indent=1, ensure_ascii=False))
        print(f"wrote {OUT.relative_to(ROOT)}")
    if args.report:
        result = json.loads(OUT.read_text())
        pins_payload = json.loads(PINS.read_text())
        MD.write_text(build_report(result, pins_payload))
        print(f"wrote {MD.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
