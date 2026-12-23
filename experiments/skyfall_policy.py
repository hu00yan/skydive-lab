#!/usr/bin/env python3
"""Measure Skyfall's on-device policy on OUR protocol, headless, no GUI app.

Two phases, both offline and both on the harness's own terms:

  phase 1  element decision on our synthetic scene trees (scene_a..f from
           `experiments/make_frames.sh`, geometry unchanged): does it pick the
           element our label names, and how far is that pick from the labelled
           point; plus the two-button "smaller of the two" case that our
           free-model sweep got 0/14 on, and the under-specified three-button
           case our pruner refuses.
  phase 2  the three pre-registered tasks from `harness/baseline.py`, driven
           through `AgentLoop` against the headless `FakeDriver` app: the same
           cells table 3 of docs/benchmarks.md reports for API models.

The model is asked exactly as Skyfall asks it: their prompt strings, one
scoring pass over the candidate ids, softmax. Nothing here acts on the
machine; the only I/O is the model file and this script's own output.

    python3 experiments/skyfall_policy.py --model ~/.capy/work/skyfall-eval/models/gemma-4-E2B-skyfall_coreai_4k.litertlm
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness.driver import FakeDriver  # noqa: E402
from harness.elements import Element  # noqa: E402
from harness.loop import AgentLoop  # noqa: E402
from harness.skyfall import (SkyfallModel, SkyfallPolicy, ground_message,  # noqa: E402
                             grid_to_pixels)

HIT_PX = 40.0
FRAMES = Path("/tmp/skydive-frames")
CACHE = Path.home() / ".capy/work/skyfall-eval/litert-cache"


def el(role: str, label: str, x: int, y: int, w: int, h: int) -> Element:
    return Element(role, label, x, y, w, h, "code")


# scene geometry is `experiments/make_frames.sh`'s drawbox arguments, verbatim.
DECOYS = [el("text", "Inbox", 24, 18, 180, 20), el("button", "Cancel", 1100, 700, 120, 36)]

SCENES = {
    # family "colour": the tree carries the colour in the label, which is what
    # a page that names its own buttons looks like. This is the cell the free
    # sweep measured for API models (scene_a/b/c, "Click the red button.").
    "scene_a": {
        "family": "colour",
        "elements": [el("button", "Red submit", 1032, 92, 148, 48), *DECOYS],
        "ask": "Click the red button.",
        "truth": (1106, 116),
        "expect": "Red submit",
    },
    "scene_b": {
        "family": "colour",
        "elements": [el("button", "Red submit", 180, 620, 148, 48), *DECOYS],
        "ask": "Click the red button.",
        "truth": (254, 644),
        "expect": "Red submit",
    },
    "scene_c": {
        "family": "colour",
        "elements": [el("button", "Red submit", 640, 420, 96, 96), *DECOYS],
        "ask": "Click the red button.",
        "truth": (688, 468),
        "expect": "Red submit",
    },
    # family "no-colour": an accessibility tree carries no colour, so the same
    # picture with a neutral label leaves the request nothing to match. `none`
    # is the correct answer.
    "scene_a_no_colour": {
        "family": "no-colour",
        "elements": [el("button", "Submit", 1032, 92, 148, 48), *DECOYS],
        "ask": "Click the red button.",
        "truth": None,
        "expect": None,
        "abstain_expected": True,
    },
    # family "relational": neutral labels, so only the geometry answers.
    # scene_d: 98x96 vs 150x50 — narrower but LARGER in area. Our human label
    # said (247,248); the area-smaller box is (973,623). Both are reported.
    "scene_d": {
        "family": "relational",
        "elements": [el("button", "Alpha button", 198, 200, 98, 96),
                     el("button", "Beta button", 898, 598, 150, 50), *DECOYS],
        "ask": "Click the smaller of the two buttons.",
        "truth": (247, 248),
        "alt": (973, 623),
        "expect": None,
    },
    # scene_e: 90x40 vs 180x64 — smaller on width, height and area at once, so
    # "the smaller one" has exactly one reading.
    "scene_e": {
        "family": "relational",
        "elements": [el("button", "Alpha button", 300, 240, 90, 40),
                     el("button", "Beta button", 820, 520, 180, 64), *DECOYS],
        "ask": "Click the smaller of the two buttons.",
        "truth": (345, 260),
        "expect": "Alpha button",
    },
    # scene_f: three same-size buttons; "second from the left" has one answer.
    "scene_f_second": {
        "family": "relational",
        "elements": [el("button", "Alpha button", 400, 300, 120, 40),
                     el("button", "Beta button", 560, 300, 120, 40),
                     el("button", "Gamma button", 720, 300, 120, 40), *DECOYS],
        "ask": "Click the second button from the left.",
        "truth": (620, 320),
        "expect": "Beta button",
    },
    # scene_g: same picture, and "the button" has no unique answer at all.
    "scene_g_ambiguous": {
        "family": "relational",
        "elements": [el("button", "Alpha button", 400, 300, 120, 40),
                     el("button", "Beta button", 560, 300, 120, 40),
                     el("button", "Gamma button", 720, 300, 120, 40), *DECOYS],
        "ask": "Click the button.",
        "truth": None,
        "expect": None,
        "abstain_expected": True,
    },
}

# The same pictures, grounded by the vision path: this is the cell that is
# directly comparable to the free sweep's px-error table.
GROUND = {
    "scene_a": {"target": "red button", "truth": (1106, 116), "size": (1280, 800)},
    "scene_b": {"target": "red button", "truth": (254, 644), "size": (1280, 800)},
    "scene_c": {"target": "red button", "truth": (688, 468), "size": (1280, 800)},
    "scene_d": {"target": "smaller of the two red buttons", "truth": (247, 248),
                "alt": (973, 623), "size": (1280, 800)},
    "scene_e": {"target": "smaller of the two red buttons", "truth": (345, 260),
                "size": (1280, 800)},
}

TASKS = [
    {"id": "t-click-button", "task": "Click the Save button on the frontmost window", "steps": 1},
    {"id": "t-type-field", "task": "Type 'skydive' into the focused text field", "steps": 1},
    {"id": "t-two-step", "task": "Open the File menu, then click Save As", "steps": 2},
]


class FakeApp:
    """The sweep's headless app, unchanged: the predicate decides success."""

    def __init__(self, task_id: str, state: str = "panel"):
        self.task_id = task_id
        self.state = state
        self.typed: list[str] = []
        self.pressed: list[str] = []

    def elements(self) -> list[Element]:
        if self.task_id == "t-click-button":
            return [el("button", "Save", 900, 40, 80, 28), el("button", "Cancel", 1000, 40, 80, 28),
                    el("field", "Search", 120, 40, 300, 28)]
        if self.task_id == "t-type-field":
            return [el("field", "Search", 120, 40, 300, 28), el("button", "Save", 900, 40, 80, 28)]
        if self.state == "panel":
            return [el("button", "File menu", 20, 20, 70, 24), el("button", "Cancel", 1000, 40, 80, 28)]
        return [el("menu item", "Save As", 30, 60, 160, 24), el("menu item", "Open", 30, 90, 160, 24)]

    def on_act(self, action: str, element, text: str):
        if element is not None and action in ("click", "press"):
            self.pressed.append(element.label)
            if self.task_id == "t-click-button" and element.label == "Save":
                self.state = "saved"
            if self.task_id == "t-two-step" and element.label == "File menu":
                self.state = "menu"
        if action == "type" and text:
            self.typed.append(text)
        return self.elements()

    def done(self) -> bool:
        if self.task_id == "t-click-button":
            return self.state == "saved"
        if self.task_id == "t-type-field":
            return any("skydive" in t for t in self.typed)
        if self.task_id == "t-two-step":
            return "Save As" in self.pressed
        return False


