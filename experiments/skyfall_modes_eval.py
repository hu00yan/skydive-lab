#!/usr/bin/env python3
"""Compare Skyfall planning modes on a fixed slice of the 34-task suite.

    python3 experiments/skyfall_modes_eval.py --plan-only
    python3 experiments/skyfall_modes_eval.py --live

`--plan-only` measures the planner alone (no screen): which backend produced
the plan, how many model calls it took, whether it needed the network, and how
long it took. `--live` runs each task end to end on the real screen with the
same setup/reset/restore discipline as `results/skyfall-live-eval/run_live_eval.py`,
but without a frozen `--plan` so the active mode plans the instruction.

The slice is `results/skyfall-live-eval/tasks-modes-slice.json` (10 tasks).
Outputs: `results/skyfall-modes-plan.json` / `results/skyfall-modes-live.json`.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HERE = Path(__file__).resolve().parent
TASKS = ROOT / "results/skyfall-live-eval/tasks-modes-slice.json"
CONFIG = Path(os.environ.get("SKYFALL_MODES_CONFIG") or (Path.home() / ".capy/work/skydive-modes/config.json"))
MODES = ("local", "hybrid", "cloud")


def _load_live_eval():
    spec = importlib.util.spec_from_file_location(
        "skyfall_run_live_eval",
        ROOT / "results/skyfall-live-eval/run_live_eval.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def idle_seconds() -> float:
    """Seconds since Tenghu last touched the keyboard or trackpad."""
    out = subprocess.run(["ioreg", "-c", "IOHIDSystem"], capture_output=True, text=True)
    for line in out.stdout.splitlines():
        if "HIDIdleTime" in line:
            try:
                return int(line.split("=")[-1].strip()) / 1e9
            except ValueError:
                break
    return 0.0


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return round(ordered[idx], 1)


def ensure_config(config_path: Path | None = None):
    path = config_path or CONFIG
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(json.dumps({
            "mode": "hybrid",
            "local_model": "~/.capy/work/skyfall-models/MiniCPM4-0.5B-Q4_K_M.gguf",
            "local_port": 18181,
            "cloud_base_url": "http://127.0.0.1:3425/v1",
            "cloud_model": "prime-inference/PrimeIntellect/INTELLECT-4-free",
        }, indent=2))


def plan_only(modes: list[str]) -> dict:
    from harness.skyfall_modes import PlannerStats, build_planner, load_config

    ensure_config()
    cfg = load_config(CONFIG)
    spec = json.loads(TASKS.read_text(encoding="utf-8"))
    out = {"slice": str(TASKS), "modes": {}}
    for mode in modes:
        rows = []
        for task in spec["tasks"]:
            stats = PlannerStats()
            planner = build_planner(mode, {**cfg, "mode": mode}, stats=stats)
            started = time.perf_counter()
            plan = planner.plan(task["instruction"])
            wall_ms = round((time.perf_counter() - started) * 1000.0, 1)
            rows.append({
                "id": task["id"], "instruction": task["instruction"],
                "planned": plan is not None,
                "source": plan.source if plan is not None else "unplanned",
                "steps": len(plan.steps) if plan is not None else 0,
                "planner_calls": stats.model_calls,
                "planner_network": stats.network_calls > 0,
                "planner_backends": stats.backends,
                "planner_ms": stats.ms,
                "wall_ms": wall_ms,
                "steps_preview": ([(s.action, s.app or s.target or s.text)
                                   for s in plan.steps] if plan is not None else []),
            })
            print(f"[{mode}] {task['id']}: {rows[-1]['source']} calls {stats.model_calls} "
                  f"net {rows[-1]['planner_network']} {wall_ms} ms")
        out["modes"][mode] = {
            "tasks": rows,
            "planned_rate": round(sum(r["planned"] for r in rows) / len(rows), 3),
            "model_calls_total": sum(r["planner_calls"] for r in rows),
            "network_tasks": sum(r["planner_network"] for r in rows),
            "wall_ms_p50": _pct([r["wall_ms"] for r in rows], 0.5),
            "wall_ms_p95": _pct([r["wall_ms"] for r in rows], 0.95),
        }
    path = ROOT / "results/skyfall-modes-plan.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", path)
    return out


def live(modes: list[str], *, config_path: Path | None = None,
         output: Path | None = None, runs_dir_name: str = "skyfall-modes-runs") -> dict:
    cfg_path = config_path or CONFIG
    ensure_config(cfg_path)
    R = _load_live_eval()
    spec = json.loads(TASKS.read_text(encoding="utf-8"))
    setup = spec.get("setup") or {}
    bindings_default = setup.get("windows") or {}
    runs_root = ROOT / "results" / runs_dir_name
    runs_root.mkdir(parents=True, exist_ok=True)
    live_path = output or (ROOT / "results/skyfall-modes-live.json")
    out = {"slice": str(TASKS), "modes": {}}
    if live_path.exists():
        try:
            prior = json.loads(live_path.read_text(encoding="utf-8"))
            if isinstance(prior, dict) and isinstance(prior.get("modes"), dict):
                out["modes"] = prior["modes"]
        except ValueError:
            pass
    idle_min = int(os.environ.get("SKYFALL_LIVE_MIN_IDLE", "300"))
    idle = idle_seconds()
    print(f"idle before live pass: {idle:.0f} s (gate {idle_min} s)")
    if idle < idle_min:
        raise SystemExit(f"screen busy: idle {idle:.0f} s < {idle_min} s; live pass not started")
    readable = R.wake_display()
    print(f"session readable after wake: {readable}")
    if not readable:
        raise SystemExit("session not readable after bounded wake wait")
    before = R.frontmost()
    print(f"frontmost before pass: {before!r}")
    for mode in modes:
        setup_report = R.prepare_start_state(setup)
        runs_dir = runs_root / mode
        runs_dir.mkdir(parents=True, exist_ok=True)
        existing = out["modes"].get(mode)
        if (isinstance(existing, dict) and isinstance(existing.get("tasks"), int)
                and not existing.get("partial")
                and existing.get("tasks", 0) >= len(spec["tasks"])):
            print(f"[{mode}] already complete ({existing.get('tasks')} tasks)")
            continue
        if isinstance(existing, dict) and isinstance(existing.get("tasks"), list):
            existing = {**existing, "rows": existing["tasks"]}
            existing.pop("tasks", None)
            out["modes"][mode] = existing
        prior_rows = existing.get("rows") if isinstance(existing, dict) else []
        prior_rows = prior_rows if isinstance(prior_rows, list) else []
        # a task that merely timed out waiting for the screen lock is retried
        rows = [r for r in prior_rows if isinstance(r, dict)
                and not (r.get("status") == "error" and "timed out" in (r.get("reason") or ""))]
        done_ids = {r.get("id") for r in rows}
        restore_failures = list((out["modes"].get(mode) or {}).get("restore_failures") or [])
        stopped_for_owner = None
        todo = [t for t in spec["tasks"] if t["id"] not in done_ids]
        if not todo:
            print(f"[{mode}] already complete ({len(rows)} tasks)")
            continue
        for task_index, task in enumerate(todo):
            if task_index:
                R.reset_document_between_tasks(setup)
            if task.get("prepare_state"):
                R.prepare_task_state(setup, str(task["prepare_state"]))
            bindings = R.bindings_for(task, bindings_default)
            if not R.wake_display():
                raise SystemExit("session not readable before task")
            started = time.perf_counter()
            try:
                proc = subprocess.run(
                    [sys.executable, "-m", "harness.skyfall_agent", task["instruction"],
                     "--live", "--min-idle", "0", "--json", "--flows", "none",
                     "--mode", mode, "--config", str(cfg_path), "--budget", "180",
                     *R.window_args(bindings)],
                    cwd=ROOT, capture_output=True, text=True, timeout=300)
                stdout, stderr = proc.stdout, proc.stderr
            except subprocess.TimeoutExpired as exc:
                stdout = (exc.stdout or b"").decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
                stderr = (exc.stderr or b"").decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            wall = time.perf_counter() - started
            try:
                payload = json.loads(stdout)
            except Exception:  # noqa: BLE001
                payload = {"status": "error", "instruction": task["instruction"],
                           "steps": [], "reason": "agent timed out or unparseable output",
                           "stdout": stdout, "stderr": stderr}
            payload["wall_seconds"] = round(wall, 2)
            (runs_dir / f"{task['id']}.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            steps = payload.get("steps") or []
            lats = [float(s["ms"]) for s in steps if s.get("ms") is not None]
            rec = {
                "id": task["id"], "instruction": task["instruction"],
                "status": payload.get("status"),
                "success": payload.get("status") == "done",
                "steps_verified": sum(1 for s in steps if s.get("verified")),
                "steps_expected": len(task.get("steps") or []),
                "step_ms": lats,
                "plan_source": payload.get("plan_source"),
                "planner_calls": payload.get("planner_calls", 0),
                "planner_network": payload.get("planner_network", False),
                "planner_backends": payload.get("planner_backends", []),
                "planner_ms": payload.get("planner_ms", []),
                "reason": payload.get("reason", ""),
                "wall_seconds": payload["wall_seconds"],
            }
            rows.append(rec)
            out["modes"][mode] = {"rows": rows, "partial": True}
            live_path.write_text(
                json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[{mode}] {rec['id']}: {rec['status']} steps {rec['steps_verified']}/"
                  f"{rec['steps_expected']} calls {rec['planner_calls']} "
                  f"net {rec['planner_network']} wall {rec['wall_seconds']}s "
                  f"src {rec['plan_source']}")
            if rec["reason"]:
                print(f"    reason: {rec['reason']}")
            after = R.frontmost()
            if before and before.lower() not in after.lower():
                restore = R.activate_app(before)
                if not restore["restored"]:
                    restore_failures.append({"after_task": task["id"], "wanted": before})
        R.cleanup_pass(setup, setup_report)
        step_ms = [ms for r in rows for ms in r["step_ms"]]
        out["modes"][mode] = {
            "rows": rows,
            "successes": sum(1 for r in rows if r["success"]),
            "tasks": len(rows),
            "stopped_for_owner": stopped_for_owner,
            "steps_verified": sum(r["steps_verified"] for r in rows),
            "steps_planned": sum(r["steps_expected"] for r in rows),
            "step_ms_p50": _pct(step_ms, 0.5),
            "step_ms_p95": _pct(step_ms, 0.95),
            "model_calls_total": sum(r["planner_calls"] for r in rows),
            "network_tasks": sum(1 for r in rows if r["planner_network"]),
            "wall_seconds_total": round(sum(r["wall_seconds"] for r in rows), 2),
            "restore_failures": restore_failures,
        }
        live_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", live_path)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--modes", default=",".join(MODES))
    ap.add_argument("--plan-only", action="store_true")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--config", default=None, help="Skyfall config JSON for the subprocess")
    ap.add_argument("--output", default=None, help="live results JSON path")
    ap.add_argument("--runs-root", default="skyfall-modes-runs",
                    help="directory under results/ for per-task payloads")
    args = ap.parse_args(argv)
    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    if args.live:
        live(modes,
             config_path=Path(args.config).expanduser() if args.config else None,
             output=Path(args.output).expanduser() if args.output else None,
             runs_dir_name=args.runs_root)
    else:
        plan_only(modes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
