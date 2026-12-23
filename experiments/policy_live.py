#!/usr/bin/env python3
"""The frozen live arms: same pinned steps, six fixed combinations, one pass.

Nothing in this file is chosen during a run. The step script is
`experiments/policy_steps.py`, the truths are pins built from the tree
(`results/policy-pins.json`), and every arm is a row of `ARMS` written before
the first session. A step whose pin will not re-verify is *excluded* and said
so in the log -- it is never scored as a miss, and the run is never repeated to
turn it into one.

Execution shape is an axis, not an implementation detail:

    reactive            read the tree, decide, act, verify -- per step
    plan-once           read each surface once, decide the whole task against
                        that snapshot, then execute with a cheap attribute
                        check per transition and no further observation
    plan-once-replan    same, but a failed check buys one observation and one
                        re-decide for that step only

The check is deliberately cheap: attributes of the pinned element and its
role-siblings, read through their handles (single-digit ms), not a full tree
walk. That is what makes a state machine affordable on this machine, where a
Finder tree read costs 0.9-1.9 s.

    python3 experiments/policy_live.py --arms reactive-pruner,reactive-hybrid \\
        --min-idle 0 --budget 120
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from experiments.policy_steps import STEPS  # noqa: E402
from harness import candidates as cand_mod  # noqa: E402
from harness.driver import ForegroundBusy, Unsupported  # noqa: E402
from harness.driver_macos import MacDriver  # noqa: E402
from harness.elements import Element  # noqa: E402
from harness.pins import Pin, resolve, scan  # noqa: E402
from harness.prune import rank  # noqa: E402

TREES = ROOT / "results/policy-trees.json"
PINS = ROOT / "results/policy-pins.json"
OUT = ROOT / "results/policy-live.json"
MODEL = Path.home() / ".capy/work/skyfall-eval/models/gemma-4-E2B-skyfall_coreai_4k.litertlm"
CACHE = Path.home() / ".capy/work/skyfall-eval/litert-cache"

# Frozen before the first session, chosen from the snapshot matrix: the three
# that were already known (pruner alone, model alone on the old window, hybrid
# on the old window), the two that won the matrix, and the state machine.
ARMS = [
    {"id": "reactive-pruner", "shape": "reactive", "split": "rules", "scope": "focus"},
    {"id": "reactive-model-focus", "shape": "reactive", "split": "model", "scope": "focus"},
    {"id": "reactive-model-visible", "shape": "reactive", "split": "model",
     "scope": "visible"},
    {"id": "reactive-hybrid-blocked", "shape": "reactive", "split": "hybrid",
     "scope": "blocked"},
    {"id": "plan-once", "shape": "plan-once", "split": "hybrid", "scope": "visible"},
    {"id": "plan-once-replan", "shape": "plan-once-replan", "split": "hybrid",
     "scope": "visible"},
]

# Roles a person can land on; labels that must never be pressed by a sweep.
ACTABLE = frozenset({"button", "radio", "checkbox", "menubutton", "field", "editor",
                     "image", "text", "list", "row", "cell", "tab"})
REFUSE = ("eject", "trash", "delete", "quit", "close", "save", "discard", "empty",
          "remove", "shut down", "restart", "log out", "erase", "format", "install")


def handle_at(ax, app: str, window_title: str, path: tuple[int, ...]):
    from harness.pins import window as find_window
    pid = ax.pid_named(app)
    if pid is None:
        return None
    node, _name = find_window(ax, ax.app(pid), window_title)
    for index in path:
        kids = ax.children(node)
        if index >= len(kids):
            return None
        node = kids[index]
    return node


def attrs(ax, handle) -> dict:
    out = {}
    for name in ("AXValue", "AXFocused", "AXSelected", "AXEnabled", "AXTitle"):
        try:
            out[name] = ax.attr(handle, name)
        except Exception:
            out[name] = None
    return {k: (v if isinstance(v, (str, int, float, bool, type(None))) else str(v))
            for k, v in out.items()}


class Now:
    """A cheap view of one element's state: what a transition check reads."""

    def __init__(self, driver: MacDriver, pin: Pin, path: tuple[int, ...] | None = None):
        self.ax = driver.ax
        self.handle = handle_at(self.ax, pin.app, pin.window, path or pin.path)
        self.attrs = attrs(self.ax, self.handle) if self.handle else {}
        self.siblings = []
        if self.handle and pin.role in ("radio", "checkbox"):
            parent = None
            # walk to the parent by re-walking the path minus the last index
            parent = handle_at(self.ax, pin.app, pin.window, (path or pin.path)[:-1])
            if parent:
                for kid in self.ax.children(parent):
                    try:
                        self.siblings.append(attrs(self.ax, kid))
                    except Exception:
                        pass

    def changed_since(self, before: "Now") -> tuple[bool, str]:
        if not self.handle or not before.handle:
            return False, "no handle to read back"
        if self.attrs != before.attrs:
            return True, f"attrs changed: {before.attrs} -> {self.attrs}"
        if self.siblings and self.siblings != before.siblings:
            return True, "sibling attributes changed (radio/checkbox group)"
        return False, "no attribute changed"


