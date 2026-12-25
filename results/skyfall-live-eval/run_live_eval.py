#!/usr/bin/env python3
"""Wave-7 live end-to-end evaluation: one pass over the pre-registered tasks.

Before the first task the runner recreates and verifies the starting state
declared in `tasks.json` (`harness.skyfall_setup.prepare`): scratch folder
contents, one Finder window on the scratch folder in icon view, one empty
plain-text TextEdit document, an empty flow library. A pass that cannot
reproduce that state stops before measuring anything.

Each task runs the CLI live (`--live` takes the screen lock itself; no outer
flock). Finder/TextEdit steps are bound to the named window
(`--window APP=TITLE`), so another window of the app in front is refused
instead of clicked. The display is woken before each task (it may sleep while
the console stays unlocked), and the previously frontmost app is verified
restored after every task. No retries: a failed task is recorded as measured.
"""

from __future__ import annotations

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


def bundle_id(app: str) -> str | None:
    """Bundle id for a display name or a running process name (river-pilot)."""
    safe = app.replace('"', '\\"')
    for script in (f'id of application "{safe}"',
                   'tell application "System Events" to get bundle identifier of '
                   f'first application process whose name is "{safe}"'):
        try:
            out = subprocess.run(["osascript", "-e", script], capture_output=True,
                                 text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            continue
        bid = (out.stdout or "").strip()
        if out.returncode == 0 and bid and " " not in bid:
            return bid
    return None


def activate_app(app: str) -> dict:
    """Bring `app` frontmost with AppleScript (bundle id first) and verify it.

    `open -a river-pilot` returned 0 eleven times without raising the app; an
    activation is only counted when the frontmost app actually changed, and a
    failure is reported instead of assumed.
    """
    attempts: list[dict] = []
    bid = bundle_id(app)
    safe = app.replace('"', '\\"')
    scripts: list[tuple[str, str]] = []
    if bid:
        scripts.append(("bundle", f'tell application id "{bid}" to activate'))
    scripts.append(("name", f'tell application "{safe}" to activate'))
    scripts.append(("system-events",
                    'tell application "System Events" to set frontmost of '
                    f'(first application process whose name is "{safe}") to true'))
    for via, script in scripts:
        try:
            proc = subprocess.run(["osascript", "-e", script], capture_output=True,
                                  text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired) as exc:
            attempts.append({"via": via, "error": f"{type(exc).__name__}: {exc}"})
            continue
        time.sleep(0.4)
        front = frontmost()
        attempts.append({"via": via, "returncode": proc.returncode,
                         "stderr": (proc.stderr or "").strip()[:200], "frontmost": front})
        if app.lower() in front.lower():
            return {"app": app, "restored": True, "via": via, "bundle_id": bid,
                    "attempts": attempts}
    return {"app": app, "restored": False, "bundle_id": bid, "attempts": attempts}


def wake_display() -> None:
    subprocess.run(["caffeinate", "-u", "-t", "1"], timeout=10)
    time.sleep(0.6)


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


def main() -> int:
    spec = json.loads((HERE / "tasks.json").read_text(encoding="utf-8"))
    tasks = spec["tasks"]
    setup = spec.get("setup") or {}
    bindings_default = setup.get("windows") or {}
    RUNS.mkdir(exist_ok=True)
    before = frontmost()
    print(f"frontmost before pass: {before!r}")
    setup_report = prepare_start_state(setup)
    records = []
    restore_failures: list[dict] = []
    stopped: str | None = None
    for task_index, task in enumerate(tasks):
        if task_index:
            reset_document_between_tasks(setup)
        plan_path = RUNS / f"{task['id']}.plan.json"
        plan_path.write_text(json.dumps({"steps": task["steps"]}, ensure_ascii=False),
                             encoding="utf-8")
        bindings = bindings_default if task.get("bind", True) else {}
        wake_display()
        started = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, "-m", "harness.skyfall_agent", task["instruction"],
             "--live", "--min-idle", "0", "--json", "--plan", str(plan_path),
             *window_args(bindings)],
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
        (RUNS / f"{task['id']}.json").write_text(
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

    first_pass = [r for r in records if not r["repeat_of"]]
    agg = {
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
        "restore_failures": restore_failures,
        "stopped": stopped,
    }
    (HERE / "summary.json").write_text(
        json.dumps({"aggregate": agg, "tasks": records}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    print(json.dumps(agg, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
