#!/usr/bin/env python3
"""Wave-7 live end-to-end evaluation: one pass over the pre-registered tasks.

Before the first task the runner recreates and verifies the starting state
declared in the task file (`harness.skyfall_setup.prepare`): scratch folder
contents, one Finder window on the scratch folder in icon view, one empty
plain-text TextEdit document, an empty flow library, and -- when the task file
declares them -- the Preview, Safari, Notes and System Settings windows the
20-task suite adds. A pass that cannot reproduce that state stops before
measuring anything.

Each task runs the CLI live (`--live` takes the screen lock itself; no outer
flock). App steps are bound to the named window (`--window APP=TITLE`), so
another window of the app in front is refused instead of clicked; a task can
override or drop its bindings (`windows`, `bind`). The display is woken before
the pass and before each task (it may sleep while the console stays unlocked),
and after `caffeinate -u` the runner waits (bounded) until an accessibility
tree read succeeds; a session that never becomes readable stops the pass
before measuring. A task may declare a `prepare_state` the runner restores
before it (the pre-registered start state of the 10 extra tasks). The
previously frontmost app is verified restored after every task, and windows
this pass created are closed at the end. No retries: a failed task is
recorded as measured.

    python3 results/skyfall-live-eval/run_live_eval.py                # tasks.json
    python3 results/skyfall-live-eval/run_live_eval.py --tasks tasks20.json
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"


def frontmost() -> str:
    out = subprocess.run(
        ["osascript", "-e",
         'tell application "System Events" to get name of first application process '
         'whose frontmost is true'],
        capture_output=True, text=True, timeout=20)
    return out.stdout.strip()


def activate_app(app: str) -> dict:
    """Bring `app` frontmost via the driver's verified activation chain."""
    from harness.driver_macos import activate_app as verified_activate

    out = verified_activate(app)
    front = frontmost()
    return {"app": app, "restored": bool(front) and app.lower() in front.lower(),
            "via": out.get("via"), "front": front,
            "attempts": out.get("attempts", [])}


def session_readable() -> bool:
    """A real accessibility read of the frontmost app element (not AppleScript)."""
    from harness.driver_macos import CtypesAX

    try:
        ax = CtypesAX()
        pid = ax.front_pid()
        if pid is None:
            return False
        return bool(ax.attr(ax.app(pid), "AXTitle"))
    except Exception:  # noqa: BLE001 - not readable yet
        return False


def wake_display(timeout: float = 10.0) -> bool:
    """Wake the display and wait, bounded, until a tree read actually succeeds."""
    subprocess.run(["caffeinate", "-u", "-t", "1"], timeout=10)
    deadline = time.time() + timeout
    while True:
        if session_readable():
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.2)


