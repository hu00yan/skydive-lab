#!/usr/bin/env python3
"""Measure the image-only-link vision fallback on the live T32 vision.html page.

Navigates Safari to the vision lab with the deterministic step, then runs the
same `ImageLinkVision` the agent uses `--repeats` times over the live AX tree:
crop of the unnamed image link -> local Gemma grounder -> point. Prints the
hit rate and latency breakdown; writes results/link-vision-measure.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--query", default="arrow link")
    args = parser.parse_args(argv)

    from harness.driver_macos import MacDriver
    from harness.skyfall_agent import (DriverDevice, Plan, PlanStep, ScriptPlanner,
                                       SkyfallAgent, screen_lock)
    from harness.skyfall_vision import GemmaGrounder, ImageLinkVision, RegionGrabber

    here = ROOT / "results" / "skyfall-live-eval"
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    import run_live_eval as runner
    spec = json.loads((here / "tasks36.json").read_text(encoding="utf-8"))["setup"]
    runner.prepare_task_state(spec, "safari-index")

    driver = MacDriver(allow_foreground=True, min_idle=0, probe_capture=False)
    report: dict = {}
    with screen_lock():
        with driver.foreground(budget=240):
            device = DriverDevice(driver, window_bindings={"Safari": "Skyfall Safari Lab"})
            planner = ScriptPlanner(Plan(source="script", steps=[
                PlanStep("open", app="Safari"),
                PlanStep("click", target="Vision lab")]))
            agent = SkyfallAgent(device, planner=planner, library=None)
            nav = agent.run("open the vision lab")
            report["nav_status"] = nav.status
            elements = device.observe()
            report["links"] = [
                {"role": el.role, "label": el.label,
                 "rect": [el.x, el.y, el.w, el.h],
                 "image_only": bool((el.meta or {}).get("image_only")),
                 "image_src": (el.meta or {}).get("image_src", "")}
                for el in elements if (el.role or "").lower() == "link"]
            vision = ImageLinkVision(grabber=RegionGrabber(), grounder=GemmaGrounder(),
                                     scale=float(driver.display.scale()))
            picks = []
            for _ in range(max(1, int(args.repeats))):
                choice = vision(args.query, elements)
                picks.append({
                    "chosen": None if choice.element is None else choice.element.label,
                    "by": choice.by, "calls": choice.calls, "detail": choice.detail})
            report["query"] = args.query
            report["repeats"] = len(picks)
            report["picks"] = picks
            report["summary"] = vision.summary()
            report["steps"] = [step.as_dict() for step in vision.steps]
    out = ROOT / "results" / "link-vision-measure.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k not in ("steps", "picks")},
                     ensure_ascii=False))
    print(json.dumps(report["picks"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
