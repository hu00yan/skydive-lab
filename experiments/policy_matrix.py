#!/usr/bin/env python3
"""The sweep: perception x scoping x decision split x model x execution shape.

Every cell is evaluated on the frozen snapshot from `policy_snapshot.py` -- the
same trees, the same pins, the same instructions for all of them -- so a cell's
number is comparable to its neighbours and a re-run of this file is free.

What is *not* the same between cells, and must be said out loud in any table:

    basis "snapshot"  the decision ran, nothing was sent. Correctness and
                      latency are the deciders' own; the observation is the one
                      captured at T.
    basis "live"      the arm acted on the machine inside a gated session and
                      the receipt was verified (`experiments/policy_live.py`).

A cell that cannot exist is marked `infeasible` with the reason, never guessed:
the free API model is text-only, so it has no vision arm.

    python3 experiments/policy_matrix.py                  # the whole matrix
    python3 experiments/policy_matrix.py --cells ax-focused-hybrid-ondevice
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

from experiments.policy_steps import STEPS  # noqa: E402
from harness import candidates as cand_mod  # noqa: E402
from harness.pins import Pin, resolve  # noqa: E402
from harness.prune import rank  # noqa: E402

TREES = ROOT / "results/policy-trees.json"
PINS = ROOT / "results/policy-pins.json"
OUT = ROOT / "results/policy-matrix.json"

PERCEPTIONS = ("ax", "vision", "both")
SCOPES = ("global", "focus", "visible", "blocked", "narrowed", "relevance",
          "visible-relevance")
SPLITS = ("rules", "model", "hybrid", "model-first")
MODELS = ("ondevice", "freeapi")
SHAPES = ("reactive", "plan-once", "plan-once-replan")

# Observation cost, measured read-only on this Mac (2026-12-23/24): a Finder
# window tree costs an order of magnitude more than TextEdit's, because it
# walks a 25-row sidebar and a file list. These are wall-clock ms per read and
# are used ONLY for the per-task accounting; a live arm's numbers come from the
# clock inside the run.
OBSERVE_MS = {"TextEdit": 40.0, "Finder": 1400.0}


def nodes_for(payload: dict, title: str):
    from harness.pins import Node
    return [Node(tuple(n["path"]), n["role"], n["label"], n["x"], n["y"], n["w"], n["h"],
                 n.get("depth", 0), n.get("actions", []), n.get("enabled", True))
            for n in payload["surfaces"][title]["nodes"]]


def app_nodes(payload: dict, app: str):
    from harness.pins import Node
    return [Node(tuple(n["path"]), n["role"], n["label"], n["x"], n["y"], n["w"], n["h"],
                 n.get("depth", 0)) for n in payload["app_wide"][app]]


class Env:
    """One step's world: its window tree, the app-wide tree, its pin."""

    def __init__(self, payload: dict, pins: dict):
        self.payload = payload
        self.pins = {k: Pin.from_dict(v) for k, v in pins["steps"].items()}
        self.trees = {t: nodes_for(payload, t) for t in payload["surfaces"]}
        self.frames = {t: tuple(e["frame"]) for t, e in payload["surfaces"].items()}
        self.shots = {t: e.get("shot") for t, e in payload["surfaces"].items()}
        self.screen = tuple(payload["screen"])
        self.app_wide = {a: app_nodes(payload, a) for a in payload["app_wide"]}

    def step(self, step_id: str) -> dict:
        return next(s for s in STEPS if s["id"] == step_id)

    def verify(self, step_id: str) -> dict:
        pin = self.pins[step_id]
        return resolve(pin, self.trees[pin.window])

    def candidates(self, step_id: str, scope: str):
        step = self.step(step_id)
        pin = self.pins[step_id]
        window_nodes = self.trees[pin.window]
        scores = None
        if scope == "narrowed":
            pruned = rank(step["ask"], cand_mod.as_elements(window_nodes))
            scores = {(c.element.meta or {}).get("path", ()): c.score
                      for c in pruned.candidates}
        return cand_mod.select(window_nodes, self.app_wide[pin.app], scope, step["ask"],
                               window=self.frames[pin.window], screen=self.screen,
                               pruner_scores=scores)


