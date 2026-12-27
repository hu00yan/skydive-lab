#!/usr/bin/env python3
"""Run the skydive agent on a slice of the public macbench suite.

macbench (LocalKinAI/macbench, MIT) defines each task as tasks/<id>/{task.json,
setup.sh, eval.sh}. The official Go runner is agent-agnostic: setup -> agent
invocation with the prompt -> eval, and eval.sh's exit status is the only
grade. This runner mirrors that sequence for our agent
(`python -m harness.skyfall_agent <prompt> --live --planner-model ...`) and
takes the screen lease via capyres for each task.

    python3 experiments/macbench_eval.py --slice results/macbench.slice.json
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MACBENCH = Path(os.environ.get("MACBENCH_ROOT", Path.home() / ".capy/work/bench/macbench"))
HOLDER = os.environ.get("MACBENCH_HOLDER", "macbench-agent")
PLANNER_MODEL = os.environ.get("MACBENCH_PLANNER_MODEL",
                               "opencode-zen-free/deepseek-v4.1-flash-free")


def run(cmd: list[str], *, timeout: float, cwd: Path | None = None) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              cwd=str(cwd) if cwd else None)
        out = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
        return proc.returncode, out[-4000:]
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or "") + (exc.stderr or "") if isinstance(exc.stdout, str) else ""
        return 124, f"timeout after {timeout:.0f}s\n{out[-2000:]}"


def hid_idle_seconds() -> float | None:
    try:
        out = subprocess.run(["ioreg", "-c", "IOHIDSystem"], capture_output=True, text=True,
                             timeout=10).stdout
    except Exception:  # noqa: BLE001
        return None
    for line in out.splitlines():
        if "HIDIdleTime" in line:
            try:
                return int(line.split("=")[-1].strip()) / 1e9
            except ValueError:
                return None
    return None


def capyres(*args: str, timeout: float = 60.0) -> tuple[int, str]:
    return run(["capyres", *args], timeout=timeout)


def acquire_screen(owner_away: bool, wait_s: float) -> dict:
    deadline = time.time() + wait_s
    while True:
        argv = ["acquire", "screen", "--holder", HOLDER, "--ttl", "150"]
        if owner_away:
            argv.append("--owner-away")
        code, out = capyres(*argv)
        if code == 0:
            return {"ok": True, "out": out.strip()}
        if "OWNER_ACTIVE" in out:
            return {"ok": False, "owner_active": True, "out": out.strip()}
        if time.time() >= deadline:
            return {"ok": False, "out": out.strip()}
        time.sleep(3.0)


def renew_screen() -> None:
    capyres("renew", "screen", "--holder", HOLDER, "--ttl", "150")


def release_screen() -> None:
    capyres("release", "screen", "--holder", HOLDER)


def strip_hints(prompt: str) -> str:
    """Remove the benchmark's `cerebellum ...` fast-path hints from a prompt."""
    import re

    text = re.sub(r"\([^()]*cerebellum[^()]*\)", "", prompt)
    parts = re.split(r"(?<=[.!?])\s+", text)
    kept = [part for part in parts if "cerebellum" not in part.lower()]
    return re.sub(r"\s+", " ", " ".join(kept)).strip()


def load_tasks(slice_path: Path) -> list[dict]:
    raw = json.loads(slice_path.read_text(encoding="utf-8"))
    ids = raw["tasks"] if isinstance(raw, dict) else raw
    out = []
    for tid in ids:
        d = MACBENCH / "tasks" / tid
        task = json.loads((d / "task.json").read_text(encoding="utf-8"))
        task["_dir"] = str(d)
        out.append(task)
    return out