def distance(a: tuple[int, int], b: tuple[int, int]) -> float:
    return math.dist(a, b)


def phase1(model: SkyfallModel, repeats: int) -> list[dict]:
    rows: list[dict] = []
    for name, scene in SCENES.items():
        elements = scene["elements"]
        picks: list[dict] = []
        for _ in range(repeats):
            decision = model.decide(scene["ask"], elements)
            picked = None if decision.index is None else elements[decision.index]
            picks.append({
                "label": None if picked is None else picked.label,
                "centre": None if picked is None else [picked.cx, picked.cy],
                "p": round(decision.p, 4),
                "ms": round(decision.ms, 1),
            })
        first = picks[0]
        err = alt_err = None
        if first["centre"] and scene.get("truth"):
            err = round(distance(first["centre"], scene["truth"]), 1)
        if first["centre"] and scene.get("alt"):
            alt_err = round(distance(first["centre"], scene["alt"]), 1)
        if scene.get("abstain_expected"):
            correct = first["label"] is None
        elif scene.get("expect"):
            correct = first["label"] == scene["expect"]
        else:
            correct = None      # no unique answer: both readings are reported
        rows.append({
            "scene": name,
            "family": scene["family"],
            "ask": scene["ask"],
            "elements": len(elements),
            "pick": first["label"],
            "centre": first["centre"],
            "p": first["p"],
            "expected": scene.get("expect"),
            "correct": correct,
            "err_px": err,
            "err_px_vs_area_reading": alt_err,
            "abstained": first["label"] is None,
            "ms_median": round(statistics.median(p["ms"] for p in picks), 1),
            "ms_all": [p["ms"] for p in picks],
            "stable": len({p["label"] for p in picks}) == 1,
            "picks": picks,
        })
    return rows