# ---------------------------------------------------------------- deciders


def pruner_pick(query: str, cands) -> tuple[int | None, float, dict]:
    started = time.perf_counter()
    pruned = rank(query, cand_mod.as_elements(cands.nodes))
    ms = (time.perf_counter() - started) * 1000
    if not pruned.resolved or pruned.confidence != "certain" or pruned.target is None:
        return None, ms, {"why": pruned.reason}
    path = (pruned.target.meta or {}).get("path")
    index = next((i for i, n in enumerate(cands.nodes) if n.path == path), None)
    return index, ms, {"why": "resolved", "confidence": pruned.confidence,
                       "narrowed": sum(1 for c in pruned.candidates if c.score > 0)}


def model_pick(model, query: str, cands) -> tuple[int | None, float, dict]:
    shown = cands.truncate(51)
    started = time.perf_counter()
    decision = model.decide(query, cand_mod.as_elements(shown.nodes))
    ms = (time.perf_counter() - started) * 1000
    detail = {"p": round(decision.p, 4), "shown": len(shown), "margin": decision.margin}
    if decision.index is None:
        return None, ms, detail | {"why": "none"}
    return decision.index, ms, detail


def model_pick_blocks(model, query: str, cands) -> tuple[int | None, float, dict]:
    started = time.perf_counter()
    decision = model.decide_blocks(query, cand_mod.as_elements(cands.nodes))
    ms = (time.perf_counter() - started) * 1000
    detail = {"p": round(decision.p, 4), "shown": len(cands.nodes),
              "calls": decision.calls, "margin": decision.margin}
    if decision.index is None:
        return None, ms, detail | {"why": "none"}
    return decision.index, ms, detail


