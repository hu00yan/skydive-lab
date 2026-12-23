#!/usr/bin/env python3
"""Freeze the world once: trees, frames, one screenshot per window, and pins.

Everything the matrix does over "snapshot" cells reads this file. Capturing it
once is what makes the sweep affordable -- a Finder tree costs 0.9-1.9 s to
read, and the matrix needs the same tree hundreds of times.

    python3 experiments/policy_snapshot.py --capture     # trees + shots
    python3 experiments/policy_snapshot.py --pins        # build pins, report survivors
    python3 experiments/policy_snapshot.py --verify      # re-verify pins against a fresh read

Reading is never gated. `--capture` only uses `open -g`, which never raises a
window, and `screencapture -l`, which grabs one window without raising it.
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

from experiments.policy_steps import STEPS, SURFACES  # noqa: E402
from harness.driver_macos import MacDriver  # noqa: E402
from harness.pins import build, resolve, scan, Node  # noqa: E402

TREES = ROOT / "results/policy-trees.json"
PINS = ROOT / "results/policy-pins.json"
SHOTS = ROOT / "results/snapshots"
WORK = Path("/tmp/skydive-live")


def prepare() -> dict:
    folder = WORK / "Hybrid Folder"
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("alpha", "bravo", "charlie"):
        (folder / f"{name}.txt").write_text("x\n")
    rich = WORK / "rich.rtf"
    rich.write_text("{\\rtf1\\ansi hello}")
    subprocess.run(["open", "-g", str(folder)], check=False, timeout=20)
    subprocess.run(["open", "-g", "-a", "TextEdit", str(rich)], check=False, timeout=20)
    time.sleep(3.0)
    return {"folder": str(folder), "rich": str(rich)}


def window_entry(driver: MacDriver, app: str, title: str, *, shot: bool = True) -> dict:
    nodes, name = scan(driver.ax, app, title)
    frame = next((n for n in nodes if n.role == "window"), None)
    entry = {"app": app, "title": name, "frame": None, "nodes": [n.as_dict() for n in nodes]}
    if frame is not None:
        entry["frame"] = [frame.x, frame.y, frame.w, frame.h]
    if shot and frame is not None:
        pid = driver.ax.pid_named(app)
        ids = [w for w in driver.ax.window_list()
               if w["pid"] == pid and w["layer"] == 0 and (name or "") in (w["title"] or "")]
        if ids:
            SHOTS.mkdir(parents=True, exist_ok=True)
            out = SHOTS / f"{app}-{title.replace(' ', '_').replace('.', '_')}.png"
            driver.capture(out, window=ids[0]["id"])
            entry["shot"] = str(out.relative_to(ROOT))
            entry["window_id"] = ids[0]["id"]
    return entry


def capture(driver: MacDriver | None = None) -> dict:
    driver = driver or MacDriver()
    screen = driver.display.size()
    payload = {"captured": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "screen": list(screen), "scale": driver.capabilities().scale,
               "surfaces": {}, "app_wide": {}}
    for app, title in SURFACES:
        entry = window_entry(driver, app, title)
        payload["surfaces"][title] = entry
        # The app-wide tree the old code scored: every window of the app, in
        # tree order, exactly as `driver.elements` returns it.
        wide = driver.elements(app=app, depth=12, limit=3000)
        payload["app_wide"][app] = [
            {"path": [], "role": e.role, "label": e.label, "x": e.x, "y": e.y,
             "w": e.w, "h": e.h, "depth": 0} for e in wide]
    return payload


def nodes_of(payload: dict, title: str) -> list[Node]:
    return [Node(tuple(n["path"]), n["role"], n["label"], n["x"], n["y"], n["w"], n["h"],
                 n.get("depth", 0), n.get("actions", []), n.get("enabled", True))
            for n in payload["surfaces"][title]["nodes"]]


def build_pins(payload: dict) -> dict:
    out = {"built": payload["captured"], "steps": {}, "survivors": [], "dropped": {}}
    trees = {title: nodes_of(payload, title) for _, title in SURFACES}
    for step in STEPS:
        nodes = trees[step["window"]]
        pin, why = build(step, nodes)
        if pin is None:
            out["dropped"][step["id"]] = why
            continue
        pin.ignore_label = bool(step.get("ignore_label"))
        check = resolve(pin, nodes)
        entry = pin.as_dict()
        entry.update(ask=step["ask"], verb=step["verb"], family=step["family"],
                     text=step.get("text"))
        entry["self_check"] = {k: v for k, v in check.items() if k != "node"}
        out["steps"][step["id"]] = entry
        out["survivors"].append(step["id"])
    out["n_steps"] = len(STEPS)
    out["n_survivors"] = len(out["survivors"])
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--capture", action="store_true")
    ap.add_argument("--pins", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--no-prepare", action="store_true")
    ap.add_argument("--foreground", action="store_true",
                    help="raise each surface inside a gated session first; a window on "
                         "another Space is invisible to AX, so this is how a capture gets "
                         "the tree the arms will run against")
    ap.add_argument("--min-idle", type=float, default=120.0)
    ap.add_argument("--budget", type=float, default=20.0)
    args = ap.parse_args()
    if not args.no_prepare:
        print(json.dumps(prepare()))
    if args.capture and args.foreground:
        driver = MacDriver(allow_foreground=True, min_idle=args.min_idle)
        print(f"idle {driver.idle_seconds()}s front {driver.frontmost()!r}", flush=True)
        with driver.foreground(budget=args.budget) as info:
            print(f"session {info}", flush=True)
            for app, _title in SURFACES:
                driver.activate(app)
                time.sleep(0.6)
            payload = capture(driver)
            print(f"front inside session {driver.frontmost()!r}", flush=True)
        print(f"restored to {driver.frontmost()!r} after "
              f"{driver.last_foreground_seconds:.2f}s of foreground", flush=True)
        TREES.parent.mkdir(parents=True, exist_ok=True)
        TREES.write_text(json.dumps(payload, indent=1, ensure_ascii=False))
        for title, entry in payload["surfaces"].items():
            print(f"  {title:<16} {len(entry['nodes']):>4} nodes frame={entry['frame']} "
                  f"shot={entry.get('shot')}")
        return 0
    if args.capture:
        payload = capture()
        TREES.parent.mkdir(parents=True, exist_ok=True)
        TREES.write_text(json.dumps(payload, indent=1, ensure_ascii=False))
        print(f"wrote {TREES.relative_to(ROOT)}")
        for title, entry in payload["surfaces"].items():
            print(f"  {title:<16} {len(entry['nodes']):>4} nodes frame={entry['frame']} "
                  f"shot={entry.get('shot')}")
    if args.pins:
        payload = json.loads(TREES.read_text())
        pins = build_pins(payload)
        PINS.write_text(json.dumps(pins, indent=1, ensure_ascii=False))
        print(f"wrote {PINS.relative_to(ROOT)}: {pins['n_survivors']}/{pins['n_steps']} survive")
        for step_id, entry in pins["steps"].items():
            print(f"  ✓ {step_id:<20} {entry['role']}:{entry['label']!r} "
                  f"path={entry['path']} twins={entry['twins']}")
        for step_id, why in pins["dropped"].items():
            print(f"  ✗ {step_id:<20} DROPPED: {why}")
    if args.verify:
        payload = json.loads(TREES.read_text())
        pins = json.loads(PINS.read_text())
        driver = MacDriver()
        from harness.pins import Pin
        for step_id, entry in pins["steps"].items():
            pin = Pin.from_dict(entry)
            nodes, _ = scan(driver.ax, pin.app, pin.window)
            check = resolve(pin, nodes)
            print(f"  {'✓' if check['ok'] else '✗'} {step_id:<20} {check['mode']:<8} {check['why']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