def to_element(pin: Pin, handle) -> Element:
    return Element(pin.role, pin.label if not pin.ignore_label else "editor",
                   pin.x, pin.y, pin.w, pin.h, "ax", 1.0,
                   {"handle": handle, "app": pin.app, "path": pin.path} if handle else
                   {"app": pin.app, "path": pin.path})


def actable(node) -> tuple[bool, str]:
    if node.role not in ACTABLE:
        return False, f"role {node.role!r} is not one this session lands on"
    low = (node.label or "").lower()
    for word in REFUSE:
        if word in low:
            return False, f"label {node.label!r} matches the do-not-touch list ({word})"
    return True, ""


# --------------------------------------------------------------- deciding


def decide(model, arm: dict, query: str, candidates, pruner_scores) -> dict:
    """One decision by the arm's rules. Returns the picked node's path, if any."""
    started = time.perf_counter()
    calls = 0
    detail: dict = {}
    picked = None
    by = "none"

    def pruner():
        pruned = rank(query, cand_mod.as_elements(candidates.nodes))
        detail["pruner"] = {"why": pruned.reason, "confidence": pruned.confidence,
                            "narrowed": sum(1 for c in pruned.candidates if c.score > 0)}
        if pruned.resolved and pruned.confidence == "certain" and pruned.target is not None:
            path = (pruned.target.meta or {}).get("path")
            return next((n for n in candidates.nodes if n.path == path), None)
        return None

    def model_pick(pool):
        nonlocal calls
        calls += 1
        if arm["scope"] == "blocked":
            decision = model.decide_blocks(query, cand_mod.as_elements(pool.nodes))
            detail["model"] = {"p": round(decision.p, 4), "calls": decision.calls,
                               "shown": len(pool), "margin": decision.margin}
        else:
            shown = pool.truncate(51)
            decision = model.decide(query, cand_mod.as_elements(shown.nodes))
            detail["model"] = {"p": round(decision.p, 4), "shown": len(shown),
                               "margin": decision.margin}
            pool = shown
        if decision.index is None:
            return None
        return pool.nodes[decision.index]

    if arm["split"] == "rules":
        picked, by = pruner(), "pruner"
    elif arm["split"] == "model":
        picked, by = model_pick(candidates), "model"
    elif arm["split"] == "hybrid":
        picked = pruner()
        if picked is not None:
            by = "pruner"
        else:
            narrowed = cand_mod.select(candidates.nodes, [], "narrowed", query,
                                       pruner_scores=pruner_scores)
            picked, by = model_pick(narrowed), "model"
    if picked is not None and by == "pruner" and arm["split"] == "rules":
        pass
    ms = (time.perf_counter() - started) * 1000
    return {"node": picked, "by": by if picked is not None else "none",
            "ms": round(ms, 1), "calls": calls, "detail": detail}