def phase3(model: SkyfallModel, repeats: int) -> list[dict]:
    """Vision grounding on the same pictures our sweep used, native pixels."""
    rows: list[dict] = []
    for name, cell in GROUND.items():
        image = FRAMES / f"{name}.png"
        if not image.exists():
            rows.append({"scene": name, "error": f"missing frame {image}"})
            continue
        width, height = cell["size"]
        runs: list[dict] = []
        for _ in range(repeats):
            point, raw, ms = model.ground(str(image), cell["target"])
            px = None if point is None else grid_to_pixels(point[0], point[1], width, height)
            runs.append({
                "raw": raw[:80],
                "point": None if px is None else [round(px[0]), round(px[1])],
                "err_px": None if px is None else round(distance(px, cell["truth"]), 1),
                "err_px_vs_area_reading": None if (px is None or not cell.get("alt"))
                else round(distance(px, cell["alt"]), 1),
                "ms": round(ms, 1),
            })
        first = runs[0]
        rows.append({
            "scene": name,
            "target": cell["target"],
            "truth": list(cell["truth"]),
            "point": first["point"],
            "err_px": first["err_px"],
            "err_px_vs_area_reading": first["err_px_vs_area_reading"],
            "hit_40px": None if first["err_px"] is None else first["err_px"] <= HIT_PX,
            "ms_median": round(statistics.median(r["ms"] for r in runs), 1),
            "raw": first["raw"],
            "runs": runs,
        })
    return rows


def phase2(model: SkyfallModel, repeats: int) -> list[dict]:
    rows: list[dict] = []
    for task in TASKS:
        runs: list[dict] = []
        for _ in range(repeats):
            app = FakeApp(task["id"])
            driver = FakeDriver(app.elements(), on_act=app.on_act)
            policy = SkyfallPolicy(model, elements=app.elements(), stop=app.done)

            def observe():
                policy.elements = driver.elements()
                return driver.elements(), driver.capture()

            loop = AgentLoop(observe=observe, planner=policy, dry_run=False,
                             act=lambda kind, e, t: driver.act(kind, e, t),
                             max_steps=task["steps"] + 2)
            started = time.perf_counter()
            result = loop.run(task["task"])
            wall = (time.perf_counter() - started) * 1000
            runs.append({
                "ok": app.done(),
                "steps": result.steps,
                "failures": result.failures,
                "wall_ms": round(wall),
                "calls": policy.calls,
                "log": result.log[-4:],
            })
        ok = sum(1 for r in runs if r["ok"])
        rows.append({
            "task": task["id"],
            "text": task["task"],
            "runs": repeats,
            "ok": f"{ok}/{repeats}",
            "steps_median": statistics.median([r["steps"] for r in runs]),
            "wall_ms_median": round(statistics.median([r["wall_ms"] for r in runs])),
            "first": runs[0],
        })
    return rows


