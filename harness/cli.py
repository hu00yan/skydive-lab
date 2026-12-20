"""python -m harness.cli --task "click the Save button" [--live] [--backend script|model]"""

from __future__ import annotations

import argparse
import json

from .loop import AgentLoop
from .planners import ModelPlanner, ScriptedPlanner, Step
from .screen import observe


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True)
    ap.add_argument("--live", action="store_true", help="actually click; default is dry-run")
    ap.add_argument("--backend", default="script", choices=["script", "model"])
    ap.add_argument("--model", default="deepseek/deepseek-v4.1-flash-1214")
    ap.add_argument("--steps", default="", help="comma-separated target labels for the script planner")
    ap.add_argument("--observe-only", action="store_true")
    args = ap.parse_args()

    if args.observe_only:
        elements, shot = observe()
        print(json.dumps({"screenshot": str(shot),
                          "elements": [str(e) for e in elements[:40]]}, indent=1))
        return

    if args.backend == "script":
        steps = [Step(t.strip()) for t in args.steps.split(",") if t.strip()]
        planner = ScriptedPlanner(steps)
    else:
        planner = ModelPlanner(args.model)

    loop = AgentLoop(observe, planner, dry_run=not args.live)
    result = loop.run(args.task)
    print("\n".join(result.log))
    print(f"\ndone={result.done} steps={result.steps} failures={result.failures} "
          f"mode={'live' if args.live else 'dry-run'}")


if __name__ == "__main__":
    main()