def pruner_scores_for(query: str, nodes) -> dict:
    pruned = rank(query, cand_mod.as_elements(nodes))
    return {(c.element.meta or {}).get("path", ()): c.score for c in pruned.candidates}


# ------------------------------------------------------------------- arms


def observe(driver: MacDriver, app: str, title: str) -> tuple[list, float]:
    started = time.perf_counter()
    nodes, _name = scan(driver.ax, app, title)
    return nodes, (time.perf_counter() - started) * 1000


def run_step(driver: MacDriver, model, arm: dict, step: dict, pin: Pin,
             tree: dict, window_frames: dict, screen) -> dict:
    """One step under one arm, with its check measured separately from its action."""
    row: dict = {"step": step["id"], "family": step["family"], "app": pin.app,
                 "shape": arm["shape"], "arm": arm["id"]}
    fresh = []
    if arm["shape"] == "reactive":
        started = time.perf_counter()
        nodes, read_ms = observe(driver, pin.app, pin.window)
        row["observe_ms"] = round(read_ms, 1)
        fresh = nodes
        check = resolve(pin, nodes)
        if not check["ok"]:
            row.update(excluded=True, note=check["why"])
            return row
        truth = check["node"]
        scores = pruner_scores_for(step["ask"], nodes)
        candidates = cand_mod.select(nodes, nodes, arm["scope"], step["ask"],
                                     window=window_frames.get(pin.window), screen=screen,
                                     pruner_scores=scores)
        choice = decide(model, arm, step["ask"], candidates, scores)
        row["decision"] = {k: choice[k] for k in ("by", "ms", "calls", "detail")}
        row["decision"]["available"] = len(candidates)
        if choice["node"] is None:
            row.update(landed=False, note="declined: nothing was sent")
            return row
        chosen, err = choice["node"], None
        row["correct"] = chosen.path == truth.path
        if not row["correct"]:
            err = round(((chosen.cx - truth.cx) ** 2 + (chosen.cy - truth.cy) ** 2) ** 0.5, 1)
            row["err_px"] = err
    else:
        chosen = step["_plan"]      # decided at plan time from the frozen tree
        row["decision"] = step["_plan_detail"]
        row["correct"] = chosen.path == pin.path
        if not row["correct"]:
            row["err_px"] = round(((chosen.cx - pin.cx) ** 2
                                   + (chosen.cy - pin.cy) ** 2) ** 0.5, 1)
    allowed, why = actable(chosen)
    if not allowed:
        row.update(landed=False, note=f"not acted: {why}")
        return row

    handle = handle_at(driver.ax, pin.app, pin.window, chosen.path)
    element = Element(chosen.role, chosen.label, chosen.x, chosen.y, chosen.w, chosen.h,
                      "ax", 1.0, {"handle": handle, "app": pin.app, "path": chosen.path})
    before = Now(driver, pin, chosen.path)
    started = time.perf_counter()
    try:
        if step["verb"] == "click":
            receipt = driver.act("click", element)
            row["receipt"] = receipt
            if pin.app in ("TextEdit", "Finder"):
                try:
                    driver.act("key", None, "escape")
                except (ForegroundBusy, Unsupported):
                    pass
        elif step["verb"] == "focus":
            receipt = driver.act("focus", element)
            row["receipt"] = receipt
        else:
            driver.act("focus", element)
            receipt = driver.act("type", None, step["text"])
            row["receipt"] = receipt
            back = driver.verify_typed(element, step["text"])
            row["seen"] = back["seen"]
            row["typed_ok"] = bool(back["ok"])
    except (ForegroundBusy, Unsupported) as exc:
        row.update(landed=False, note=f"{type(exc).__name__}: {exc}")
        return row
    row["act_ms"] = round((time.perf_counter() - started) * 1000, 1)

    check_started = time.perf_counter()
    after = Now(driver, pin, chosen.path)
    changed, why = after.changed_since(before)
    if step["verb"] == "focus" and handle is not None:
        focus = driver.verify_focus(element)
        changed = changed or bool(focus["ok"])
        why = focus["why"]
    if step["verb"] == "type":
        changed = bool(row.get("typed_ok"))
        why = f"read back {row.get('seen')!r}"
    row["check"] = {"ok": changed, "why": why}
    row["check_ms"] = round((time.perf_counter() - check_started) * 1000, 1)
    row["landed"] = bool(row["correct"]) and bool(changed)
    if not row["landed"]:
        row["note"] = ("wrong element" if not row["correct"] else f"no transition: {why}")
    return row