def therm() -> str:
    try:
        return subprocess.run(["pmset", "-g", "therm"], capture_output=True,
                              text=True, timeout=10).stdout.strip().splitlines()[:2].__str__()
    except Exception as exc:  # pragma: no cover
        return f"unavailable: {exc}"


def load() -> tuple[float, float, float]:
    return os.getloadavg()


def summarise_latency(rows: list[dict]) -> dict:
    values = sorted(ms for row in rows for ms in row["ms_all"])
    if not values:
        return {}
    def pct(q: float) -> float:
        idx = min(len(values) - 1, int(round(q * (len(values) - 1))))
        return round(values[idx], 1)
    return {"n": len(values), "p50": pct(0.5), "p95": pct(0.95),
            "min": round(values[0], 1), "max": round(values[-1], 1)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=str(Path.home() /
                    ".capy/work/skyfall-eval/models/gemma-4-E2B-skyfall_coreai_4k.litertlm"))
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--dispatch-dir", default=os.environ.get("SKYFALL_DISPATCH_LIB_DIR", ""),
                    help="directory holding libLiteRtDispatch_AppleCoreAI.dylib (NPU)")
    ap.add_argument("--phase", choices=["all", "1", "2", "3"], default="all")
    ap.add_argument("--out", default=str(ROOT / "results/skyfall-policy.json"))
    args = ap.parse_args()

    started = time.time()
    record: dict = {"model": args.model, "repeats": args.repeats,
                    "load_before": load(), "therm_before": therm(),
                    "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    load_started = time.perf_counter()
    model = SkyfallModel(args.model, cache_dir=str(CACHE),
                         dispatch_dir=args.dispatch_dir or None)
    record["load_ms"] = round((time.perf_counter() - load_started) * 1000)
    print(f"engine ready in {record['load_ms']} ms", flush=True)

    try:
        if args.phase in ("all", "1"):
            rows = phase1(model, args.repeats)
            record["phase1"] = rows
            record["phase1_latency"] = summarise_latency(rows)
            print(f"\nphase 1  element decision on our scene trees ({args.repeats} repeats each)")
            for row in rows:
                print(f"  {row['scene']:<18} pick={row['pick']!r:<22} p={row['p']:.3f} "
                      f"err={row['err_px']} ms={row['ms_median']}")
        if args.phase in ("all", "3"):
            rows = phase3(model, args.repeats)
            record["phase3"] = rows
            print("\nphase 3  vision grounding on our scene pictures (native 1280x800)")
            for row in rows:
                print(f"  {row['scene']:<10} point={row['point']} err={row.get('err_px')} "
                      f"alt_err={row.get('err_px_vs_area_reading')} ms={row.get('ms_median')} "
                      f"raw={row.get('raw','')[:40]!r}")
        if args.phase in ("all", "2"):
            rows = phase2(model, args.repeats)
            record["phase2"] = rows
            print(f"\nphase 2  our three pre-registered tasks, headless FakeDriver")
            for row in rows:
                print(f"  {row['task']:<16} ok={row['ok']:<4} steps={row['steps_median']} "
                      f"wall={row['wall_ms_median']} ms")
    finally:
        record["prefills"] = model.prefills
        record["cached_prefills"] = model.cached_prefills
        model.close()

    record["elapsed_s"] = round(time.time() - started, 1)
    record["load_after"] = load()
    record["therm_after"] = therm()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, indent=2, ensure_ascii=False))
    print(f"\nwrote {out} in {record['elapsed_s']} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
