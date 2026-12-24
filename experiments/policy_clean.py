#!/usr/bin/env python3
"""Clean re-measure of the six live arms, with a per-arm surface reset.

The first live pass ran all six arms against one drifting desktop: a click that
toggled a checkbox stayed toggled, and a selected file stayed selected, so the
tree every later arm read was the tree the previous arm had left behind. This
pass resets both surfaces before every arm and records the reset.

One scratch TextEdit document (plain text `hello` in `/tmp/skydive-live/rich.rtf`)
is opened once in the background and reused. `te_smallest_button` is skipped:
its pinned target is the 19x13 `font size` button, and clicking it opens the
font UI in TextEdit, which is not something this run may put on screen.

    python3 experiments/policy_clean.py --min-idle 0 --budget 150
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from experiments import policy_live as pl  # noqa: E402
from experiments.policy_steps import STEPS  # noqa: E402
from harness.driver import ForegroundBusy, Unsupported  # noqa: E402
from harness.driver_macos import MacDriver  # noqa: E402
from harness.pins import Pin, resolve, scan  # noqa: E402

RICH = Path("/tmp/skydive-live/rich.rtf")
FOLDER = Path("/tmp/skydive-live/Hybrid Folder")
RICH_TEXT = "{\\rtf1\\ansi hello}"
SKIP = {"te_smallest_button": "pinned to the TextEdit `font size` button; clicking it "
                            "opens the font UI, so the step is skipped in the live run"}

TREES = ROOT / "results/policy-trees.json"
PINS = ROOT / "results/policy-pins.json"
OUT = ROOT / "results/policy-live.json"


def osa(script: str) -> None:
    subprocess.run(["osascript", "-e", script], check=False, timeout=20,
                   capture_output=True)


def write_surface() -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    for name in ("alpha", "bravo", "charlie"):
        (FOLDER / f"{name}.txt").write_text("x\n")
    RICH.parent.mkdir(parents=True, exist_ok=True)
    RICH.write_text(RICH_TEXT)


def open_scratch() -> None:
    """The one fresh scratch document, opened in the background (no raise)."""
    subprocess.run(["open", "-g", "-a", "TextEdit", str(RICH)], check=False, timeout=20)
    subprocess.run(["open", "-g", str(FOLDER)], check=False, timeout=20)


def reset_surface() -> None:
    """Put both surfaces back to the frozen starting state without raising them."""
    # TextEdit: dismiss any open document (saving no), restore the scratch file
    # on disk, reopen it in the background. This clears typed text, toggled
    # bold/italic and the edited flag in one move.
    osa('tell application "TextEdit" to close every document saving no')
    time.sleep(0.3)
    RICH.write_text(RICH_TEXT)
    subprocess.run(["open", "-g", "-a", "TextEdit", str(RICH)], check=False, timeout=20)
    # Finder: clear the selection left by a previous arm and go back to icon view.
    osa('tell application "Finder" to set selection to {}')
    osa('tell application "Finder" to tell window "Hybrid Folder" '
        'to set current view to icon view')
    time.sleep(0.8)


def check_surface(driver: MacDriver, app: str, title: str, pins: dict) -> dict:
    nodes, _ = scan(driver.ax, app, title)
    out = {"nodes": len(nodes), "pins_ok": {}}
    for step_id, pin in pins.items():
        if step_id in SKIP or pin.app != app:
            continue
        check = resolve(pin, nodes)
        out["pins_ok"][step_id] = {"ok": check["ok"], "mode": check.get("mode"),
                                   "why": check["why"]}
    return out


def run_clean_arm(driver: MacDriver, model, arm: dict, pins: dict, window_frames: dict,
                  screen, *, budget: float) -> dict:
    """The frozen arm loop, with the reset verified inside the session.

    Both surfaces are raised once up front (a background window is invisible to
    AX), checked against the frozen pins, and only then does the arm act.
    """
    record: dict = {"arm": arm["id"], "shape": arm["shape"], "split": arm["split"],
                    "scope": arm["scope"], "steps": [], "aborted": None,
                    "reset_state": {}}
    tasks = [dict(s) for s in pl.STEPS]
    started = time.perf_counter()
    try:
        with driver.foreground(budget=budget) as info:
            record["session"] = info
            for app, title in (("TextEdit", "rich.rtf"), ("Finder", "Hybrid Folder")):
                driver.activate(app)
                time.sleep(0.5)
                record["reset_state"][app] = check_surface(driver, app, title, pins)
            baseline = {"TextEdit": 22, "Finder": 77}
            off = {app: st for app, st in record["reset_state"].items()
                   if st["nodes"] != baseline[app]
                   or not all(v["ok"] for v in st["pins_ok"].values())}
            record["start_state_ok"] = not off
            if off:
                record["aborted"] = f"start state off baseline: {off}"
                return record
            if arm["shape"] != "reactive":
                record["plan"] = pl.plan(driver, model, arm, tasks, pins, window_frames,
                                         screen)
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
                row = pl.run_step(driver, model, arm, step, pins[step["id"]], None,
                                  window_frames, screen)
                record["steps"].append(row)
                if row.get("check", {}).get("ok") is False and arm["shape"] == "plan-once-replan":
                    replan = dict(row)
                    replan["replan"] = True
                    reconsidered = pl.run_step(driver, model, dict(arm, shape="reactive"),
                                               step, pins[step["id"]], None,
                                               window_frames, screen)
                    replan["replan_result"] = {k: reconsidered.get(k) for k in
                                              ("by", "landed", "note", "decision")}
                    record["steps"][-1] = replan
    except (ForegroundBusy, Unsupported) as exc:
        record["aborted"] = f"{type(exc).__name__}: {exc}"
    except LookupError as exc:
        record["aborted"] = f"LookupError: {exc}"
    finally:
        record["frontmost_after"] = driver.frontmost()
        record["wall_s"] = round(time.perf_counter() - started, 2)
        record["foreground_s"] = round(driver.last_foreground_seconds, 2)
        record["summary"] = pl.summarise(record["steps"])
    return record


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-idle", type=float, default=0.0)
    ap.add_argument("--budget", type=float, default=150.0)
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()

    payload = json.loads(TREES.read_text())
    pins_raw = json.loads(PINS.read_text())
    pins = {k: Pin.from_dict(v) for k, v in pins_raw["steps"].items()}
    window_frames = {t: tuple(e["frame"]) for t, e in payload["surfaces"].items()}
    screen = tuple(payload["screen"])

    # Freeze the step script once: the font-control step is out for this pass.
    pl.STEPS = [dict(s) for s in STEPS if s["id"] not in SKIP]

    from harness.skyfall import SkyfallModel
    started = time.perf_counter()
    model = SkyfallModel(str(pl.MODEL), cache_dir=str(pl.CACHE))
    load_ms = round((time.perf_counter() - started) * 1000)

    driver = MacDriver(allow_foreground=True, min_idle=args.min_idle)
    if driver.screen_locked():
        print("screen is locked; exit 3", flush=True)
        model.close()
        return 3

    front_before = driver.frontmost()
    record = {"started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "clean": True, "model_load_ms": load_ms, "min_idle": args.min_idle,
              "frontmost_before": front_before, "idle_before": driver.idle_seconds(),
              "pins": {"n": len(pins), "survivors": pins_raw["survivors"]},
              "skipped_steps": SKIP,
              "reset": "per arm: TextEdit close saving no -> restore scratch file -> "
                       "open -g; Finder selection {} -> icon view",
              "arms": {}}
    print(f"model ready in {load_ms} ms; frontmost {front_before!r}", flush=True)

    write_surface()
    open_scratch()
    time.sleep(1.5)

    try:
        for arm in pl.ARMS:
            print(f"\n=== {arm['id']} ===", flush=True)
            reset_surface()
            if driver.screen_locked():
                print("screen locked before arm; exit 3", flush=True)
                Path(args.out).write_text(json.dumps(record, indent=1, ensure_ascii=False))
                return 3
            rec = run_clean_arm(driver, model, arm, pins, window_frames, screen,
                                budget=args.budget)
            record["arms"][arm["id"]] = rec
            driver._restore(front_before)
            for row in rec["steps"]:
                d = row.get("decision") or {}
                print(f"  {row['step']:<20} by={d.get('by', '-'):<7} "
                      f"ok={row.get('landed')} check={row.get('check', {}).get('ok')} "
                      f"{row.get('note', '')}", flush=True)
            for app, st in rec.get("reset_state", {}).items():
                print(f"  reset {app}: {st['nodes']} nodes, pins_ok="
                      f"{all(v['ok'] for v in st['pins_ok'].values())}", flush=True)
            print(f"  {rec['summary']} wall={rec['wall_s']}s", flush=True)
            if driver.screen_locked():
                print("screen became locked; exit 3", flush=True)
                Path(args.out).write_text(json.dumps(record, indent=1, ensure_ascii=False))
                return 3
            time.sleep(0.4)
    finally:
        model.close()
        Path(args.out).write_text(json.dumps(record, indent=1, ensure_ascii=False))
        print(f"\nwrote {args.out}")
        # Leave nothing open: close the scratch document, quit TextEdit (it was
        # not running before this run), close the scratch Finder window, then
        # put the original app back in front.
        osa('tell application "TextEdit" to close every document saving no')
        osa('tell application "TextEdit" to quit')
        osa('tell application "Finder" to close window "Hybrid Folder"')
        driver._restore(front_before)
        print(f"restored to {driver.frontmost()!r}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
