#!/usr/bin/env python3
"""Does a deterministic pruner close the relational gap the sweep found?

`results/free-model-sweep.json` recorded that no zero-cost vision model, at 256,
768 or 2048 visual tokens, clicked "the smaller of the two red buttons": 14
answers, 14 clicks, all on the same button. `harness/prune.py` turns that kind
of instruction into an element using only the boxes, roles and labels a tree
already reports, so this experiment asks three separate questions and reports
the answers it does not like as loudly as the ones it does:

  phase 1  coverage   a headless relational case set: resolved-correct,
                      resolved-wrong, unresolved -- and, for every case the
                      pruner refuses, whether refusing was the right call.
  phase 2  replay     the sweep's own 14 relational cells, decided with zero
                      model calls, compared against the sweep's label *and*
                      against where the models actually clicked.
  phase 3  live A/B   the same image protocol twice: model-only, and
                      pruner-gated (the model is called only when the pruner
                      cannot decide). Runs on one decidable scene, one
                      non-relational scene and one the pruner must refuse.

    python3 experiments/relational_pruner.py --budget-seconds 900
    python3 experiments/relational_pruner.py --only replay      # no network
    python3 experiments/relational_pruner.py --only coverage

Free models only, no GUI apps, no foreground: the pricing guard from the sweep
is reused, and a model priced above zero refuses to run.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness import prune  # noqa: E402
from harness.elements import Element  # noqa: E402

FRAMES = Path("/tmp/skydive-frames")
PIXELS_PER_TOKEN = 32
HIT_PX = 40.0
BUDGETS = (256, 768, 2048)

RED = "#e5484d"
GREY = "#c7ccd4"


# --------------------------------------------------------------------------- trees
def _red(role: str, x: int, y: int, w: int, h: int, label: str = "") -> Element:
    return Element(role, label, x, y, w, h, "scene", meta={"fill": RED})


def tree_scene_a() -> list[Element]:
    """experiments/make_frames.sh scene_a: one red button, nothing to compare."""
    return [_red("button", 1032, 92, 148, 48),
            Element("text", "skydive", 24, 18, 180, 20, "scene", meta={"fill": "#ffffff"}),
            Element("separator", "", 120, 300, 920, 18, "scene", meta={"fill": GREY}),
            Element("separator", "", 120, 380, 760, 18, "scene", meta={"fill": GREY})]


def tree_scene_d() -> list[Element]:
    """scene_d: the sweep's two-button case. 98x96 against 150x50."""
    return [_red("button", 198, 200, 98, 96),
            _red("button", 898, 598, 150, 50),
            Element("separator", "", 120, 383, 760, 14, "scene", meta={"fill": GREY})]


def tree_scene_e() -> list[Element]:
    """scene_e: the same question with an answer (90x40 against 180x64)."""
    return [_red("button", 300, 240, 90, 40),
            _red("button", 820, 520, 180, 64),
            Element("separator", "", 120, 383, 760, 14, "scene", meta={"fill": GREY})]


def tree_scene_f() -> list[Element]:
    """scene_f: three identical red buttons; "the red button" is under-specified."""
    return [_red("button", 400, 300, 120, 40),
            _red("button", 560, 300, 120, 40),
            _red("button", 720, 300, 120, 40)]


def tree_dialog() -> list[Element]:
    return [Element("button", "Save", 800, 40, 90, 32, "ax"),
            Element("button", "Cancel", 900, 40, 110, 32, "ax"),
            Element("button", "Delete", 1020, 40, 60, 32, "ax"),
            Element("field", "Search", 120, 40, 300, 28, "ax")]


def tree_pair() -> list[Element]:
    return [Element("button", "Save", 800, 40, 90, 32, "ax"),
            Element("button", "Cancel", 900, 40, 90, 32, "ax"),
            Element("field", "Search", 120, 40, 300, 28, "ax")]


def tree_pair_red() -> list[Element]:
    return [_red("button", 800, 40, 90, 32, "Save"), _red("button", 900, 40, 90, 32, "Cancel")]


def tree_toolbar() -> list[Element]:
    """Four buttons whose widest is not their longest-labelled."""
    return [Element("button", "OK", 100, 100, 50, 24, "ax"),
            Element("button", "Save and close", 160, 100, 140, 24, "ax"),
            Element("button", "Cancel", 310, 100, 90, 24, "ax"),
            Element("button", "Apply", 410, 100, 150, 24, "ax")]