def plan(driver: MacDriver, model, arm: dict, steps: list[dict], pins: dict,
         window_frames: dict, screen) -> dict:
    """One observation per surface, every decision taken against it."""
    trees, observe_ms, plan_ms, calls = {}, {}, 0.0, 0
    for step in steps:
        pin = pins[step["id"]]
        if pin.window not in trees:
            nodes, read_ms = observe(driver, pin.app, pin.window)
            trees[pin.window] = nodes
            observe_ms[pin.window] = round(read_ms, 1)
        nodes = trees[pin.window]
        check = resolve(pin, nodes)
        step["_pin_ok"] = check["ok"]
        if not check["ok"]:
            step["_plan"] = None
            step["_plan_detail"] = {"excluded": check["why"]}
            continue
        scores = pruner_scores_for(step["ask"], nodes)
        candidates = cand_mod.select(nodes, nodes, arm["scope"], step["ask"],
                                     window=window_frames.get(pin.window), screen=screen,
                                     pruner_scores=scores)
        choice = decide(model, arm, step["ask"], candidates, scores)
        step["_plan"] = choice["node"]
        step["_plan_detail"] = {"by": choice["by"], "ms": choice["ms"],
                                "calls": choice["calls"], "detail": choice["detail"],
                                "available": len(candidates)}
        plan_ms += choice["ms"]
        calls += choice["calls"]
    return {"observe_ms": observe_ms, "decide_ms": round(plan_ms, 1), "calls": calls,
            "trees": {k: len(v) for k, v in trees.items()}}


def run_arm(driver: MacDriver, model, arm: dict, pins: dict, window_frames: dict,
            screen, *, budget: float, dry_run: bool = False) -> dict:
    record: dict = {"arm": arm["id"], "shape": arm["shape"], "split": arm["split"],
                    "scope": arm["scope"], "steps": [], "aborted": None}
    tasks = [dict(s) for s in STEPS]
    started = time.perf_counter()
    try:
        return _run_arm(driver, model, arm, tasks, pins, window_frames, screen,
                        budget=budget, dry_run=dry_run, record=record)
    except LookupError as exc:
        # A locked console hides every window from AX, so the read fails before
        # anything can be decided. That is an environment fact, recorded as such.
        record["aborted"] = f"LookupError: {exc}"
        record["summary"] = summarise(record["steps"])
        record["wall_s"] = round(time.perf_counter() - started, 2)
        return record


