#!/usr/bin/env python3
"""One frozen step script, four arms, two surfaces: Agent S next to ours.

The step script is `experiments/policy_steps.py` -- nine steps, every truth a
mechanical selector -- and it is frozen before this file runs. Nothing here
changes an instruction, a target or a rule between arms.

Arms, in the order they run:

    agents   simular-ai/Agent-S (gui-agents 0.3.2, Agent S3, as shipped:
             reflection on, trajectory 8) on the window screenshot
    pruner   harness/prune.py's geometry, on the tree, zero model calls
    model    the on-device Skyfall policy, on the tree
    hybrid   pruner first, the on-device model only where it declines

The world is frozen once, before any arm runs: one tree and one screenshot per
window, taken in the same second. Every arm sees exactly those inputs, which is
what makes this comparable to a live run without being one -- **no arm moves
the pointer**. A step lands when its decision falls inside the pin's rect
(`harness/pins.py`), which is our rule for all four arms; for `te_type` that
means "decided on the editor", and the read-back that proves the typing is not
exercised here (it is, in `results/hybrid-live.json`).

    python3 experiments/agents_headtohead.py --model gemini-3.5-flash

Writes results/agents-baseline.json. Read-only on this machine: `open -g`,
`screencapture -l -o`, and AX reads. `--dry-run` skips the foreign arm.
"""

from __future__ import annotations

import argparse
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from experiments.policy_steps import STEPS, SURFACES  # noqa: E402
from harness import agents_bench  # noqa: E402
from harness.candidates import as_elements  # noqa: E402
from harness.driver_macos import MacDriver  # noqa: E402
from harness.elements import Element  # noqa: E402
from harness.pins import build, resolve, scan  # noqa: E402
from harness.policy import Policy, evaluate  # noqa: E402

WORK = Path("/tmp/skydive-live")
SHOTS = ROOT / "results/snapshots"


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


def freeze(driver: MacDriver, app: str, title: str) -> dict:
    """One tree and one screenshot per window, taken before any arm runs."""
    nodes, name = scan(driver.ax, app, title)
    frame = next((n for n in nodes if n.role == "window"), None)
    if frame is None:
        return {"app": app, "title": title, "error": "no window node in the tree"}
    pid = driver.ax.pid_named(app)
    ids = [w for w in driver.ax.window_list()
           if w["pid"] == pid and w["layer"] == 0 and (name or "") in (w["title"] or "")]
    shot = SHOTS / f"agents-{app}-{title.replace(' ', '_').replace('.', '_')}.png"
    scale = float(driver.capabilities().scale)
    capture = agents_bench.capture_window(
        shot, ids[0]["id"], frame=[frame.x, frame.y, frame.w, frame.h], scale=scale)
    return {"app": app, "title": name, "frame": [frame.x, frame.y, frame.w, frame.h],
            "scale": scale, "nodes": [n.as_dict() for n in nodes],
            "shot": capture, "tree_nodes": len(nodes)}


def truth_for(step: dict, nodes) -> tuple[object, str]:
    pin, why = build(step, nodes)
    if pin is None:
        return None, why or "no selector match"
    pin.ignore_label = bool(step.get("ignore_label"))
    check = resolve(pin, nodes)
    if not check.get("ok", False):
        return None, f"pin not re-verifiable: {check.get('why') or check}"
    return pin, ""


def their_rows(frozen: dict, steps: list[dict], *, model: str, base_url: str,
               key_env: str) -> list[dict]:
    from harness.pins import Node

    rows: list[dict] = []
    # Their grounding model is configured for one image size, and the two
    # windows are captured at two sizes, so each surface gets its own arm --
    # same code, same defaults, its own coordinate space.
    for app, title in SURFACES:
        surface = frozen["surfaces"][title]
        steps_here = [s for s in steps if s["window"] == title]
        arm = agents_bench.TheirArm(
            model=model, base_url=base_url, screen=tuple(frozen["screen"]),
            grounding=tuple(surface["shot"]["size"]))
        try:
            rows.extend(_their_surface(arm, surface, steps_here))
        finally:
            arm.close()
    return rows


def _their_surface(arm, surface: dict, steps: list[dict]) -> list[dict]:
    from harness.pins import Node

    rows: list[dict] = []
    nodes = [Node(tuple(n["path"]), n["role"], n["label"], n["x"], n["y"],
                  n["w"], n["h"], n.get("depth", 3)) for n in surface["nodes"]]
    shot = Path(surface["shot"]["path"])
    for step in steps:
        pin, why = truth_for(step, nodes)
        decision = arm.decide(step["ask"], shot)
        row = {"step": step["id"], "arm": "agents", "ask": step["ask"],
               "family": step["family"], "ms": decision["ms"],
               "meter": decision["meter"], "error": decision["error"],
               "exec_code": (decision["exec_code"] or "")[:600],
               "plan": (decision["plan"] or "")[:1200]}
        if pin is None:
            row.update(landed=False, note=f"excluded: {why}")
        elif decision["point"] is None:
            row.update(landed=False, note="no point in their plan")
        else:
            row.update(agents_bench.score(decision["point"], pin))
            row["landed"] = row["inside"]
        rows.append(row)
        print(f"  {row['step']:<20} landed={row['landed']!s:<5} "
              f"{row.get('err_px')} px  {row['ms']} ms  "
              f"{row['meter']['calls']} calls {row['meter']['total_tokens']} tok"
              f"  {row.get('note', '')}", flush=True)
    return rows