def tree_form() -> list[Element]:
    """Three fields of different widths in one column, for "second smallest"."""
    return [Element("field", "Name", 100, 200, 240, 28, "ax"),
            Element("field", "Email", 100, 240, 200, 28, "ax"),
            Element("field", "Phone", 100, 280, 260, 28, "ax")]


def tree_tie() -> list[Element]:
    return [_red("button", 100, 100, 50, 50), _red("button", 300, 300, 50, 50)]


def tree_labelled() -> list[Element]:
    return [_red("button", 600, 500, 120, 40, "Approve"),
            _red("button", 760, 500, 120, 40, "Reject"),
            _red("button", 920, 500, 120, 40, "Delete")]


def check_scene_geometry() -> list[str]:
    """The trees above must be the boxes make_frames.sh actually draws.

    A tree that drifts from the frames would make every number below a
    measurement of the wrong picture, so the draw commands are re-read and
    compared with the trees instead of trusted.
    """
    script = (ROOT / "experiments" / "make_frames.sh").read_text()
    problems: list[str] = []

    def drawn(scene: str, expect: list[tuple[int, int, int, int]]) -> None:
        call = re.search(rf"^(gen\w*) {scene}\b([^\n]*)$", script, re.M)
        if not call:
            problems.append(f"{scene}: no generator call in make_frames.sh")
            return
        tail = [int(v) for v in re.findall(r"\d+", call.group(2))]
        # `gen` takes the box on its own call line; the scene_* helpers draw it
        # in the function body just above.
        # Each scene owns the text between the previous call and its own, so the
        # window cannot spill into a neighbouring scene's boxes.
        prev = [m.end() for m in re.finditer(rf"^(?:gen\w*) scene_\w+", script[:call.start()],
                                             re.M)]
        body = script[prev[-1] if prev else 0:call.start()]
        boxes = ([tuple(tail[-4:])] if len(tail) >= 4 else
                 [tuple(int(v) for v in b) for b in re.findall(
                     r"drawbox=x=(\d+):y=(\d+):w=(\d+):h=(\d+):color=0xe5484d", body)])
        if boxes != expect:
            problems.append(f"{scene}: frames draw {boxes}, the tree says {expect}")

    drawn("scene_a", [(1032, 92, 148, 48)])
    drawn("scene_d", [(198, 200, 98, 96), (898, 598, 150, 50)])
    drawn("scene_e", [(300, 240, 90, 40), (820, 520, 180, 64)])
    drawn("scene_f", [(400, 300, 120, 40), (560, 300, 120, 40), (720, 300, 120, 40)])
    return problems


# --------------------------------------------------------------------------- cases
def _centre(el: Element) -> tuple[int, int]:
    return el.cx, el.cy


