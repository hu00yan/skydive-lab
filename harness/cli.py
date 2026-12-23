"""python -m harness.cli --task "click the Save button" [--live] [--backend script|model]

Doctor the driver, look at what the OS will admit to, or run the loop for real:

    python3 -m harness.cli --doctor
    python3 -m harness.cli --task probe --observe-only --app Calculator
    python3 -m harness.cli --app Calculator --task "add 7 and 8" \\
        --steps "7,Add,8,Equals@15" --live
"""

from __future__ import annotations

import argparse
import json

from .driver import doctor, driver_by_name
from .loop import AgentLoop
from .planners import ModelPlanner, ScriptedPlanner, Step
from .screen import observe

ACTIONS = ("click", "press", "type", "key", "scroll", "open")
TEXTUAL = ("type", "key", "scroll", "open")


def parse_steps(spec: str) -> list[Step]:
    """'7,Add,type:skydive,key:cmd+s,Equals@15' -> Steps.

    `kind:value` picks the verb, `@text` is what must be visible afterwards.
    """
    steps: list[Step] = []
    for raw in spec.split(","):
        token = raw.strip()
        if not token:
            continue
        target, _, expect = token.partition("@")
        kind, sep, value = target.partition(":")
        if sep and kind in ACTIONS:
            steps.append(Step(value, action=kind,
                              text=value if kind in TEXTUAL else "",
                              expect=expect or None))
        else:
            steps.append(Step(target, expect=expect or None))
    return steps


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", default="")
    ap.add_argument("--live", action="store_true", help="actually click; default is dry-run")
    ap.add_argument("--driver", default="auto", choices=["auto", "macos", "windows", "fake"])
    ap.add_argument("--app", default="", help="activate this app before observing")
    ap.add_argument("--backend", default="script", choices=["script", "model"])
    ap.add_argument("--model", default="deepseek/deepseek-v4.1-flash-1214")
    ap.add_argument("--steps", default="", help="comma-separated steps, see parse_steps")
    ap.add_argument("--foreground", action="store_true",
                    help="allow clicks/keys to take the foreground (default: off)")
    ap.add_argument("--window", default="", help="capture only this app's window")
    ap.add_argument("--budget", type=float, default=30.0,
                    help="seconds of foreground control allowed with --foreground")
    ap.add_argument("--policy", default="off", choices=["off", "pruner", "model", "hybrid"],
                    help="which half decides the target: geometric pruner, on-device "
                         "model, or both (default: off, the label match alone)")
    ap.add_argument("--skyfall-model", default="",
                    help="path to the .litertlm bundle the model/hybrid policies need")
    ap.add_argument("--observe-only", action="store_true")
    ap.add_argument("--doctor", action="store_true", help="report what this host can really do")
    args = ap.parse_args()

    driver = driver_by_name(args.driver, allow_foreground=args.foreground)

    if args.doctor:
        report = doctor(driver)
        if hasattr(driver, "describe"):
            report["driver_detail"] = driver.describe()
        print(json.dumps(report, indent=1))
        return

    notes: list[str] = []
    if args.app:
        try:
            print(json.dumps(driver.activate(args.app)))
        except Exception as exc:  # noqa: BLE001 - report, do not swallow
            print(f"activate failed: {type(exc).__name__}: {exc}")

    if args.observe_only:
        shot_path = None
        if args.window and hasattr(driver, "window_id"):
            wid = driver.window_id(args.window)
            if wid:
                shot_path = driver.capture(window=wid)
        elements, shot = observe(image=shot_path, driver=driver,
                                 app=args.window or None, notes=notes)
        print(json.dumps({"driver": driver.capabilities().as_dict(),
                          "screenshot": str(shot),
                          "notes": notes,
                          "elements": [str(e) for e in elements[:40]]}, indent=1))
        return

    if args.backend == "script":
        planner = ScriptedPlanner(parse_steps(args.steps))
    else:
        planner = ModelPlanner(args.model)

    policy = None
    if args.policy != "off":
        from .policy import Policy
        model = None
        if args.policy in ("model", "hybrid"):
            from pathlib import Path
            from .skyfall import SkyfallModel
            path = args.skyfall_model or str(
                Path.home() / ".capy/work/skyfall-eval/models/"
                             "gemma-4-E2B-skyfall_coreai_4k.litertlm")
            model = SkyfallModel(path, cache_dir=str(Path(path).parent.parent / "litert-cache"))
        policy = Policy(args.policy, model, min_confidence="certain")

    loop = AgentLoop(planner=planner, dry_run=not args.live, driver=driver, policy=policy)
    session = None
    if args.live and hasattr(driver, "foreground"):
        # Refuses when someone is using the machine, gives the front back after.
        session = driver.foreground(budget=args.budget)
    if session is None:
        result = loop.run(args.task or "unspecified task")
    else:
        with session as info:
            print(json.dumps({"foreground_session": info}))
            result = loop.run(args.task or "unspecified task")
        print(json.dumps({"restored_after_seconds": round(driver.last_foreground_seconds, 2)}))
    print("\n".join(loop.notes + result.log))
    print(f"\ndone={result.done} steps={result.steps} failures={result.failures} "
          f"mode={'live' if args.live else 'dry-run'} driver={driver.capabilities().name}")


if __name__ == "__main__":
    main()