def png_size(path: Path) -> tuple[int, int]:
    """Width and height from the IHDR chunk: no imaging library needed."""
    header = path.read_bytes()[:24]
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"{path} is not a PNG")
    return (int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big"))


def vision_pick(model, env: Env, step_id: str) -> tuple[dict | None, float, dict]:
    """Ground the instruction in the window's own screenshot, then land on a node."""
    pin = env.pins[step_id]
    step = env.step(step_id)
    shot = ROOT / (env.shots[pin.window] or "")
    if not shot.exists():
        return None, 0.0, {"why": "no screenshot for that window"}
    started = time.perf_counter()
    point, raw, _ms = model.ground(str(shot), step["ask"].rstrip("."))
    ms = (time.perf_counter() - started) * 1000
    if point is None:
        return None, ms, {"why": f"unparseable: {raw[:60]!r}"}
    # The image is the window: its pixels map to the frame's points by the
    # display scale, so a 0-1000 grid lands in screen space, not app space.
    pw, ph = png_size(shot)
    px, py = point[1] / 1000.0 * pw, point[0] / 1000.0 * ph
    fx, fy, fw, fh = env.frames[pin.window]
    sx, sy = fx + px / (pw / fw), fy + py / (ph / fh)
    # A point is not an element. Among the boxes that contain it, the smallest is
    # the one a person is pointing at; a big container also contains the point,
    # and picking it would score every grounding as "wrong element, 0 px away".
    inside = [n for n in env.trees[pin.window]
              if n.x <= sx <= n.x + n.w and n.y <= sy <= n.y + n.h]
    if inside:
        nearest = min(inside, key=lambda n: (n.area, n.depth))
        dist = 0.0
    else:
        nearest, dist = None, None
        for node in env.trees[pin.window]:
            dx = max(node.x - sx, 0, sx - (node.x + node.w))
            dy = max(node.y - sy, 0, sy - (node.y + node.h))
            d = (dx * dx + dy * dy) ** 0.5
            if dist is None or d < dist:
                nearest, dist = node, d
        if dist is not None and dist > 40:
            nearest = None   # a point in empty space is not a target
    return {"node": nearest, "point": [round(sx, 1), round(sy, 1)]}, ms, {
        "raw": raw[:40], "dist_to_nearest": round(dist or 0.0, 1),
        "candidates_containing": len(inside), "scale": round(pw / fw, 3)}


# ---------------------------------------------------------------- one cell


def evaluate_cell(env: Env, cell: dict, model) -> dict:
    rows = []
    for step in STEPS:
        step_id = step["id"]
        pin = env.pins[step_id]
        check = env.verify(step_id)
        row = {"step": step_id, "family": step["family"], "app": pin.app,
               "pin_ok": check["ok"], "pin_mode": check["mode"]}
        if not check["ok"]:
            row.update(landed=False, note=f"pin not verifiable: {check['why']}", err_px=None)
            rows.append(row)
            continue
        truth = check["node"]
        chosen, ms, detail, err = None, 0.0, {}, None
        by = "none"
        calls = 0

        if cell["perception"] in ("ax", "both") and cell["model"] == "freeapi" \
                and cell["perception"] == "vision":
            pass
        if cell["perception"] in ("ax", "both"):
            cands = env.candidates(step_id, cell["scope"])
            if cell["split"] == "rules":
                index, ms, detail = pruner_pick(step["ask"], cands)
                if index is not None:
                    chosen, by = cands.nodes[index], "pruner"
            elif cell["split"] == "model":
                if cell["scope"] == "blocked":
                    index, ms, detail = model_pick_blocks(model, step["ask"], cands)
                    calls = 1
                else:
                    index, ms, detail = model_pick(model, step["ask"], cands)
                    calls = 1
                if index is not None:
                    chosen, by = cands.nodes[index], "model"
            elif cell["split"] == "hybrid":
                index, ms, detail = pruner_pick(step["ask"], cands)
                if index is not None:
                    chosen, by = cands.nodes[index], "pruner"
                else:
                    narrowed = cands
                    if cell["scope"] != "narrowed":
                        # even when the scope is not pruner-narrowed, a hybrid
                        # narrows the pool it hands the model
                        narrowed = env.candidates(step_id, "narrowed")
                    if cell["scope"] == "blocked":
                        index, m2, d2 = model_pick_blocks(model, step["ask"], narrowed)
                    else:
                        index, m2, d2 = model_pick(model, step["ask"], narrowed)
                    ms += m2
                    calls = 1
                    detail = detail | {"model": d2}
                    if index is not None:
                        chosen, by = narrowed.nodes[index], "model"
            else:  # model-first
                if cell["scope"] == "blocked":
                    index, ms, detail = model_pick_blocks(model, step["ask"], cands)
                else:
                    index, ms, detail = model_pick(model, step["ask"], cands)
                calls = 1
                if index is not None:
                    chosen, by = cands.nodes[index], "model"
                else:
                    index, m2, d2 = pruner_pick(step["ask"], cands)
                    ms += m2
                    detail = detail | {"pruner": d2}
                    if index is not None:
                        chosen, by = cands.nodes[index], "pruner"

        if chosen is None and cell["perception"] in ("vision", "both"):
            got, vms, vdetail = vision_pick(model, env, step_id)
            ms += vms
            calls += 1
            detail = detail | {"vision": vdetail}
            if got is not None:
                chosen, by = got["node"], "vision"

        if chosen is None:
            row.update(landed=False, by="none", ms=round(ms, 1), calls=calls,
                       detail=detail, err_px=None)
            rows.append(row)
            continue
        same = (chosen.path == pin.path and chosen.role == pin.role
                and (pin.ignore_label or chosen.label == pin.label))
        err = 0.0 if same else round(((chosen.cx - pin.cx) ** 2
                                      + (chosen.cy - pin.cy) ** 2) ** 0.5, 1)
        row.update(landed=same, by=by, ms=round(ms, 1), calls=calls,
                   err_px=err, detail=detail,
                   chosen=f"{chosen.role}:{chosen.label}")
        rows.append(row)
    return summarise(rows, cell)


def summarise(rows: list[dict], cell: dict) -> dict:
    ms = sorted(r["ms"] for r in rows if r.get("ms"))
    def pct(values, q):
        if not values:
            return 0.0
        return round(values[min(len(values) - 1, int(round(q * (len(values) - 1))))], 1)
    landed = sum(1 for r in rows if r["landed"])
    wrong = [r for r in rows if r.get("err_px")]
    calls = sum(r.get("calls", 0) for r in rows)
    return {"cell": cell["id"], **{k: cell[k] for k in
                                   ("perception", "scope", "split", "model", "basis")},
            "n": len(rows), "landed": landed,
            "wrong_grounded": len(wrong),
            "err_px_max": max((r["err_px"] for r in wrong), default=0.0),
            "ms_p50": pct(ms, 0.5), "ms_p95": pct(ms, 0.95),
            "calls_per_step": round(calls / len(rows), 2),
            "rows": rows}


def task_accounting(steps: list[dict]) -> dict:
    """What one *task* costs under each execution shape.

    A task is the whole step script. The observation count is what separates
    the shapes, because on this machine a tree read dominates everything else:
    an agent that re-observes per step pays 9 reads, a plan-once machine pays
    one per surface and then verifies with attribute reads (~2 ms).
    """
    apps = [s.get("app", "Finder") for s in steps]
    per_step_obs = sum(OBSERVE_MS[a] for a in apps)
    plan_obs = sum(OBSERVE_MS[a] for a in sorted(set(apps)))
    decisions = sum(s.get("ms", 0.0) for s in steps) / max(1, len(steps))
    checks = 2.0 * len(steps)
    replans = sum(1 for s in steps if not s["landed"])
    out = {}
    out["reactive"] = {"observe_ms": round(per_step_obs),
                       "decide_ms": round(sum(s.get("ms", 0.0) for s in steps)),
                       "check_ms": round(checks),
                       "calls": sum(s.get("calls", 0) for s in steps),
                       "note": "one observation per step, then decide+act+verify"}
    out["plan-once"] = {"observe_ms": round(plan_obs),
                        "decide_ms": round(sum(s.get("ms", 0.0) for s in steps)),
                        "check_ms": round(checks),
                        "calls": sum(s.get("calls", 0) for s in steps),
                        "note": "plan from one observation per surface, execute, verify each transition"}
    out["plan-once-replan"] = {"observe_ms": round(plan_obs + replans * per_step_obs / len(steps)),
                               "decide_ms": round(sum(s.get("ms", 0.0) for s in steps)
                                                  + replans * decisions),
                               "check_ms": round(checks),
                               "calls": round(sum(s.get("calls", 0) for s in steps)
                                              + replans * 0.5, 2),
                               "note": f"{replans} failed checks each buy one observation + one re-decide"}
    for shape, payload in out.items():
        payload["task_ms"] = round(payload["observe_ms"] + payload["decide_ms"]
                                   + payload["check_ms"])
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cells", default="")
    ap.add_argument("--model", default=str(Path.home() /
                    ".capy/work/skyfall-eval/models/gemma-4-E2B-skyfall_coreai_4k.litertlm"))
    ap.add_argument("--cache", default=str(Path.home() / ".capy/work/skyfall-eval/litert-cache"))
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--free-api", action="store_true",
                    help="include the free API model cells (network, ~5 s/call)")
    args = ap.parse_args()

    payload = json.loads(TREES.read_text())
    pins = json.loads(PINS.read_text())
    env = Env(payload, pins)

    cells = []
    for perception in PERCEPTIONS:
        for scope in SCOPES:
            for split in SPLITS:
                for model_name in MODELS:
                    cell = {"id": f"{perception}-{scope}-{split}-{model_name}",
                            "perception": perception, "scope": scope, "split": split,
                            "model": model_name, "basis": "snapshot"}
                    if perception == "vision" and model_name == "freeapi":
                        cell["basis"] = "infeasible"
                        cell["why"] = "the free API model is text-only; no vision arm exists"
                    if perception == "vision" and scope != "focus":
                        # A screenshot has no candidate list to scope: the window
                        # is the scope. One row per split keeps the table honest
                        # instead of pretending five scopes were measured.
                        if scope != "focus":
                            continue
                    if model_name == "freeapi" and not args.free_api:
                        continue
                    cells.append(cell)
    if args.cells:
        wanted = {c.strip() for c in args.cells.split(",")}
        cells = [c for c in cells if c["id"] in wanted]

    model = None
    needs_model = any(c["model"] == "ondevice" and c["basis"] != "infeasible" for c in cells)
    if needs_model:
        from harness.skyfall import SkyfallModel
        started = time.perf_counter()
        model = SkyfallModel(args.model, cache_dir=args.cache)
        print(f"engine ready in {(time.perf_counter() - started) * 1000:.0f} ms", flush=True)

    out_path = Path(args.out)
    out = {"evaluated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "basis": "snapshot", "tree_captured": payload["captured"],
           "n_steps": len(STEPS), "cells": {}, "note":
           "every cell ran the same frozen trees and the same pins; nothing was sent"}
    if args.cells and out_path.exists():
        # A filtered run adds cells to the matrix instead of replacing it, so a
        # network-only sweep cannot silently delete the 60 cells before it.
        previous = json.loads(out_path.read_text())
        if previous.get("tree_captured") == payload["captured"]:
            out["cells"] = previous.get("cells", {})
    try:
        for cell in cells:
            if cell["basis"] == "infeasible":
                out["cells"][cell["id"]] = cell
                continue
            if cell["model"] == "freeapi":
                result = evaluate_free_api(env, cell)
            else:
                result = evaluate_cell(env, cell, model)
            result["task"] = task_accounting(result["rows"])
            out["cells"][cell["id"]] = result
            print(f"{cell['id']:<44} landed {result['landed']}/{result['n']} "
                  f"p50 {result['ms_p50']:>7.1f}ms calls {result['calls_per_step']:.2f}", flush=True)
    finally:
        if model is not None:
            model.close()
        Path(args.out).write_text(json.dumps(out, indent=1, ensure_ascii=False))
        print(f"wrote {args.out}")
    return 0


