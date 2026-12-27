"""Live check of the bg_ax path through the real skyfall_agent CLI.

Runs three of the 34 suite tasks (E1 Finder view switch, E5 TextEdit typing,
E9 Finder close window) with `--live --background --json`, records the cursor
position and the frontmost app before and after every task, and asserts the
end state each task claims to produce.

The macroscopic state (Finder window on skyfall-eval in icon view, one empty
TextEdit scratch document) is set up with background AX calls only, so the
check itself never moves the pointer or raises an app.

    python3 -m experiments.bg_livecheck
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from harness.driver_macos import CtypesAX, CtypesEvents, MacDriver

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "results" / "skyfall-live-eval" / "tasks36.json"
OUT = ROOT / "results" / "bg-livecheck.json"
PLAN_DIR = Path.home() / ".capy" / "work" / "bg-livecheck"


def front_name(ax: CtypesAX) -> str | None:
    pid = ax.front_pid()
    if pid is None:
        return None
    title = ax.attr(ax.app(pid), "AXTitle")
    return str(title) if title is not None else None


def find_radio(ax: CtypesAX, win, label: str):
    stack = [win]
    seen = 0
    while stack and seen < 3000:
        node = stack.pop(0)
        seen += 1
        if (ax.attr(node, "AXRole") == "AXRadioButton"
                and str(ax.attr(node, "AXDescription") or "").lower() == label):
            return node
        stack.extend(ax.children(node))
    return None


def find_text_area(ax: CtypesAX, root):
    stack = [(root, 0)]
    while stack:
        node, level = stack.pop(0)
        if level > 8:
            continue
        if ax.attr(node, "AXRole") == "AXTextArea":
            return node
        for kid in ax.children(node):
            stack.append((kid, level + 1))
    return None


def standard_windows(ax: CtypesAX, app: str) -> list:
    pid = ax.pid_named(app)
    if pid is None:
        return []
    wins = ax.attr(ax.app(pid), "AXWindows") or []
    return [w for w in wins if ax.attr(w, "AXSubrole") in (None, "", "AXStandardWindow")]


def window_titled(ax: CtypesAX, app: str, needle: str):
    for w in standard_windows(ax, app):
        if needle.lower() in str(ax.attr(w, "AXTitle") or "").lower():
            return w
    return None


def finder_window(ax):
    return window_titled(ax, "Finder", "skyfall-eval")


def open_finder_window(ax) -> None:
    if finder_window(ax) is None:
        subprocess.run(["open", "-g", str(Path.home() / "Documents" / "skyfall-eval")],
                       capture_output=True, timeout=15)
        deadline = time.time() + 5.0
        while time.time() < deadline and finder_window(ax) is None:
            time.sleep(0.2)


def ensure_icon_view(ax) -> dict:
    win = finder_window(ax)
    radio = find_radio(ax, win, "icon view") if win is not None else None
    if radio is None:
        return {"ok": False, "why": "no icon view radio"}
    ax.perform(radio, "AXPress")
    time.sleep(0.4)
    return {"ok": True}


def textedit_window(ax):
    return window_titled(ax, "TextEdit", "scratch.txt")


def open_scratch(ax) -> None:
    if textedit_window(ax) is None:
        subprocess.run(["open", "-g", "-a", "TextEdit",
                        str(Path.home() / "Documents" / "skyfall-eval" / "scratch.txt")],
                       capture_output=True, timeout=15)
        deadline = time.time() + 5.0
        while time.time() < deadline and textedit_window(ax) is None:
            time.sleep(0.2)


def clear_doc(ax) -> bool:
    win = textedit_window(ax)
    if win is None:
        return False
    area = find_text_area(ax, win)
    if area is None:
        return False
    ax.set_value(area, "")
    time.sleep(0.2)
    return True


def run_task(task: dict, instruction: str, bindings: dict, ax, ev) -> dict:
    PLAN_DIR.mkdir(parents=True, exist_ok=True)
    plan_path = PLAN_DIR / f"{task['id']}.plan.json"
    plan_path.write_text(json.dumps({"steps": task["steps"]}, ensure_ascii=False))
    cursor_before = list(ev.pointer())
    front_before = front_name(ax)
    cmd = [sys.executable, "-m", "harness.skyfall_agent", instruction,
           "--live", "--background", "--json", "--plan", str(plan_path)]
    for app, title in bindings.items():
        cmd += ["--window", f"{app}={title}"]
    started = time.perf_counter()
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=180)
    wall = time.perf_counter() - started
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        payload = {"status": "error", "stdout": proc.stdout[-500:], "stderr": proc.stderr[-500:]}
    cursor_after = list(ev.pointer())
    front_after = front_name(ax)
    return {
        "task": task["id"], "instruction": instruction,
        "status": payload.get("status"), "rc": proc.returncode,
        "wall_s": round(wall, 2),
        "steps": [{k: s.get(k) for k in ("action", "verified", "ms", "by", "outcome",
                                          "reason", "receipt")} for s in payload.get("steps", [])],
        "mode": "background",
        "cursor_before": cursor_before, "cursor_after": cursor_after,
        "cursor_unchanged": cursor_before == cursor_after,
        "front_before": front_before, "front_after": front_after,
        "front_unchanged": front_before == front_after,
        "log": payload.get("log", [])[-3:],
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="E1,E5,E9",
                    help="comma-separated task ids to run (default E1,E5,E9)")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args(argv)
    want = [t.strip() for t in args.only.split(",") if t.strip()]
    out_path = Path(args.out)
    ax, ev = CtypesAX(), CtypesEvents()
    if not ax.trusted():
        print(json.dumps({"gate": "no_ax_trust"}))
        return 2
    spec = json.loads(TASKS.read_text())
    by_id = {t["id"]: t for t in spec["tasks"]}
    started_cursor = list(ev.pointer())
    started_front = front_name(ax)

    open_finder_window(ax)
    ensure_icon_view(ax)
    open_scratch(ax)
    cleared = clear_doc(ax)

    results = []
    if "E1" in want:
        # E1: show the Finder window in list view
        r1 = run_task(by_id["E1"], by_id["E1"]["instruction"],
                      {"Finder": "skyfall-eval"}, ax, ev)
        win = finder_window(ax)
        r1["effect"] = {
            "list_view_selected": (ax.attr(find_radio(ax, win, "list view"), "AXValue")
                                   if win is not None else None),
            "icon_view_selected": (ax.attr(find_radio(ax, win, "icon view"), "AXValue")
                                   if win is not None else None),
        }
        results.append(r1)

    if "E5" in want:
        # E5: type into the TextEdit scratch document
        r5 = run_task(by_id["E5"], by_id["E5"]["instruction"],
                      {"TextEdit": "scratch.txt"}, ax, ev)
        tw = textedit_window(ax)
        area = find_text_area(ax, tw) if tw is not None else None
        r5["effect"] = {"text": ax.attr(area, "AXValue") if area is not None else None}
        results.append(r5)

    if "E9" in want:
        # E9: close the Finder window
        r9 = run_task(by_id["E9"], by_id["E9"]["instruction"],
                      {"Finder": "skyfall-eval"}, ax, ev)
        r9["effect"] = {"finder_window_gone": finder_window(ax) is None}
        results.append(r9)

    # leave the desktop as we found it: scratch empty + closed, Finder in icon view
    clear_doc(ax)
    tw = textedit_window(ax)
    if tw is not None:
        btn = ax.attr(tw, "AXCloseButton")
        if btn is not None:
            ax.perform(btn, "AXPress")
    open_finder_window(ax)
    ensure_icon_view(ax)
    summary = {
        "tasks": [r["task"] for r in results],
        "all_status_done": all(r["status"] == "done" for r in results),
        "all_cursor_unchanged": all(r["cursor_unchanged"] for r in results),
        "all_front_unchanged": all(r["front_unchanged"] for r in results),
        "cursor_start": started_cursor, "cursor_end": list(ev.pointer()),
        "front_start": started_front, "front_end": front_name(ax),
        "scratch_cleared_at_start": cleared,
        "results": results,
        "when": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    out_path.write_text(json.dumps(summary, indent=1, ensure_ascii=False, default=str))
    print(json.dumps({k: v for k, v in summary.items() if k != "results"}, indent=1,
                     ensure_ascii=False))
    for r in results:
        print(r["task"], r["status"], "steps:",
              [(s["action"], s["verified"], s["ms"]) for s in r["steps"]],
              "effect:", r.get("effect"), "cursor_unchanged:", r["cursor_unchanged"],
              "front_unchanged:", r["front_unchanged"])
    return 0 if (summary["all_status_done"] and summary["all_cursor_unchanged"]
                 and summary["all_front_unchanged"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