def our_rows(frozen: dict, steps: list[dict], model, mode: str) -> list[dict]:
    from harness.pins import Node

    policy = Policy(mode, model, min_confidence="certain")
    rows: list[dict] = []
    for step in steps:
        surface = frozen["surfaces"][step["window"]]
        nodes = [Node(tuple(n["path"]), n["role"], n["label"], n["x"], n["y"],
                      n["w"], n["h"], n.get("depth", 3)) for n in surface["nodes"]]
        elements = as_elements(nodes)
        pin, why = truth_for(step, nodes)
        if pin is None:
            rows.append({"step": step["id"], "arm": mode, "landed": False,
                         "note": f"excluded: {why}", "ms": 0.0})
            continue
        truth = Element(pin.role, pin.label, pin.x, pin.y, pin.w, pin.h, "ax")
        payload = evaluate(policy, step["ask"], elements, truth)
        rows.append({"step": step["id"], "arm": mode, "ask": step["ask"],
                     "family": step["family"], "ms": payload["ms"],
                     "by": payload["by"], "err_px": payload["err_px"],
                     "calls": payload["calls"],
                     "landed": bool(payload["correct"]),
                     "target": payload["target"],
                     "detail": payload["detail"]})
        print(f"  {rows[-1]['step']:<20} landed={rows[-1]['landed']!s:<5} "
              f"{rows[-1]['err_px']} px  {rows[-1]['ms']} ms  by={rows[-1]['by']}",
              flush=True)
    return rows


def table(arms: dict) -> list[str]:
    lines = ["| step | family | agents | pruner | model | hybrid |",
             "| --- | --- | --- | --- | --- | --- |"]
    for step in STEPS:
        cells = []
        for arm in ("agents", "pruner", "model", "hybrid"):
            row = next((r for r in arms.get(arm, []) if r["step"] == step["id"]), None)
            if row is None:
                cells.append("—")
            elif row.get("note", "").startswith("excluded"):
                cells.append("excluded")
            elif not row.get("landed"):
                err = row.get("err_px")
                cells.append("miss" if err is None else f"miss {err:.0f}px")
            else:
                cells.append(f"landed {row['ms']:.0f}ms" if arm == "agents"
                             else f"landed {row['ms']:.1f}ms")
        lines.append(f"| `{step['id']}` | {step['family']} | " + " | ".join(cells) + " |")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=agents_bench.DEFAULT_MODEL,
                    help="the model their agent (and its grounding) runs on")
    ap.add_argument("--base-url", default=agents_bench.DEFAULT_BASE)
    ap.add_argument("--key-env", default=agents_bench.DEFAULT_KEY_ENV)
    ap.add_argument("--skyfall", default=os.environ.get(
        "SKYFALL_MODEL", str(Path.home() / ".capy/work/skyfall-eval/models/"
                             "gemma-4-E2B-skyfall_coreai_4k.litertlm")))
    ap.add_argument("--modes", default="agents,pruner,model,hybrid")
    ap.add_argument("--no-prepare", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "results/agents-baseline.json"))
    args = ap.parse_args()

    ways = [w.strip() for w in args.modes.split(",") if w.strip()]
    driver = MacDriver()
    idle, locked, front = driver.idle_seconds(), driver.screen_locked(), driver.frontmost()
    print(f"idle={idle}s locked={locked} front={front!r}", flush=True)
    if locked:
        print("refused: the screen is locked, so a window screenshot is impossible; "
              "nothing was captured and no arm ran", flush=True)
        return 3

    record: dict = {"started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "model": args.model, "base_url": args.base_url,
                    "key_env": args.key_env, "idle_before": idle,
                    "locked": locked, "frontmost_before": front,
                    "load": list(os.getloadavg()), "steps": [s["id"] for s in STEPS],
                    "arms": {}}
    if not args.no_prepare:
        record["prepared"] = prepare()

    frozen: dict = {"surfaces": {}}
    for app, title in SURFACES:
        entry = freeze(driver, app, title)
        frozen["surfaces"][entry["title"]] = entry
        print(f"froze {app}/{entry['title']}: {entry.get('tree_nodes')} nodes, "
              f"shot {entry['shot']['size']} maps_exactly={entry['shot']['maps_exactly']}",
              flush=True)
    screen = driver.display.size()
    frozen["screen"] = [int(screen[0]), int(screen[1])]
    record["screen"] = frozen["screen"]
    record["surfaces"] = {k: {kk: vv for kk, vv in v.items() if kk != "nodes"}
                          for k, v in frozen["surfaces"].items()}
    record["trees"] = {k: v["nodes"] for k, v in frozen["surfaces"].items()}

    model = None
    if any(w in ("model", "hybrid") for w in ways):
        from harness.skyfall import SkyfallModel
        started = time.perf_counter()
        model = SkyfallModel(args.skyfall, cache_dir=str(
            Path.home() / ".capy/work/skyfall-eval/litert-cache"))
        record["skyfall_load_ms"] = round((time.perf_counter() - started) * 1000)
        print(f"on-device engine ready in {record['skyfall_load_ms']} ms", flush=True)

    try:
        for way in ways:
            if way == "agents" and args.dry_run:
                continue
            print(f"\n=== {way} ===", flush=True)
            if way == "agents":
                rows = their_rows(frozen, STEPS, model=args.model,
                                  base_url=args.base_url, key_env=args.key_env)
            else:
                rows = our_rows(frozen, STEPS, model, way)
            record["arms"][way] = {"rows": rows,
                                   "summary": agents_bench.summarize(rows)}
            print(f"  summary: {record['arms'][way]['summary']}", flush=True)
    finally:
        if model is not None:
            model.close()
        record["finished"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        agents_bench.dump(Path(args.out), record)
        print(f"\nwrote {args.out}", flush=True)

    for line in table({w: record["arms"][w]["rows"] for w in record["arms"]}):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