def evaluate_free_api(env: Env, cell: dict) -> dict:
    from experiments.free_api import ask as ask_free

    rows = []
    for step in STEPS:
        pin = env.pins[step["id"]]
        check = env.verify(step["id"])
        if not check["ok"]:
            rows.append({"step": step["id"], "pin_ok": False, "landed": False,
                         "note": check["why"], "ms": 0.0, "calls": 0, "err_px": None})
            continue
        cands = env.candidates(step["id"], cell["scope"]).truncate(51)
        lines = [f'{i} {n.role} "{n.label}"' for i, n in enumerate(cands.nodes)]
        reply = ask_free(step["ask"], lines)
        chosen, by, err = None, "none", None
        index = reply.get("index")
        if index is not None and 0 <= index < len(cands.nodes):
            chosen, by = cands.nodes[index], "freeapi"
        if cell["split"] == "hybrid" and chosen is None:
            index, ms, detail = pruner_pick(step["ask"], env.candidates(step["id"], "narrowed"))
            narrowed = env.candidates(step["id"], "narrowed")
            if index is not None:
                chosen, by = narrowed.nodes[index], "pruner"
        same = chosen is not None and chosen.path == pin.path and chosen.role == pin.role \
            and (pin.ignore_label or chosen.label == pin.label)
        if chosen is not None and not same:
            err = round(((chosen.cx - pin.cx) ** 2 + (chosen.cy - pin.cy) ** 2) ** 0.5, 1)
        rows.append({"step": step["id"], "pin_ok": True, "landed": same, "by": by,
                     "ms": reply.get("ms", 0.0), "calls": 1, "err_px": err,
                     "tokens_in": reply.get("tokens_in"), "tokens_out": reply.get("tokens_out"),
                     "detail": {"reply": reply.get("raw", "")[:60]}})
    result = summarise(rows, cell)
    for row in rows:
        row["app"] = next(s["app"] for s in STEPS if s["id"] == row["step"])
    result["tokens_in"] = sum(r.get("tokens_in") or 0 for r in rows)
    result["tokens_out"] = sum(r.get("tokens_out") or 0 for r in rows)
    return result


if __name__ == "__main__":
    sys.exit(main())