def run_agent(task: dict, *, budget: float, planner_model: str,
              agent_timeout: float, planner_max_tokens: int = 3000,
              prompt: str | None = None) -> dict:
    argv = [sys.executable, "-m", "harness.skyfall_agent",
            task["prompt"] if prompt is None else prompt,
            "--live", "--min-idle", "0", "--json", "--flows", "none",
            "--planner-model", planner_model,
            "--planner-max-tokens", str(planner_max_tokens),
            "--max-replans", "2",
            "--budget", str(budget), "--lock-timeout", "120"]
    started = time.perf_counter()
    code, out = run(argv, timeout=agent_timeout, cwd=ROOT)
    wall = round(time.perf_counter() - started, 1)
    parsed = None
    text = out.strip()
    start = text.find("{")
    if start >= 0:
        try:
            parsed, _end = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError:
            parsed = None
    return {"rc": code, "wall_s": wall, "out": out[-3000:], "result": parsed}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--slice", default=str(ROOT / "results/macbench.slice.json"))
    ap.add_argument("--out", default=None)
    ap.add_argument("--planner-model", default=PLANNER_MODEL)
    ap.add_argument("--planner-max-tokens", type=int, default=3000)
    ap.add_argument("--strip-hints", action="store_true",
                    help="remove the benchmark's cerebellum fast-path hint text")
    ap.add_argument("--task-timeout", type=float, default=480.0)
    ap.add_argument("--budget", type=float, default=450.0)
    ap.add_argument("--owner-away", action="store_true",
                    help="the owner handed the Mac over: allow acquisition while idle")
    ap.add_argument("--wait-lease", type=float, default=180.0)
    ap.add_argument("--wait-idle", type=float, default=0.0,
                    help="before each task, wait this long for the owner to be idle")
    ap.add_argument("--min-idle", type=float, default=60.0,
                    help="refuse to touch the screen while the owner was active this recently")
    ap.add_argument("--only", default="", help="comma separated task ids to run from the slice")
    args = ap.parse_args(argv)

    tasks = load_tasks(Path(args.slice))
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        tasks = [t for t in tasks if t["id"] in wanted]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = Path(args.out or (ROOT / f"results/macbench-run-{stamp}.json"))
    results: list[dict] = []
    paused = ""

    for task in tasks:
        deadline = time.time() + args.wait_idle
        idle = hid_idle_seconds()
        while idle is not None and idle < args.min_idle and time.time() < deadline:
            time.sleep(5.0)
            idle = hid_idle_seconds()
        if idle is not None and idle < args.min_idle and not args.owner_away:
            paused = f"owner active (idle {idle:.1f}s < {args.min_idle:.0f}s); stopped before {task['id']}"
            break
        lease = acquire_screen(args.owner_away or bool(args.owner_away), args.wait_lease)
        if not lease.get("ok"):
            paused = f"screen lease refused before {task['id']}: {lease.get('out','')[:200]}"
            break
        try:
            task_dir = Path(task["_dir"])
            setup_rc, setup_out = run(["bash", "setup.sh"], timeout=120, cwd=task_dir)
            renew_screen()
            prompt_used = strip_hints(task["prompt"]) if args.strip_hints else task["prompt"]
            agent = run_agent(task, budget=args.budget, planner_model=args.planner_model,
                              agent_timeout=args.task_timeout,
                              planner_max_tokens=args.planner_max_tokens,
                              prompt=prompt_used)
            renew_screen()
            eval_rc, eval_out = run(["bash", "eval.sh"], timeout=120, cwd=task_dir)
            teardown = task_dir / "teardown.sh"
            if teardown.exists():
                run(["bash", "teardown.sh"], timeout=60, cwd=task_dir)
            passed = eval_rc == 0
            rec = {
                "id": task["id"], "category": task.get("category"),
                "difficulty": task.get("difficulty"), "prompt": task["prompt"],
                "prompt_used": prompt_used,
                "pass": passed, "failed_phase": None if passed else
                ("setup" if setup_rc else ("eval" if agent["rc"] != 0 else "exec")),
                "setup_rc": setup_rc, "setup_out": setup_out[-300:],
                "eval_rc": eval_rc, "eval_out": eval_out[-500:],
                "agent_rc": agent["rc"], "agent_wall_s": agent["wall_s"],
                "agent_status": (agent["result"] or {}).get("status"),
                "plan_source": (agent["result"] or {}).get("plan_source"),
                "steps": [(s.get("action"), s.get("verified"), str(s.get("reason", ""))[:120])
                          for s in (agent["result"] or {}).get("steps", [])],
                "agent_reason": (agent["result"] or {}).get("reason"),
                "agent_out": agent["out"],
            }
            results.append(rec)
            print(f"[{'PASS' if passed else 'FAIL'}] {task['id']} "
                  f"status={rec['agent_status']} rc={agent['rc']} wall={agent['wall_s']}s "
                  f"eval_rc={eval_rc} :: {rec['agent_reason']}", flush=True)
            out_path.write_text(json.dumps({
                "benchmark": "macbench", "slice": str(args.slice),
                "planner_model": args.planner_model, "strip_hints": args.strip_hints,
                "results": results, "paused": paused,
            }, ensure_ascii=False, indent=1), encoding="utf-8")
        finally:
            release_screen()

    passed = sum(1 for r in results if r["pass"])
    summary = {
        "benchmark": "macbench",
        "slice_size": len(tasks),
        "ran": len(results),
        "passed": passed,
        "pass_rate_slice": round(100.0 * passed / len(results), 1) if results else 0.0,
        "pass_rate_strict_379": round(100.0 * passed / 379, 2),
        "paused": paused,
        "planner_model": args.planner_model,
        "strip_hints": args.strip_hints,
        "out": str(out_path),
    }
    out_path.write_text(json.dumps({
        "benchmark": "macbench", "slice": str(args.slice),
        "planner_model": args.planner_model, "strip_hints": args.strip_hints,
        "results": results, "paused": paused, "summary": summary,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    return 0 if not paused else 2


if __name__ == "__main__":
    sys.exit(main())