def _run_arm(driver, model, arm, tasks, pins, window_frames, screen, *, budget,
             dry_run, record) -> dict:
    started = time.perf_counter()
    if dry_run:
        # Decisions only: the same arms, the same pins, nothing sent. This is how
        # the plumbing gets checked on a locked console before a live pass.
        for step in tasks:
            pin = pins[step["id"]]
            nodes, read_ms = observe(driver, pin.app, pin.window)
            check = resolve(pin, nodes)
            if not check["ok"]:
                record["steps"].append({"step": step["id"], "excluded": True,
                                        "note": check["why"], "shape": arm["shape"]})
                continue
            scores = pruner_scores_for(step["ask"], nodes)
            cands = cand_mod.select(nodes, nodes, arm["scope"], step["ask"],
                                    window=window_frames.get(pin.window), screen=screen,
                                    pruner_scores=scores)
            choice = decide(model, arm, step["ask"], cands, scores)
            chosen = choice["node"]
            record["steps"].append({
                "step": step["id"], "shape": arm["shape"], "observe_ms": round(read_ms, 1),
                "decision": {k: choice[k] for k in ("by", "ms", "calls", "detail")},
                "correct": bool(chosen) and chosen.path == pin.path,
                "landed": bool(chosen) and chosen.path == pin.path,
                "note": "dry run: decided, not sent"})
        record["summary"] = summarise(record["steps"])
        record["wall_s"] = round(time.perf_counter() - started, 2)
        return record
    try:
        with driver.foreground(budget=budget) as info:
            record["session"] = info
            if arm["shape"] != "reactive":
                record["plan"] = plan(driver, model, arm, tasks, pins, window_frames, screen)
            for step in tasks:
                front = driver.frontmost()
                if step["app"].lower() not in front.lower():
                    driver.activate(step["app"])
                    time.sleep(0.25)
                if arm["shape"] != "reactive" and not step.get("_pin_ok", False):
                    record["steps"].append({"step": step["id"], "excluded": True,
                                            "note": step["_plan_detail"].get("excluded"),
                                            "shape": arm["shape"]})
                    continue
                if arm["shape"] != "reactive" and step.get("_plan") is None:
                    record["steps"].append({"step": step["id"], "landed": False,
                                            "note": "declined at plan time",
                                            "shape": arm["shape"]})
                    continue
                row = run_step(driver, model, arm, step, pins[step["id"]], None,
                               window_frames, screen)
                record["steps"].append(row)
                if row.get("check", {}).get("ok") is False and arm["shape"] == "plan-once-replan":
                    # one observation and one re-decide for this step only
                    replan = dict(row)
                    replan["replan"] = True
                    reconsidered = run_step(driver, model, dict(arm, shape="reactive"),
                                            step, pins[step["id"]], None, window_frames, screen)
                    replan["replan_result"] = {k: reconsidered.get(k) for k in
                                              ("by", "landed", "note", "decision")}
                    record["steps"][-1] = replan
    except (ForegroundBusy, Unsupported) as exc:
        record["aborted"] = f"{type(exc).__name__}: {exc}"
    finally:
        record["frontmost_after"] = driver.frontmost()
        record["wall_s"] = round(time.perf_counter() - started, 2)
        record["foreground_s"] = round(driver.last_foreground_seconds, 2)
        record["summary"] = summarise(record["steps"])
    return record


def summarise(rows: list[dict]) -> dict:
    live = [r for r in rows if not r.get("excluded")]
    ms = sorted(r["decision"]["ms"] for r in live if r.get("decision"))
    def pct(values, q):
        if not values:
            return 0.0
        return round(values[min(len(values) - 1, int(round(q * (len(values) - 1))))], 1)
    return {"n": len(live), "excluded": sum(1 for r in rows if r.get("excluded")),
            "landed": sum(1 for r in live if r.get("landed")),
            "grounded": sum(1 for r in live if r.get("correct")),
            "decision_ms_p50": pct(ms, 0.5), "decision_ms_p95": pct(ms, 0.95),
            "observe_ms": sum(r.get("observe_ms", 0) for r in live),
            "check_ms": round(sum(r.get("check_ms", 0) for r in live), 1),
            "calls": sum((r.get("decision") or {}).get("calls", 0) for r in live),
            "checks_ok": sum(1 for r in live if (r.get("check") or {}).get("ok"))}


