#!/usr/bin/env python3
"""Does the loop have to ask, or can it be told?

Phase A (notify): an AXObserver is registered on Finder, the run loop is
pumped, and a real state change is caused by an accessibility action
(`AXPress` on the view radio -- a background action, nothing raised, no
pointer). The observation is the time from the action returning to the
notification callback.

Phase B (poll): the same change, the same window, but the loop re-reads the
whole tree every `--interval` seconds and notices only when the fingerprint
differs. The observation is the time from the action to the tick that noticed,
and the cost is every scan it took to get there.

Both phases act only inside TextEdit/Finder on a throwaway folder, restore the
view they changed, and never raise a window.

    python3 experiments/notify_vs_poll.py --interval 0.4
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness.driver_macos import MacDriver  # noqa: E402
from harness.notify import Watcher  # noqa: E402
from harness.elements import Element  # noqa: E402
from harness.pins import Node, scan, window  # noqa: E402

OUT = ROOT / "results/notify-vs-poll.json"


def find(driver, app: str, title: str, role: str, label: str):
    nodes, _ = scan(driver.ax, app, title)
    for node in nodes:
        if node.role == role and node.label.lower() == label.lower():
            return node
    return None


def handle_at(ax, app: str, title: str, path: tuple[int, ...]):
    """The live AX handle at a tree path: identity by position, not by label."""
    pid = ax.pid_named(app)
    node, _name = window(ax, ax.app(pid), title)
    for index in path:
        kids = ax.children(node)
        if index >= len(kids):
            return None
        node = kids[index]
    return node


def press(driver, app: str, title: str, role: str, label: str) -> dict:
    """AXPress one control, located by its path (no pointer, no raise)."""
    node = find(driver, app, title, role, label)
    if node is None:
        return {"ok": False, "why": f"{role}:{label} not in tree"}
    handle = handle_at(driver.ax, app, title, node.path)
    if handle is None:
        return {"ok": False, "why": "path did not resolve"}
    started = time.perf_counter()
    element = Element(node.role, node.label, node.x, node.y, node.w, node.h, "ax", 1.0,
                      {"handle": handle, "app": app})
    receipt = driver.press(element)
    return {"ok": bool(receipt), "ms": round((time.perf_counter() - started) * 1000, 1),
            "at": time.perf_counter(), "receipt": receipt}


def full_signature(driver, app: str) -> tuple[int, float]:
    """The fingerprint the policy would read: the whole window, attributes included."""
    started = time.perf_counter()
    elements = driver.elements(app=app, depth=12, limit=3000)
    ms = (time.perf_counter() - started) * 1000
    return hash(tuple((e.role, e.label, e.x, e.y) for e in elements)), ms


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", default="Finder")
    ap.add_argument("--window", default="Hybrid Folder")
    ap.add_argument("--interval", type=float, default=0.4)
    ap.add_argument("--seconds", type=float, default=8.0)
    ap.add_argument("--min-idle", type=float, default=120.0)
    ap.add_argument("--budget", type=float, default=60.0)
    ap.add_argument("--foreground", action="store_true",
                    help="raise the app first: a window on another Space is invisible "
                         "to both the tree read and AXPress, and this is the realistic "
                         "case (an agent driving the front app)")
    args = ap.parse_args()

    driver = MacDriver(allow_foreground=args.foreground, min_idle=args.min_idle)
    if args.foreground:
        print(f"idle {driver.idle_seconds()}s front {driver.frontmost()!r}", flush=True)
        with driver.foreground(budget=args.budget):
            driver.activate(args.app)
            time.sleep(0.6)
            record = measure(driver, args)
            print(f"restored to {driver.frontmost()!r} after "
                  f"{driver.last_foreground_seconds:.2f}s", flush=True)
        OUT.write_text(json.dumps(record, indent=1))
        return 0
    record = measure(driver, args)
    OUT.write_text(json.dumps(record, indent=1))
    return 0


def measure(driver, args) -> dict:
    ax = driver.ax
    pid = ax.pid_named(args.app)
    if pid is None:
        raise SystemExit(f"{args.app} is not running")
    record: dict = {"app": args.app, "window": args.window, "interval": args.interval,
                    "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

    watcher = Watcher(pid, ax=ax).start()
    record["notifications"] = {"added": len(watcher.added), "refused": len(watcher.refused)}
    events: list[dict] = []
    started = time.perf_counter()
    baseline = set()

    def note(label: str, receipt: dict) -> None:
        events.append({"label": label, "press_ms": receipt.get("ms"),
                       "press_at": receipt.get("at"), "ok": receipt.get("ok")})

    def pump_until(target: float) -> None:
        left = target - (time.perf_counter() - started)
        if left > 0:
            watcher.pump(left)

    # --- phase A: notifications
    pump_until(1.5)
    note("list view", press(driver, args.app, args.window, "radio", "list view"))
    pump_until(4.0)
    note("icon view", press(driver, args.app, args.window, "radio", "icon view"))
    pump_until(args.seconds)
    record["notify"] = {"events": [{"name": e.name, "since": round(e.since, 3)}
                                   for e in watcher.events]}
    record["notify"]["summary"] = watcher.summary()
    for event in events:
        after = [e.since for e in watcher.events
                 if e.since * 1000 + started * 0 >= 0 and e.at >= (event["press_at"] or 0)]
        event["notify_latency_ms"] = round((after[0] - (event["press_at"] - started)) * 1000, 1) \
            if after else None
    record["actions"] = events
    watcher.stop()

    # --- phase B: polling
    ticks, costs, detections = 0, [], []
    signatures = {}
    started = time.perf_counter()
    schedule = [(1.5, "list view"), (4.0, "icon view")]
    pending = list(schedule)
    changed_at: dict[str, float] = {}
    while time.perf_counter() - started < args.seconds:
        tick_at = time.perf_counter()
        signature, ms = full_signature(driver, args.app)
        costs.append(ms)
        ticks += 1
        if tick_at - started >= 1.5 and "list view" in pending:
            pending.remove("list view")
            changed_at["list view"] = (press(driver, args.app, args.window, "radio", "list view")
                                       .get("at") or 0) - started
        if tick_at - started >= 4.0 and "icon view" in pending:
            pending.remove("icon view")
            changed_at["icon view"] = (press(driver, args.app, args.window, "radio", "icon view")
                                       .get("at") or 0) - started
        if signature not in signatures:
            signatures[signature] = tick_at - started
        spent = (time.perf_counter() - tick_at) * 1000
        sleep = args.interval * 1000 - spent
        if sleep > 0:
            time.sleep(sleep / 1000)
    elapsed = time.perf_counter() - started
    for label, at in changed_at.items():
        after = [t for t in signatures.values() if t > at]
        detections.append({"label": label, "change_at": round(at, 3),
                           "detected_at": round(min(after), 3) if after else None,
                           "latency_ms": round((min(after) - at) * 1000, 1) if after else None})
    record["poll"] = {"ticks": ticks, "seconds": round(elapsed, 2),
                      "period_ms": round(elapsed / max(ticks, 1) * 1000, 1),
                      "read_ms_p50": round(sorted(costs)[len(costs) // 2], 1),
                      "read_ms_max": round(max(costs), 1),
                      "duty": round(sum(costs) / 1000 / max(elapsed, 1e-9), 3),
                      "detections": detections}
    print(json.dumps(record, indent=1))
    return record


if __name__ == "__main__":
    sys.exit(main())