def cases() -> list[dict]:
    """One row per relational question, with the answer a person would give.

    `expect=None` means the instruction genuinely does not say which one, so a
    correct pruner must refuse. That is a result, not a miss.
    """
    dialog, pair, toolbar, form = tree_dialog(), tree_pair(), tree_toolbar(), tree_form()
    le, ld, lf = tree_labelled(), tree_scene_d(), tree_scene_f()
    se = tree_scene_e()
    return [
        # comparatives
        {"id": "smaller-of-two", "tree": se, "ask": "Click the smaller of the two red buttons.",
         "expect": _centre(se[0]), "family": "comparative"},
        {"id": "larger-of-two", "tree": se, "ask": "Click the larger of the two red buttons.",
         "expect": _centre(se[1]), "family": "comparative"},
        {"id": "leftmost", "tree": lf, "ask": "Click the left button.",
         "expect": _centre(lf[0]), "family": "comparative"},
        {"id": "rightmost", "tree": lf, "ask": "Click the right-most button.",
         "expect": _centre(lf[2]), "family": "comparative"},
        {"id": "topmost", "tree": ld, "ask": "Click the top red button.",
         "expect": _centre(ld[0]), "family": "comparative"},
        {"id": "bottommost", "tree": ld, "ask": "Click the bottom red button.",
         "expect": _centre(ld[1]), "family": "comparative"},
        {"id": "nearest-cursor", "tree": se, "ask": "Click the red button nearest the cursor.",
         "expect": _centre(se[1]), "pointer": (1000, 600), "family": "comparative"},
        {"id": "nearest-named", "tree": dialog, "ask": "Click the button nearest the Search field.",
         "expect": _centre(dialog[0]), "family": "comparative"},
        # superlatives over a shared attribute
        {"id": "smallest-role", "tree": dialog, "ask": "Click the smallest button.",
         "expect": _centre(dialog[2]), "family": "superlative"},
        {"id": "widest", "tree": toolbar, "ask": "Click the widest button.",
         "expect": _centre(toolbar[3]), "family": "superlative"},
        {"id": "longest-label", "tree": toolbar, "ask": "Click the button with the longest label.",
         "expect": _centre(toolbar[1]), "family": "superlative"},
        {"id": "second-smallest", "tree": form, "ask": "Click the second smallest field.",
         "expect": _centre(form[0]), "family": "superlative+counting"},
        # negation
        {"id": "not-cancel", "tree": pair, "ask": "Click the button that is not Cancel.",
         "expect": _centre(pair[0]), "family": "negation"},
        {"id": "not-smaller", "tree": se, "ask": "Click the red button that is not the smaller one.",
         "expect": _centre(se[1]), "family": "negation"},
        {"id": "any-but-approve", "tree": le, "ask": "Click any button except Approve.",
         "expect": None, "family": "negation"},
        {"id": "not-the-red-one", "tree": pair, "ask": "Click the button that is not the red one.",
         "expect": None, "family": "negation"},
        # counting
        {"id": "third", "tree": lf, "ask": "Click the third button.",
         "expect": _centre(lf[2]), "family": "counting"},
        {"id": "second-from-left", "tree": lf, "ask": "Click the second button from the left.",
         "expect": _centre(lf[1]), "family": "counting"},
        {"id": "last", "tree": toolbar, "ask": "Click the last button.",
         "expect": _centre(toolbar[3]), "family": "counting"},
        # under-specified on purpose: these must be refused
        {"id": "bare-red-two", "tree": se, "ask": "Click the red button.",
         "expect": None, "family": "under-specified"},
        {"id": "bare-red-three", "tree": lf, "ask": "Click the red button.",
         "expect": None, "family": "under-specified"},
        {"id": "tie", "tree": tree_tie(), "ask": "Click the smaller red button.",
         "expect": None, "family": "under-specified"},
        {"id": "no-such-thing", "tree": se, "ask": "Click the blue button.",
         "expect": None, "family": "under-specified"},
        {"id": "single-red", "tree": tree_scene_a(), "ask": "Click the red button.",
         "expect": (1106, 116), "family": "single"},
    ]


def coverage() -> dict:
    rows = []
    for case in cases():
        pruned = prune.rank(case["ask"], case["tree"], pointer=case.get("pointer"))
        got = None if pruned.target is None else _centre(pruned.target)
        if case["expect"] is None:
            verdict = "refused-correctly" if not pruned.resolved else "resolved-wrong"
        elif got == case["expect"]:
            verdict = "resolved-correct"
        elif got is None:
            verdict = "missed"
        else:
            verdict = "resolved-wrong"
        rows.append({"id": case["id"], "family": case["family"], "ask": case["ask"],
                     "expect": case["expect"], "got": list(got) if got else None,
                     "verdict": verdict, "confidence": pruned.confidence,
                     "reason": pruned.reason, "notes": pruned.query.notes})
    counts = {}
    for row in rows:
        counts[row["verdict"]] = counts.get(row["verdict"], 0) + 1
    return {"rows": rows, "counts": counts, "n": len(rows)}


