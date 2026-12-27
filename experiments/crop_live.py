"""Live measurement: ScreenCaptureKit crop observation path.

Three phases, one frozen script, no adaptation mid-run:

  A  latency + payload: screen / window / app / region / crop-from-screen on the
     Safari window (ClipCapturer = ScreenCaptureKit helper) and the same three
     scopes through the `screencapture` CLI (ShotCapturer).
  B  T32 image-only link: SkyfallAgent with CropVisionPolicy on the Safari
     vision-lab page (click Vision lab -> click arrow link); success is the
     Details page appearing in the AX tree.
  C  big Finder window (scroll-lab, 41 files): tree size, tree-only refusal,
     crop + Gemma grounding of "zulu-target.txt", point vs the AX rect.

Run inside the screen flock with the capyres screen lease:

    flock -w 600 ~/.capy/locks/screen.lock python3 experiments/crop_live.py
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.skyfall_clip import ClipCapturer, CropVisionPolicy
from harness.skyfall_shot import Rect, ShotCapturer, crop_observation
from harness.skyfall_vision import GemmaGrounder, cg_windows

TASKS = ROOT / "results" / "skyfall-live-eval" / "tasks36.json"
HOLDER = "jam_01MATH8Z1XE9PAQDG8MQH1S3GE"


def capyres(*args: str) -> int:
    out = subprocess.run([str(Path.home() / ".local/bin/capyres"), *args],
                         capture_output=True, text=True)
    return out.returncode


def pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


def find_window(app: str) -> dict | None:
    wins = [w for w in cg_windows()
            if w["layer"] == 0 and (w["owner"] or "").lower() == app.lower()
            and w["bounds"][2] > 0 and w["bounds"][3] > 0]
    if not wins:
        return None
    return max(wins, key=lambda w: w["bounds"][2] * w["bounds"][3])


def ensure_safari() -> dict:
    from harness.driver_macos import MacDriver
    from harness.skyfall_setup import ensure_files, reset_safari

    spec = json.loads(TASKS.read_text())["setup"]
    ensure_files(spec)
    driver = MacDriver(allow_foreground=True, min_idle=0, probe_capture=False)
    report = reset_safari(spec, driver)
    index = Path(str(spec["safari_window"]["path"])).expanduser().resolve()
    subprocess.run(["osascript", "-e",
                    f'tell application "Safari" to set URL of front document to '
                    f'"file://{index}"'], capture_output=True, text=True, timeout=15)
    time.sleep(0.5)
    win = find_window("Safari")
    if win and (win["bounds"][0] < 0 or win["bounds"][1] < 0
                or win["bounds"][2] < 800 or win["bounds"][3] < 500):
        subprocess.run(["osascript",
                        "-e", 'tell application "Safari" to activate',
                        "-e", "delay 0.4",
                        "-e", 'tell application "System Events" to tell process "Safari" '
                              "to set position of window 1 to {80, 60}",
                        "-e", 'tell application "System Events" to tell process "Safari" '
                              "to set size of window 1 to {1200, 820}"],
                       capture_output=True, text=True, timeout=15)
        time.sleep(0.5)
    return report


def phase_a(app: str, trials: int, cli_trials: int, work: Path) -> dict:
    win = find_window(app)
    if app.lower() == "safari" and (win is None or win["bounds"][0] < 0 or win["bounds"][1] < 0):
        ensure_safari()
        win = find_window(app)
    if win is None:
        return {"error": f"no window for {app}"}
    subprocess.run(["osascript", "-e", f'tell application "{app}" to activate'],
                   capture_output=True, text=True, timeout=15)
    time.sleep(0.6)
    wid = int(win["id"])
    rect = Rect(*win["bounds"])
    cap = ClipCapturer(work / "clip")
    cli = ShotCapturer(work / "cli")
    arms = ("screen", "window", "app", "region", "crop")
    samples: dict[str, list[dict]] = {a: [] for a in arms + ("cli-screen", "cli-window", "cli-region")}

    def one(arm: str, i: int) -> dict:
        if arm == "screen":
            o = cap.capture("screen", name=f"a-screen-{i}")
            return {"ms": o.roundtrip_ms, "capture_ms": o.capture_ms, "encode_ms": o.encode_ms,
                    "bytes": o.bytes, "size": [o.width, o.height]}
        if arm == "window":
            o = cap.capture("window", window_id=wid, name=f"a-window-{i}")
            return {"ms": o.roundtrip_ms, "capture_ms": o.capture_ms, "encode_ms": o.encode_ms,
                    "bytes": o.bytes, "size": [o.width, o.height]}
        if arm == "app":
            o = cap.capture("app", app=app, name=f"a-app-{i}")
            return {"ms": o.roundtrip_ms, "capture_ms": o.capture_ms, "encode_ms": o.encode_ms,
                    "bytes": o.bytes, "size": [o.width, o.height]}
        if arm == "region":
            o = cap.capture("region", rect=rect, name=f"a-region-{i}")
            return {"ms": o.roundtrip_ms, "capture_ms": o.capture_ms, "encode_ms": o.encode_ms,
                    "bytes": o.bytes, "size": [o.width, o.height]}
        if arm == "crop":
            full = cap.capture("screen", name=f"a-crop-src-{i}")
            c = cap.crop(full, rect, name=f"a-crop-{i}")
            return {"ms": full.roundtrip_ms + c.capture_ms, "capture_ms": c.capture_ms,
                    "encode_ms": 0.0, "bytes": c.bytes, "size": [c.width, c.height]}
        if arm == "cli-screen":
            o = cli.capture("screen", name=f"a-cli-screen-{i}")
            return {"ms": o.capture_ms, "bytes": o.bytes, "size": [o.width, o.height]}
        if arm == "cli-window":
            o = cli.capture("window", window_id=wid, name=f"a-cli-window-{i}")
            return {"ms": o.capture_ms, "bytes": o.bytes, "size": [o.width, o.height]}
        o = cli.capture("region", rect=rect, name=f"a-cli-region-{i}")
        return {"ms": o.capture_ms, "bytes": o.bytes, "size": [o.width, o.height]}

    for i in range(1):  # one warm-up round, discarded
        for arm in arms:
            one(arm, -1)
    def safe(arm: str, i: int) -> dict:
        try:
            return one(arm, i)
        except Exception as exc:  # noqa: BLE001 - one failed capture is a row, not a crash
            return {"ms": None, "bytes": 0, "size": None, "error": f"{type(exc).__name__}: {exc}"}

    for i in range(trials):
        for arm in arms:
            row = {"i": i, **safe(arm, i)}
            samples[arm].append(row)
            print(json.dumps({"phase": "A", "arm": arm, **row}), flush=True)
    for i in range(cli_trials):
        for arm in ("cli-screen", "cli-window", "cli-region"):
            row = {"i": i, **safe(arm, i)}
            samples[arm].append(row)
            print(json.dumps({"phase": "A", "arm": arm, **row}), flush=True)

    summary = {}
    for arm, rows in samples.items():
        good = [r for r in rows if r.get("ms") is not None]
        ms = [r["ms"] for r in good]
        if not good:
            summary[arm] = {"n": 0, "errors": len(rows)}
            continue
        summary[arm] = {"n": len(good), "errors": len(rows) - len(good),
                        "p50_ms": pct(ms, 0.5), "p99_ms": pct(ms, 0.99),
                        "min_ms": round(min(ms), 2), "max_ms": round(max(ms), 2),
                        "bytes_p50": int(statistics.median(r["bytes"] for r in good)),
                        "size": good[0]["size"]}
    cap.close()
    return {"app": app, "window_id": wid, "rect": list(rect.as_tuple()),
            "trials": trials, "cli_trials": cli_trials, "summary": summary}


def phase_b(work: Path) -> dict:
    """T32 image-only link through the wired crop path (agent + plan)."""
    from harness.driver_macos import MacDriver
    from harness.skyfall_agent import (DriverDevice, ElementPolicy, ScriptPlanner,
                                       SkyfallAgent, load_script_plan)
    from harness.skyfall_setup import reset_safari

    spec = json.loads(TASKS.read_text())["setup"]
    driver = MacDriver(allow_foreground=True, min_idle=0, probe_capture=False)
    ensure_safari()
    plan_path = work / "t32-plan.json"
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(json.dumps({"steps": [{"action": "click", "target": "Vision lab"},
                                               {"action": "click", "target": "arrow link"}]}))
    cap = ClipCapturer(work / "clip")
    grounder = GemmaGrounder()
    t0 = time.perf_counter()
    load_ms = grounder.warm()
    device = DriverDevice(driver, window_bindings={"Safari": "Skyfall Safari Lab"})
    policy = CropVisionPolicy(ElementPolicy(), device=device, capturer=cap,
                              grounder=grounder, max_nodes=200)
    agent = SkyfallAgent(device, policy=policy, planner=ScriptPlanner(load_script_plan(plan_path)))
    with driver.foreground(budget=60.0):
        result = agent.run("skylive T32: on the local Safari page open the vision lab "
                           "and click the arrow image link")
    wall_ms = (time.perf_counter() - t0) * 1000.0
    tree = driver.elements(app="Safari", depth=10, limit=800)
    details = any("details page" in (e.label or "").lower() for e in tree)
    cap.close()
    grounder.close()
    return {"result": result.as_dict(), "load_ms": round(load_ms, 1),
            "wall_ms": round(wall_ms, 1), "details_visible": details,
            "crop_steps": policy.steps}


def phase_c(work: Path) -> dict:
    """Big Finder window (scroll-lab): tree size, tree-only choice, crop choice."""
    from harness.driver_macos import MacDriver
    from harness.skyfall_agent import DriverDevice, ElementPolicy
    from harness.skyfall_setup import reset_scroll_lab

    spec = json.loads(TASKS.read_text())["setup"]
    driver = MacDriver(allow_foreground=True, min_idle=0, probe_capture=False)
    reset_scroll_lab(spec, driver)
    device = DriverDevice(driver, window_bindings={"Finder": "scroll-lab"})
    tree = device.observe()
    base = ElementPolicy()
    t0 = time.perf_counter()
    base_choice = base.choose("zulu-target.txt", tree)
    tree_ms = (time.perf_counter() - t0) * 1000.0
    cap = ClipCapturer(work / "clip")
    grounder = GemmaGrounder()
    load_ms = grounder.warm()
    policy = CropVisionPolicy(ElementPolicy(), device=device, capturer=cap,
                              grounder=grounder, max_nodes=200)
    t1 = time.perf_counter()
    with driver.foreground(budget=60.0):
        choice = policy.choose("zulu-target.txt", tree)
    choose_ms = (time.perf_counter() - t1) * 1000.0
    target_el = next((e for e in tree if (e.label or "") == "zulu-target.txt"), None)
    hit = None
    if choice.element is not None and target_el is not None:
        px, py = choice.element.x + 1, choice.element.y + 1
        hit = (target_el.x <= px <= target_el.x + target_el.w
               and target_el.y <= py <= target_el.y + target_el.h)
    cap.close()
    grounder.close()
    return {"nodes": len(tree),
            "tree_choice": {"by": base_choice.by, "detail": base_choice.detail,
                            "target": base_choice.element.label
                            if base_choice.element is not None else None},
            "tree_ms": round(tree_ms, 2), "load_ms": round(load_ms, 1),
            "crop_choice": {"by": choice.by, "detail": choice.detail,
                            "point": [choice.element.x + 1, choice.element.y + 1]
                            if choice.element is not None else None},
            "choose_ms": round(choose_ms, 1),
            "target_rect": [target_el.x, target_el.y, target_el.w, target_el.h]
            if target_el is not None else None,
            "point_in_target_rect": hit, "crop_steps": policy.steps}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", default="abc", help="subset of a, b, c")
    parser.add_argument("--trials", type=int, default=15)
    parser.add_argument("--cli-trials", type=int, default=7)
    parser.add_argument("--app", default="Safari")
    parser.add_argument("--out", default=str(ROOT / "results" / "crop-live.json"))
    parser.add_argument("--work", default="/tmp/skyfall-crop-live")
    args = parser.parse_args(argv)

    extra = ["--owner-away"] if os.environ.get("CAPY_OWNER_AWAY") == "1" else []
    if capyres("acquire", "screen", "--holder", HOLDER, "--ttl", "300",
               "--thread", HOLDER, *extra) != 0:
        print("screen lease refused (owner active or busy)", file=sys.stderr)
        return 2
    work = Path(args.work)
    home = Path.home() / ".capy" / "work"
    before = subprocess.run(["osascript", "-e",
                             'tell application "System Events" to get name of first '
                             'application process whose frontmost is true'],
                            capture_output=True, text=True).stdout.strip()
    report: dict = {"holder": HOLDER, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "frontmost_before": before, "work": str(work)}
    try:
        if "a" in args.phase:
            report["phase_a"] = phase_a(args.app, args.trials, args.cli_trials, work)
            capyres("renew", "screen", "--holder", HOLDER, "--ttl", "300")
        if "b" in args.phase:
            report["phase_b"] = phase_b(work)
            capyres("renew", "screen", "--holder", HOLDER, "--ttl", "300")
        if "c" in args.phase:
            report["phase_c"] = phase_c(work)
    finally:
        if before:
            subprocess.run(["osascript", "-e", f'tell application "{before}" to activate'],
                           capture_output=True, text=True)
        capyres("release", "screen", "--holder", HOLDER)
        report["ended"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, indent=1))
    print(json.dumps({"out": args.out}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