def recapture(driver: MacDriver, payload: dict) -> dict:
    """One screenshot per window, taken while that window is the raised one.

    `screencapture -l` on a window that is not really on screen returns a stale
    thumbnail (156 px wide for a 627-point window), and a vision arm scored
    against a thumbnail is measuring the capture, not the model.
    """
    out = {}
    for title, entry in payload["surfaces"].items():
        driver.activate(entry["app"])
        time.sleep(0.6)
        pid = driver.ax.pid_named(entry["app"])
        ids = [w for w in driver.ax.window_list()
               if w["pid"] == pid and w["layer"] == 0
               and (entry["title"] or "") in (w["title"] or "")]
        if not ids:
            out[title] = "no window id"
            continue
        path = ROOT / entry["shot"] if entry.get("shot") else \
            ROOT / f"results/snapshots/{title.replace(' ', '_')}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        driver.capture(path, window=ids[0]["id"])
        width = int.from_bytes(path.read_bytes()[16:20], "big")
        height = int.from_bytes(path.read_bytes()[20:24], "big")
        frame = entry["frame"]
        entry["shot"] = str(path.relative_to(ROOT))
        out[title] = {"px": [width, height], "frame": frame,
                      "scale": round(width / max(frame[2], 1), 3)}
    TREES.write_text(json.dumps(payload, indent=1, ensure_ascii=False))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", default="reactive-pruner,reactive-hybrid,blocked-hybrid,plan-once")
    ap.add_argument("--min-idle", type=float, default=120.0)
    ap.add_argument("--budget", type=float, default=150.0)
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--dry-run", action="store_true",
                    help="decide against a fresh read, send nothing (needs no gate)")
    ap.add_argument("--recapture", action="store_true",
                    help="inside a session, retake each window's screenshot")
    args = ap.parse_args()

    payload = json.loads(TREES.read_text())
    pins_raw = json.loads(PINS.read_text())
    pins = {k: Pin.from_dict(v) for k, v in pins_raw["steps"].items()}
    window_frames = {t: tuple(e["frame"]) for t, e in payload["surfaces"].items()}
    screen = tuple(payload["screen"])
    wanted = [a.strip() for a in args.arms.split(",") if a.strip()]
    arms = [a for a in ARMS if a["id"] in wanted]
    missing = set(wanted) - {a["id"] for a in arms}
    if missing:
        raise SystemExit(f"unknown arms: {sorted(missing)}")

    from harness.skyfall import SkyfallModel
    model = None
    if any(a["split"] in ("model", "hybrid") for a in arms):
        started = time.perf_counter()
        model = SkyfallModel(str(MODEL), cache_dir=str(CACHE))
        load_ms = round((time.perf_counter() - started) * 1000)
    else:
        load_ms = 0

    driver = MacDriver(allow_foreground=not args.dry_run, min_idle=args.min_idle)
    record = {"started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "model_load_ms": load_ms, "min_idle": args.min_idle,
              "frontmost_before": driver.frontmost(),
              "idle_before": driver.idle_seconds(),
              "pins": {"n": len(pins), "survivors": pins_raw["survivors"]},
              "arms": {}}
    print(f"model ready in {load_ms} ms; frontmost {record['frontmost_before']!r}", flush=True)
    if args.recapture:
        with driver.foreground(budget=args.budget) as info:
            record["recapture"] = recapture(driver, payload)
            record["recapture_session"] = info
            window_frames = {t: tuple(e["frame"]) for t, e in payload["surfaces"].items()}
        print(f"recapture: {record['recapture']}", flush=True)

    try:
        for arm in arms:
            print(f"\n=== {arm['id']} ===", flush=True)
            rec = run_arm(driver, model, arm, pins, window_frames, screen,
                          budget=args.budget, dry_run=args.dry_run)
            record["arms"][arm["id"]] = rec
            for row in rec["steps"]:
                d = row.get("decision") or {}
                print(f"  {row['step']:<20} by={d.get('by', '-'):<7} "
                      f"ok={row.get('landed')} check={row.get('check', {}).get('ok')} "
                      f"{row.get('note', '')}", flush=True)
            if rec.get("plan"):
                print(f"  plan: {rec['plan']['observe_ms']} {rec['plan']['calls']} calls", flush=True)
            print(f"  {rec['summary']} wall={rec['wall_s']}s", flush=True)
            time.sleep(0.8)
    finally:
        if model is not None:
            model.close()
        Path(args.out).write_text(json.dumps(record, indent=1, ensure_ascii=False))
        print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