# --------------------------------------------------------------------------- replay
def replay(path: Path = ROOT / "results" / "free-model-sweep.json") -> dict:
    """The sweep's own relational cells, decided by the pruner and never a model."""
    data = json.loads(path.read_text())
    cells = [r for r in data["grounding"]
             if r.get("scene") == "scene_d" and r.get("err_px") is not None]
    tree = tree_scene_d()
    pruned = prune.rank("Click the smaller of the two red buttons.", tree)
    got = _centre(pruned.target) if pruned.target else None
    rows = []
    for cell in cells:
        # The sweep measured clicks in *scaled* picture pixels; both reference
        # points have to be scaled the same way or the comparison is noise.
        scale = cell["scale"]
        click = tuple(cell["click"])
        label = tuple(v * scale for v in cell["truth"])
        mine = tuple(v * scale for v in got) if got else None
        rows.append({"model": cell["model"], "budget": cell["budget"],
                     "scale": scale, "click": list(click),
                     "sweep_label": [round(v, 1) for v in label],
                     "pruner": None if mine is None else [round(v, 1) for v in mine],
                     "err_vs_sweep_label": round(math.dist(click, label), 1),
                     "err_vs_pruner": round(math.dist(click, mine), 1) if mine else None})
    return {"pruner": {"target": list(got) if got else None,
                       "confidence": pruned.confidence, "reason": pruned.reason,
                       "notes": pruned.query.notes},
            "sweep_label": list(_centre(tree_scene_d()[0])), "cells": rows,
            "n": len(rows),
            "agree_with_sweep_label": sum(1 for r in rows
                                          if r["err_vs_sweep_label"] <= HIT_PX),
            "agree_with_pruner": sum(1 for r in rows if r["err_vs_pruner"] is not None
                                     and r["err_vs_pruner"] <= HIT_PX)}


# --------------------------------------------------------------------------- live
LIVE_SCENES = {
    # a control: one target, no relation -- both arms should be right
    "scene_a": {"ask": "Click the red button.", "tree": tree_scene_a(),
                "truth": (1106, 116), "relational": False},
    # area comparative with a decidable answer
    "scene_e": {"ask": "Click the smaller of the two red buttons.", "tree": tree_scene_e(),
                "truth": (345, 260), "relational": True},
    # positional counting: the relation vision models are worst at, and this one
    # has an answer nobody can argue with -- the middle of three identical boxes
    "scene_f": {"ask": "Click the second red button from the left.", "tree": tree_scene_f(),
                "truth": (620, 320), "relational": True},
    # under-specified on purpose: the gate must ask the model here, or it is not
    # a gate, it is a refusal to try
    "scene_g": {"ask": "Click the red button.", "tree": tree_scene_f(),
                "truth": None, "relational": False},
}
LIVE_MODELS = ("group/test",
               "opencode-zen-free/deepseek-v4.1-flash-free",
               "opencode-zen-free/subq-savant-1.4-free",
               "opencode-zen-free/mimo-v2.6-flash-free",
               "opencode-zen-free/hy4-flash-free")


def scale_for(budget: int, w: int = 1280, h: int = 800) -> float:
    return min(1.0, math.sqrt(budget / (math.ceil(w / PIXELS_PER_TOKEN)
                                        * math.ceil(h / PIXELS_PER_TOKEN))))


def ensure_frame(scene: str) -> Path:
    """scene_g is scene_f with a vaguer question, so it reuses that picture."""
    png = FRAMES / f"{'scene_f' if scene == 'scene_g' else scene}.png"
    if not png.exists():
        subprocess.run(["sh", str(ROOT / "experiments" / "make_frames.sh")],
                       check=True, capture_output=True)
    return png


def render(scene: str, budget: int) -> tuple[Path, float]:
    scale = scale_for(budget)
    out = FRAMES / f"{scene}_{budget}.jpg"
    if not out.exists():
        src = ensure_frame("scene_f" if scene == "scene_g" else scene)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src),
                        "-vf", f"scale={round(1280 * scale)}:-2", "-q:v", "4", str(out)],
                       check=True, capture_output=True)
    return out, scale


def paced_ask(client, model: str, messages: list[dict], pause: float,
              tries: int = 6) -> dict:
    """One call, paced, with a real backoff for the gateway's 429.

    The first live run of this experiment lost 51 of 75 cells to HTTP 429 and
    looked like "free models cannot ground anything". That is the measurement
    failing, not the models: every rate-limited cell was recorded as no answer.
    So the gateway's limit is waited out here and the wait is reported.
    """
    last: dict = {}
    for attempt in range(tries):
        last = client.chat(model, messages, max_tokens=2500)
        if "text" in last:
            return last
        if "429" in str(last.get("error", "")) or "Too Many Requests" in str(last.get("error", "")):
            time.sleep(min(60.0, pause + 4.0 * (attempt + 1)))
            continue
        return last
    return last