def p50(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[len(ordered) // 2], 1)


def window_args(bindings: dict[str, str]) -> list[str]:
    out: list[str] = []
    for app, title in (bindings or {}).items():
        if title:
            out += ["--window", f"{app}={title}"]
    return out


def bindings_for(task: dict, default: dict[str, str]) -> dict[str, str]:
    """Global window bindings, a per-task override, or none when `bind` is false."""
    bindings = dict(default) if task.get("bind", True) else {}
    for app, title in (task.get("windows") or {}).items():
        bindings[app] = title
    return bindings


def resolve_tasks_path(raw: str) -> Path:
    path = Path(raw)
    if path.is_absolute():
        return path
    here = HERE / path
    return here if here.exists() else (Path.cwd() / path).resolve()


def output_paths(tasks_path: Path) -> tuple[Path, Path]:
    stem = tasks_path.stem
    suffix = "" if stem == "tasks" else stem.replace("tasks", "") or stem
    if suffix:
        return HERE / f"runs{suffix}", HERE / f"summary{suffix}.json"
    return RUNS, HERE / "summary.json"


def prepare_start_state(spec: dict) -> dict:
    from harness.driver_macos import MacDriver
    from harness.skyfall_agent import screen_lock
    from harness.skyfall_setup import SetupError, prepare

    driver = MacDriver(allow_foreground=True, min_idle=0, probe_capture=False)
    with screen_lock():
        try:
            report = prepare(spec, driver)
        except SetupError as exc:
            print(f"setup FAILED (pass not started): {exc}")
            raise SystemExit(2) from None
    print("setup verified: " + json.dumps(report, ensure_ascii=False))
    return report


def reset_document_between_tasks(spec: dict) -> dict:
    """Put the shared scratch document back to empty before the next task.

    Finder windows and the flow library are left as they are: closing the
    last Finder window is the state E10 measures, and recorded flows must
    survive for the repeated task.
    """
    from harness.driver_macos import MacDriver
    from harness.skyfall_agent import screen_lock
    from harness.skyfall_setup import SetupError, restore_document

    driver = MacDriver(allow_foreground=True, min_idle=0, probe_capture=False)
    with screen_lock():
        try:
            report = restore_document(spec, driver)
        except SetupError as exc:
            print(f"document reset FAILED before next task (pass stopped): {exc}")
            raise SystemExit(2) from None
    print("document reset: " + json.dumps(report, ensure_ascii=False))
    return report


def prepare_task_state(spec: dict, state: str) -> dict:
    """Restore the start state a task declares; setup, never measured."""
    from harness.driver_macos import MacDriver
    from harness.skyfall_agent import screen_lock
    from harness.skyfall_setup import (SetupError, reset_batch, reset_finder_eval,
                                       reset_finder_list, reset_safari,
                                       reset_scroll_lab, reset_settings)

    dispatch = {
        "finder-batch": reset_batch,
        "settings-appearance": reset_settings,
        "finder-eval": reset_finder_eval,
        "finder-list": reset_finder_list,
        "finder-scroll": reset_scroll_lab,
        "safari-index": reset_safari,
    }
    if state not in dispatch:
        print(f"unknown prepare_state {state!r} before task (pass stopped)")
        raise SystemExit(2)
    driver = MacDriver(allow_foreground=True, min_idle=0, probe_capture=False)
    with screen_lock():
        try:
            report = dispatch[state](spec, driver)
        except SetupError as exc:
            print(f"task state {state!r} FAILED (pass stopped): {exc}")
            raise SystemExit(2) from None
    print(f"task state {state}: " + json.dumps(report, ensure_ascii=False))
    return report


def cleanup_pass(spec: dict, setup_report: dict) -> dict:
    from harness.driver_macos import MacDriver
    from harness.skyfall_agent import screen_lock
    from harness.skyfall_setup import cleanup_extra_windows, stop_lab_server

    driver = MacDriver(allow_foreground=True, min_idle=0, probe_capture=False)
    with screen_lock():
        report = cleanup_extra_windows(spec, driver, setup_report.get("apps"))
        if spec.get("lab_server"):
            report["lab_server"] = stop_lab_server()
    print("cleanup: " + json.dumps(report, ensure_ascii=False))
    return report


# A task may wait on the on-device grounder (Gemma load is 13 s, and slower on
# a cold page cache): the CLI's 60 s default budget ran out mid-task on T32.
TASK_BUDGET_S = "240"

NOTIFY_HOST_FILE = Path.home() / ".capy/work/skyfall-eval/notify-host.txt"
LOOPBACK_NOTIFY = "http://127.0.0.1:8791/"


def fresh_notify_steps(steps: list[dict]) -> tuple[list[dict], str | None]:
    """Serve the loopback notification page from a virgin host for this pass.

    Safari keeps the notification decision per host and remembers it forever:
    once 127.0.0.1 has answered the prompt the card never appears again, so
    the task would measure an auto-denied page instead of the permission card.
    `<n>.localhost` resolves to loopback on macOS and the counter moves once
    per pass, so every run asks a fresh origin. The task file is untouched.
    """
    if not any(LOOPBACK_NOTIFY in str(step.get("text") or "") for step in steps):
        return steps, None
    count = 0
    if NOTIFY_HOST_FILE.exists():
        try:
            count = int(NOTIFY_HOST_FILE.read_text().strip() or 0)
        except ValueError:
            count = 0
    count += 1
    NOTIFY_HOST_FILE.parent.mkdir(parents=True, exist_ok=True)
    NOTIFY_HOST_FILE.write_text(str(count))
    host = f"n{count}.localhost"
    out = []
    for step in steps:
        text = step.get("text") or ""
        if LOOPBACK_NOTIFY in text:
            step = {**step, "text": text.replace(LOOPBACK_NOTIFY, f"http://{host}:8791/")}
        out.append(step)
    return out, host


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tasks", default="tasks.json",
                        help="task file inside results/skyfall-live-eval (default tasks.json)")
    parser.add_argument("--runs", default=None, help="override the run directory")
    parser.add_argument("--summary", default=None, help="override the summary file")
    parser.add_argument("--no-cleanup", action="store_true",
                        help="leave the windows this pass opened")
    args = parser.parse_args(argv or [])
    tasks_path = resolve_tasks_path(args.tasks)
    runs_dir, summary_path = output_paths(tasks_path)
    if args.runs:
        runs_dir = Path(args.runs)
    if args.summary:
        summary_path = Path(args.summary)
    spec = json.loads(tasks_path.read_text(encoding="utf-8"))
    tasks = spec["tasks"]
    setup = spec.get("setup") or {}
    bindings_default = setup.get("windows") or {}
    runs_dir.mkdir(parents=True, exist_ok=True)
    readable = wake_display()
    print(f"session readable after wake: {readable}")
    if not readable:
        print("session not readable after bounded wake wait (pass not started)")
        return 2
    before = frontmost()
    print(f"frontmost before pass: {before!r}")
    setup_report = prepare_start_state(setup)
    records = []
    restore_failures: list[dict] = []
    stopped: str | None = None
    for task_index, task in enumerate(tasks):
        if task_index:
            reset_document_between_tasks(setup)
        if task.get("prepare_state"):
            prepare_task_state(setup, str(task["prepare_state"]))
        plan_path = runs_dir / f"{task['id']}.plan.json"
        plan_steps, notify_host = fresh_notify_steps(task["steps"])
        if notify_host:
            print(f"fresh notify origin for {task['id']}: {notify_host}")
        plan_path.write_text(json.dumps({"steps": plan_steps}, ensure_ascii=False),
                             encoding="utf-8")
        bindings = bindings_for(task, bindings_default)
        if not wake_display():
            print("session not readable before task (pass stopped)")
            stopped = "session unreadable"
            break
        started = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, "-m", "harness.skyfall_agent", task["instruction"],
             "--live", "--min-idle", "0", "--json", "--budget", TASK_BUDGET_S,
             "--plan", str(plan_path), *window_args(bindings)],
            cwd=ROOT, capture_output=True, text=True, timeout=300)
        wall = time.perf_counter() - started
        try:
            payload = json.loads(proc.stdout)
        except Exception:  # noqa: BLE001 - keep the raw output for the report
            payload = {"status": "error", "instruction": task["instruction"],
                       "steps": [], "stdout": proc.stdout, "stderr": proc.stderr}
        payload["task_id"] = task["id"]
        payload["repeat_of"] = task.get("repeat_of")
        payload["expected_success"] = task.get("expected_success")
        payload["expected_steps"] = task.get("expected_steps")
        payload["returncode"] = proc.returncode
        payload["wall_seconds"] = round(wall, 2)
        payload["window_bindings"] = bindings
        (runs_dir / f"{task['id']}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        steps = payload.get("steps") or []
        verified = sum(1 for s in steps if s.get("verified"))
        stale = sum(int(s.get("cancelled") or 0) for s in steps)
        lats = [float(s["ms"]) for s in steps if s.get("ms") is not None]
        rec = {
            "id": task["id"], "repeat_of": task.get("repeat_of"),
            "instruction": task["instruction"], "status": payload.get("status"),
            "success": bool(payload.get("status") == "done"),
            "steps_verified": verified, "steps_expected": len(task["steps"]),
            "p50_step_ms": p50(lats), "step_ms": lats, "model_calls": payload.get("calls"),
            "replans": payload.get("replans"), "stale_clicks": stale,
            "verified_ratio": round(verified / len(task["steps"]), 3),
            "plan_source": payload.get("plan_source"),
            "reused": payload.get("reused"), "recorded": payload.get("recorded"),
            "flow_id": payload.get("flow_id"), "reason": payload.get("reason", ""),
            "reason_log": (payload.get("log") or [])[-4:],
            "window_bindings": bindings,
            "prepare_state": task.get("prepare_state"),
            "notify_host": notify_host,
            "wall_seconds": payload["wall_seconds"],
        }
        records.append(rec)
        print(f"{rec['id']}: {rec['status']} steps {verified}/{len(task['steps'])} "
              f"p50 {rec['p50_step_ms']} ms calls {rec['model_calls']} "
              f"replans {rec['replans']} stale {stale} src {rec['plan_source']} "
              f"reused {rec['reused']} wall {rec['wall_seconds']}s")
        if rec["reason"]:
            print(f"    reason: {rec['reason']}")
        if proc.returncode == 3:
            stopped = "console locked"
            break
        after = frontmost()
        if before and before.lower() not in after.lower():
            restore = activate_app(before)
            if restore["restored"]:
                print(f"    frontmost was {after!r}; restored {before!r} via {restore['via']}")
            else:
                restore_failures.append({"after_task": task["id"], "wanted": before,
                                         "attempts": restore["attempts"]})
                print(f"    restore FAILED: frontmost is "
                      f"{(restore['attempts'][-1].get('frontmost') if restore['attempts'] else '?')!r}, "
                      f"wanted {before!r}")

    cleanup = None if args.no_cleanup else cleanup_pass(setup, setup_report)
    first_pass = [r for r in records if not r["repeat_of"]]
    agg = {
        "tasks_file": str(tasks_path),
        "tasks": len(first_pass),
        "successes": sum(1 for r in first_pass if r["success"]),
        "success_rate": round(sum(1 for r in first_pass if r["success"]) / max(1, len(first_pass)), 3),
        "steps_verified": sum(r["steps_verified"] for r in records),
        "steps_planned": sum(r["steps_expected"] for r in records),
        "verification_pass_rate": round(
            sum(r["steps_verified"] for r in records) / max(1, sum(r["steps_expected"] for r in records)), 3),
        "p50_step_ms": p50([ms for r in records for ms in (r.get("step_ms") or [])]),
        "model_calls": sum(r["model_calls"] or 0 for r in records),
        "replans": sum(r["replans"] or 0 for r in records),
        "stale_clicks": sum(r["stale_clicks"] for r in records),
        "setup": setup_report,
        "cleanup": cleanup,
        "restore_failures": restore_failures,
        "stopped": stopped,
    }
    summary_path.write_text(
        json.dumps({"aggregate": agg, "tasks": records}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    print(json.dumps(agg, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