def live(client, models, budget_seconds: float, pause: float = 3.0) -> dict:
    """Model-only against pruner-gated, same frames, same prompt, same judge."""
    from experiments.free_models_sweep import GROUND_PROMPT, SYSTEM, parse_click

    rows = []
    for model in models:
        for budget in BUDGETS:
            for scene, spec in LIVE_SCENES.items():
                if client.remaining() <= 10:
                    rows.append({"model": model, "budget": budget, "scene": scene,
                                 "skipped": True})
                    continue
                path, scale = render(scene, budget)
                b64 = base64.b64encode(path.read_bytes()).decode()

                def ask() -> dict:
                    r = paced_ask(client, model, [
                        {"role": "system", "content": SYSTEM},
                        {"role": "user", "content": [
                            {"type": "text", "text": GROUND_PROMPT.format(ask=spec["ask"])},
                            {"type": "image_url",
                             "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}]}], pause)
                    click = parse_click(r.get("text", "")) if "text" in r else None
                    return {"click": click, "issue": r.get("error") or
                            (None if click else f"no point in {r.get('text', '')[:40]!r}")}

                truth = (None if spec["truth"] is None
                         else (spec["truth"][0] * scale, spec["truth"][1] * scale))

                # arm 1: what the sweep measured -- the model decides alone
                solo = ask()
                pruned = prune.rank(spec["ask"], spec["tree"])
                # arm 2: the pruner decides when it can, the model only otherwise
                if pruned.resolved:
                    gated = {"click": (pruned.target.cx * scale, pruned.target.cy * scale),
                             "planned_by": f"pruner ({pruned.confidence})", "issue": None}
                    calls = 0
                else:
                    gated = ask()
                    gated["planned_by"] = "model (pruner unresolved)"
                    calls = 1

                def err(click):
                    if click is None or truth is None:
                        return None
                    return round(math.dist(click, truth), 1)

                solo_err, gated_err = err(solo["click"]), err(gated["click"])

                def inside(click) -> bool | None:
                    if click is None:
                        return None
                    return any(e.contains(click[0] / scale, click[1] / scale)
                               for e in spec["tree"])

                rows.append({
                    "model": model, "budget": budget, "scene": scene, "scale": round(scale, 3),
                    "ask": spec["ask"], "relational": spec["relational"],
                    "truth": None if truth is None else [round(v, 1) for v in truth],
                    "pruner": ("resolved " + pruned.confidence) if pruned.resolved
                    else "unresolved",
                    "solo_click": solo["click"], "solo_err": solo_err,
                    "solo_ok": solo_err is not None and solo_err <= HIT_PX,
                    "solo_issue": solo["issue"],
                    "gated_click": list(gated["click"]) if gated["click"] else None,
                    "gated_err": gated_err,
                    "gated_ok": gated_err is not None and gated_err <= HIT_PX,
                    "gated_by": gated["planned_by"], "gated_calls": calls,
                    "solo_in_a_box": inside(solo["click"]),
                    "gated_in_a_box": inside(gated["click"])})
                time.sleep(pause)
                print("  " + json.dumps({k: rows[-1][k] for k in
                      ("model", "budget", "scene", "pruner", "solo_err", "gated_err",
                       "gated_by", "gated_calls")}, ensure_ascii=False), flush=True)
    return {"rows": rows, "summary": live_summary(rows)}


def live_summary(rows: list[dict]) -> list[dict]:
    out = []
    for scene in LIVE_SCENES:
        for arm in ("solo", "gated"):
            cells = [r for r in rows if r.get("scene") == scene and not r.get("skipped")]
            hits = sum(1 for r in cells if r.get(f"{arm}_ok"))
            answered = [r for r in cells if r.get(f"{arm}_err") is not None]
            wrong = sum(1 for r in answered if not r[f"{arm}_ok"])
            out.append({"scene": scene, "arm": arm, "n": len(cells),
                        "hits": hits if LIVE_SCENES[scene]["truth"] else "-",
                        "wrong": wrong if LIVE_SCENES[scene]["truth"] else "-",
                        "no_click": sum(1 for r in cells if r.get(f"{arm}_err") is None),
                        "in_a_box": (sum(1 for r in cells if r.get(f"{arm}_in_a_box"))
                                     if not LIVE_SCENES[scene]["truth"] else ""),
                        "median_err_px": (sorted(r[f"{arm}_err"] for r in answered)
                                          [len(answered) // 2] if answered else None),
                        "model_calls": sum(r.get("gated_calls", 0) for r in cells)
                        if arm == "gated" else len(cells)})
    return out


# --------------------------------------------------------------------------- report
def table_md(rows: list[dict], columns: list[tuple[str, str]]) -> str:
    head = "| " + " | ".join(label for label, _ in columns) + " |"
    rule = "| " + " | ".join("---" if i == 0 else "---:" for i in range(len(columns))) + " |"
    body = ["| " + " | ".join("" if r.get(key) is None else str(r.get(key))
                             for key, _ in columns) + " |" for r in rows]
    return "\n".join([head, rule] + body)


def therm() -> str:
    try:
        out = subprocess.run(["pmset", "-g", "therm"], capture_output=True,
                             text=True, timeout=10).stdout
    except Exception as exc:  # noqa: BLE001
        return f"unreadable: {exc}"
    hot = "no thermal warning" not in out.lower()
    return f"therm={'WARN' if hot else 'ok'}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only", default="all", choices=["all", "coverage", "replay", "live"])
    ap.add_argument("--budget-seconds", type=float, default=900.0)
    ap.add_argument("--base-url", default="http://127.0.0.1:3425/v1")
    ap.add_argument("--models", default="", help="comma-separated free model ids")
    ap.add_argument("--pause", type=float, default=3.0,
                    help="seconds between live calls; the gateway 429s without it")
    ap.add_argument("--out", default="results/relational-pruner.json")
    args = ap.parse_args()

    problems = check_scene_geometry()
    if problems:
        print("the trees disagree with the frames:\n  " + "\n  ".join(problems),
              file=sys.stderr)
        return 2

    payload: dict = {"meta": {"started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                              "thermal_at_start": therm(),
                              "base_url": args.base_url}}

    cov = coverage()
    payload["coverage"] = cov
    print(f"\nphase 1  relational case set, headless ({cov['n']} cases)")
    print(table_md([{**r, "expect": r["expect"], "got": r["got"]} for r in cov["rows"]],
                   [("id", "case"), ("family", "family"), ("ask", "instruction"),
                    ("expect", "expected"), ("got", "pruner"), ("verdict", "verdict"),
                    ("confidence", "confidence")]))
    print("  " + ", ".join(f"{k}={v}" for k, v in sorted(cov["counts"].items())))

    rep = replay()
    payload["replay"] = rep
    print(f"\nphase 2  the sweep's {rep['n']} relational cells, decided with no model")
    print(f"  pruner -> {rep['pruner']['target']} ({rep['pruner']['confidence']}): "
          f"{rep['pruner']['reason']}")
    for note in rep["pruner"]["notes"]:
        print(f"  note: {note}")
    print(f"  sweep label {rep['sweep_label']}: "
          f"{rep['agree_with_sweep_label']}/{rep['n']} model clicks agreed with it, "
          f"{rep['agree_with_pruner']}/{rep['n']} agreed with the pruner")

    if args.only in ("all", "live"):
        from experiments.free_models_sweep import Client
        models = tuple(args.models.split(",")) if args.models else LIVE_MODELS
        client = Client(args.base_url, args.budget_seconds)
        catalogue = client.models()
        paid = [m for m in models
                if any(isinstance(v, (int, float)) and float(v) > 0
                       for v in (catalogue.get(m, {}).get("pricing") or {}).values())]
        if paid:
            print(f"refusing to run: priced above zero: {paid}", file=sys.stderr)
            return 2
        print(f"\nphase 3  live A/B, {len(models)} free models x {len(BUDGETS)} budgets x "
              f"{len(LIVE_SCENES)} scenes ({therm()})")
        payload["live"] = live(client, models, args.budget_seconds, args.pause)
        payload["meta"]["calls"] = client.calls
        print("\n  model alone vs pruner-gated")
        print(table_md(payload["live"]["summary"],
                       [("scene", "scene"), ("arm", "arm"), ("n", "n"), ("hits", "hits"),
                        ("wrong", "wrong"), ("no_click", "no click"),
                        ("in_a_box", "answered in a box"), ("median_err_px", "median px"),
                        ("model_calls", "model calls")]))

    payload["meta"]["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    payload["meta"]["thermal_at_end"] = therm()
    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=1))
    print(f"\nwrote {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
