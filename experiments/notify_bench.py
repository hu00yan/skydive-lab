#!/usr/bin/env python3
"""AX notification latency and reliability, against a change we cause.

A Finder view flip (AXPress on the `list view` / `icon view` radio) is the
caused change. Timing starts immediately before AXUIElementPerformAction and
the CFRunLoop is pumped the instant it returns -- no sleep in the measured
path. One trial records:

    press_ms      AXPress call duration
    first_ms      AXPress return -> first callback timestamp
    settle_ms     AXPress return -> last callback of the burst
    events        raw callbacks in the burst (not capped)
    verified      the radio's AXValue (or the tree shape) really changed

Three arms: main (app + window registrations, 256-event buffer), capped
(16-event buffer), app-only (no per-window registrations). Then a few full
tree reads to derive the poll baseline. See docs/notify-prereg.md for the
predictions, frozen before this ran.

    python3 experiments/notify_bench.py --foreground --min-idle 0
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness.driver_macos import MacDriver  # noqa: E402
from harness.pins import label_of, window  # noqa: E402
from harness.skyfall_notify import DEFAULT_NOTIFICATIONS, NotificationStream  # noqa: E402

OUT = ROOT / "results/notify-bench.json"
MD = ROOT / "results/notify-bench.md"
LOCK = Path.home() / ".capy/locks/screen.lock"
WORK = Path("/tmp/skydive-live")
FILES = ("alpha.txt", "bravo.txt", "charlie.txt")
ACTIONS = ("list view", "icon view")

PREDICTIONS = {
    "P1_latency_p50_ms": [0.1, 5.0],
    "P1_latency_p95_ms_max": 25.0,
    "P2_missed": 0,
    "P3_burst_events_median": [20, 150],
    "P3_burst_span_p50_ms_max": 10.0,
    "P4_cap": 16,
    "P4_cap_drops_but_detects": True,
    "P5_app_only_receives": True,
    "P6_tree_read_p50_ms": [800, 1500],
    "P6_poll_interval_s": 0.4,
}


def pct(values, q: float):
    if not values:
        return None
    xs = sorted(values)
    return round(xs[min(len(xs) - 1, max(0, int(round(q * (len(xs) - 1)))))], 3)


@contextlib.contextmanager
def screen_lock(path: Path = LOCK, wait: float = 600.0):
    """The crew's screen lock, taken with flock(2) (same file the flock CLI uses)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")
    deadline = time.time() + wait
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.time() > deadline:
                handle.close()
                raise TimeoutError(f"screen lock {path} busy for {wait}s")
            time.sleep(0.2)
    try:
        yield
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def ensure_window(driver: MacDriver, app: str, title: str) -> int:
    """The fixture window exists and (when foreground) the app is up."""
    try:
        pid = driver.ax.pid_named(app)
        if pid is None:
            raise LookupError(app)
        window(driver.ax, driver.ax.app(pid), title, tries=2, pause=0.2)
        return pid
    except LookupError:
        folder = WORK / "Hybrid Folder"
        folder.mkdir(parents=True, exist_ok=True)
        for name in FILES:
            (folder / name).write_text("x\n")
        subprocess.run(["open", "-g", str(folder)], check=False, timeout=20)
        time.sleep(2.0)
        pid = driver.ax.pid_named(app)
        if pid is None:
            raise LookupError(f"{app} is not running")
        window(driver.ax, driver.ax.app(pid), title, tries=10, pause=0.3)
        return pid


def walk_window(ax, app: str, title: str, max_depth: int = 12):
    """(role, label, handle) for every node under the window, in tree order."""
    pid = ax.pid_named(app)
    if pid is None:
        raise LookupError(f"no running application named {app!r}")
    root, name = window(ax, ax.app(pid), title)
    nodes = []
    stack = [(root, 0)]
    while stack:
        element, depth = stack.pop()
        role, label = label_of(ax, element)
        nodes.append((role, label, element))
        if depth < max_depth:
            for kid in reversed(ax.children(element)):
                stack.append((kid, depth + 1))
    return nodes, name


def radio_handles(nodes) -> dict:
    return {label.lower(): element for role, label, element in nodes if role == "radio"}


def selected(ax, element):
    value = ax.attr(element, "AXValue")
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes")
    return None


def resolve_controls(driver: MacDriver, args):
    """One walk of the window -> radio handles + a shape fingerprint."""
    started = time.perf_counter()
    nodes, _name = walk_window(driver.ax, args.app, args.window)
    ms = round((time.perf_counter() - started) * 1000.0, 1)
    controls = radio_handles(nodes)
    shape = tuple((role, label) for role, label, _ in nodes)
    return controls, shape, ms


def one_trial(driver: MacDriver, args, stream: NotificationStream, target: str,
              controls: dict, shape: tuple):
    """AXPress one view radio and time the notification burst.

    The radio handles are kept across trials; they are only re-resolved when a
    handle stops answering. That keeps the measured path free of tree walks.
    """
    ax = driver.ax
    trial: dict = {"action": target}

    strays = stream.settle(timeout=0.3, idle_ms=40)
    if strays:
        trial["stray_before"] = sum(c.events for c in strays)

    if not controls or all(v is None for v in (selected(ax, el) for el in controls.values())):
        controls, shape, walk_ms = resolve_controls(driver, args)
        trial["rewalk_ms"] = walk_ms
    before = {name: selected(ax, el) for name, el in controls.items()}
    element = controls.get(target)
    if element is None:
        trial["excluded"] = f"no radio {target!r}"
        return trial, controls, shape
    trial["before"] = before

    t0 = time.perf_counter()
    err = ax.perform(element, "AXPress")
    t1 = time.perf_counter()
    trial["press_ms"] = round((t1 - t0) * 1000.0, 3)
    trial["ax_err"] = int(err)
    if err != 0:
        trial["excluded"] = f"AXPress error {err}"
        return trial, controls, shape

    change = stream.wait_change(timeout=args.timeout)
    t2 = time.perf_counter()
    trial["wait_ms"] = round((t2 - t1) * 1000.0, 3)
    if change is not None:
        trial.update(first_ms=round((change.first - t1) * 1000.0, 3),
                     settle_ms=round((change.last - t1) * 1000.0, 3),
                     burst_span_ms=round(change.span_ms, 3),
                     events=change.events, stored=change.stored,
                     burst_seq=change.seq, names=dict(change.names))
    else:
        trial["first_ms"] = None

    after = {name: selected(ax, el) for name, el in controls.items()}
    if all(v is None for v in after.values()):
        controls, shape2, walk_ms = resolve_controls(driver, args)
        trial["rewalk_ms"] = walk_ms
        after = {name: selected(ax, el) for name, el in controls.items()}
        shape2_differs = shape2 != shape
        shape = shape2
    else:
        shape2_differs = None
    trial["after"] = after
    if any(v is not None for v in before.values()) and any(v is not None for v in after.values()):
        trial["verify"] = "radio_value"
        trial["verified"] = bool(after.get(target) is True and before.get(target) is not True)
    else:
        controls, shape2, walk_ms = resolve_controls(driver, args)
        trial["verify"] = "tree_shape"
        trial["verified"] = shape2_differs if shape2_differs is not None else shape2 != shape
    if not trial["verified"] and "excluded" not in trial:
        trial["excluded"] = "UI did not change"
    return trial, controls, shape


def summarize(trials: list[dict], stream: NotificationStream) -> dict:
    verified = [t for t in trials if t.get("verified")]
    got = [t for t in verified if t.get("first_ms") is not None]
    missed = [t for t in verified if t.get("first_ms") is None]
    lat = [t["first_ms"] for t in got]
    settle = [t["settle_ms"] for t in got]
    events = [t["events"] for t in got]
    spans = [t["burst_span_ms"] for t in got]
    referenced = {t.get("burst_seq") for t in got}
    extra = [c.seq for c in stream.changes if c.seq not in referenced]
    return {
        "trials": len(trials),
        "verified": len(verified),
        "excluded": [{"i": i, "action": t.get("action"), "why": t.get("excluded")}
                     for i, t in enumerate(trials) if t.get("excluded")],
        "missed": len(missed),
        "latency_ms": {"p50": pct(lat, 0.50), "p95": pct(lat, 0.95),
                       "min": round(min(lat), 3) if lat else None,
                       "max": round(max(lat), 3) if lat else None},
        "burst_end_ms": {"p50": pct(settle, 0.50), "p95": pct(settle, 0.95),
                         "max": round(max(settle), 3) if settle else None},
        "burst": {"events_p50": pct(events, 0.50), "events_p95": pct(events, 0.95),
                  "events_min": min(events) if events else None,
                  "events_max": max(events) if events else None,
                  "span_ms_p50": pct(spans, 0.50), "span_ms_p95": pct(spans, 0.95)},
        "stored_p50": pct([t["stored"] for t in got], 0.50),
        "press_ms_p50": pct([t["press_ms"] for t in trials if "press_ms" in t], 0.50),
        "one_burst_per_change": len(extra) == 0 and len(missed) == 0,
        "extra_bursts": len(extra),
        "stray_bursts": [t["stray_before"] for t in trials if t.get("stray_before")],
        "stream": stream.stats(),
        "trials_raw": trials,
    }


def run_arm(driver: MacDriver, args, *, targets, cap: int, n: int) -> dict:
    pid = driver.ax.pid_named(args.app)
    stream = NotificationStream(pid, ax=driver.ax, targets=targets, cap=cap,
                                quiet_ms=args.quiet_ms).start()
    registration = {"added": len(stream.added), "refused": len(stream.refused),
                    "refused_list": sorted(stream.refused),
                    "added_names": sorted({x.split(":", 1)[1] for x in stream.added})}
    controls, shape, walk_ms = resolve_controls(driver, args)
    registration["initial_walk_ms"] = walk_ms
    trials = []
    for i in range(n):
        trial, controls, shape = one_trial(driver, args, stream,
                                             ACTIONS[i % len(ACTIONS)], controls, shape)
        trials.append(trial)
    stream.settle(timeout=0.3, idle_ms=40)
    summary = summarize(trials, stream)
    stream.stop()
    summary["registration"] = registration
    return summary


def measure(driver: MacDriver, args) -> dict:
    ensure_window(driver, args.app, args.window)
    record: dict = {
        "app": args.app, "window": args.window,
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "notifications": len(DEFAULT_NOTIFICATIONS),
        "quiet_ms": args.quiet_ms, "timeout_s": args.timeout,
        "predictions": PREDICTIONS,
    }
    record["main"] = run_arm(driver, args, targets=("app", "windows"), cap=args.cap, n=args.trials)
    print(f"main: {record['main']['verified']} verified, {record['main']['missed']} missed, "
          f"p50 {record['main']['latency_ms']['p50']} ms", flush=True)

    record["capped"] = run_arm(driver, args, targets=("app", "windows"),
                               cap=args.cap_size, n=args.cap_trials)
    print(f"capped({args.cap_size}): {record['capped']['verified']} verified, "
          f"missed {record['capped']['missed']}", flush=True)

    record["app_only"] = run_arm(driver, args, targets=("app",), cap=args.cap,
                                 n=args.app_only_trials)
    print(f"app-only: {record['app_only']['verified']} verified, "
          f"missed {record['app_only']['missed']}", flush=True)

    reads = []
    for _ in range(args.reads):
        started = time.perf_counter()
        driver.elements(app=args.app, depth=12, limit=3000)
        reads.append(round((time.perf_counter() - started) * 1000.0, 1))
    read_p50 = pct(reads, 0.50)
    interval_ms = PREDICTIONS["P6_poll_interval_s"] * 1000.0
    record["poll"] = {
        "basis": "derived from measured read cost; not a live poll run",
        "interval_s": PREDICTIONS["P6_poll_interval_s"],
        "read_ms": reads, "read_ms_p50": read_p50,
        "derived_detection_ms_mean": round(interval_ms / 2 + read_p50, 1) if read_p50 else None,
        "derived_detection_ms_at_interval": round(interval_ms + read_p50, 1) if read_p50 else None,
        "versus_notify_p50": (round(interval_ms / 2 + read_p50 - record["main"]["latency_ms"]["p50"], 1)
                              if read_p50 and record["main"]["latency_ms"]["p50"] is not None else None),
    }
    record["checks"] = check(record)
    return record


def check(record: dict) -> dict:
    main, capped, app_only, poll = (record["main"], record["capped"],
                                    record["app_only"], record["poll"])
    lat = main["latency_ms"]
    p50, p95 = lat["p50"], lat["p95"]
    burst = main["burst"]
    out = {
        "P1_p50_in_range": p50 is not None and 0.1 <= p50 <= 5.0,
        "P1_p50_below_prior_13ms": p50 is not None and p50 < 13.2,
        "P1_p95_le_25ms": p95 is not None and p95 <= 25.0,
        "P2_zero_missed": main["missed"] == 0,
        "P3_one_burst_per_change": bool(main["one_burst_per_change"]),
        "P3_burst_events_median_in_range": burst["events_p50"] is not None and 20 <= burst["events_p50"] <= 150,
        "P3_burst_span_p50_le_10ms": burst["span_ms_p50"] is not None and burst["span_ms_p50"] <= 10.0,
        "P4_cap_drops_but_detects": bool(capped["verified"] > 0 and capped["missed"] == 0
                                         and capped["stored_p50"] is not None
                                         and capped["stored_p50"] <= PREDICTIONS["P4_cap"]
                                         and capped["stream"]["dropped"] > 0),
        "P5_app_only_receives": bool(app_only["verified"] > 0 and app_only["missed"] == 0),
        "P5_some_refused": bool(main["registration"]["refused"] > 0),
        "P6_read_p50_in_range": poll["read_ms_p50"] is not None and 800 <= poll["read_ms_p50"] <= 1500,
    }
    return out


def render(record: dict) -> str:
    m, c, a, p = record["main"], record["capped"], record["app_only"], record["poll"]
    lines = [
        "# AX notification stream — measured 2026-12-25 (Asia/Shanghai)",
        "",
        f"Target: {record['app']} window `{record['window']}`, change = AXPress on the view radio. "
        f"{record['notifications']} notification names registered; coalescing quiet {record['quiet_ms']} ms; "
        f"timeout {record['timeout_s']} s. Run started {record['started']}.",
        "",
        "## Latency (measured)",
        "",
        "| arm | trials | verified | excluded | missed | latency p50 | p95 | min | max | burst end p50 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for arm_id, arm in (("main (app+window, cap 256)", m), ("capped (cap %d)" % record["predictions"]["P4_cap"], c),
                        ("app-only", a)):
        lat = arm["latency_ms"]
        lines.append(f"| {arm_id} | {arm['trials']} | {arm['verified']} | {len(arm['excluded'])} | "
                     f"{arm['missed']} | {lat['p50']} ms | {lat['p95']} ms | {lat['min']} ms | "
                     f"{lat['max']} ms | {arm['burst_end_ms']['p50']} ms |")
    lines += [
        "",
        "## Coalescing and the capped buffer (measured)",
        "",
        "| arm | raw callbacks p50 | p95 | min | max | burst span p50 | stored p50 | dropped | one burst per change |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for arm_id, arm in (("main", m), ("capped", c), ("app-only", a)):
        b = arm["burst"]
        lines.append(f"| {arm_id} | {b['events_p50']} | {b['events_p95']} | {b['events_min']} | "
                     f"{b['events_max']} | {b['span_ms_p50']} ms | {arm['stored_p50']} | "
                     f"{arm['stream']['dropped']} | {arm['one_burst_per_change']} |")
    reg = m["registration"]
    lines += [
        "",
        f"AXPress call duration p50: {m['press_ms_p50']} ms (the app-side work happens inside this call; "
        "the latency above is measured from its return).",
        "",
        f"Stray bursts between trials in the main arm: {m['stray_bursts']} "
        "(the first is activity before the timed window; the 1s are a trailing callback that arrives "
        "after the 6 ms quiet window and is therefore a second burst — see P3). "
        f"Extra bursts beyond one per change: {m['extra_bursts']}.",
        "",
        f"Registration: {reg['added']} accepted, {reg['refused']} refused"
        + (f" ({', '.join(reg['refused_list'][:8])}{'…' if len(reg['refused_list']) > 8 else ''})" if reg['refused_list'] else "")
        + ".",
        "",
        "## Poll baseline",
        "",
        f"Full tree read (`driver.elements`, depth 12, limit 3000): {p['read_ms']} ms → p50 {p['read_ms_p50']} ms. "
        f"At a {p['interval_s']} s poll interval the derived detection latency is "
        f"{p['derived_detection_ms_mean']} ms mean ({p['derived_detection_ms_at_interval']} ms at an unlucky phase) — "
        "**derived** from the measured read cost, not a live poll run.",
        "",
        "## Prediction check",
        "",
        "| check | result |",
        "| --- | --- |",
    ]
    for key, ok in record["checks"].items():
        lines.append(f"| `{key}` | {'PASS' if ok else 'FAIL'} |")
    lines += ["", "Per-trial raw rows are in `results/notify-bench.json`.", ""]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", default="Finder")
    ap.add_argument("--window", default="Hybrid Folder")
    ap.add_argument("--trials", type=int, default=24)
    ap.add_argument("--cap-trials", type=int, default=6)
    ap.add_argument("--app-only-trials", type=int, default=4)
    ap.add_argument("--cap", type=int, default=256)
    ap.add_argument("--cap-size", type=int, default=16)
    ap.add_argument("--quiet-ms", type=float, default=6.0)
    ap.add_argument("--timeout", type=float, default=1.0)
    ap.add_argument("--reads", type=int, default=3)
    ap.add_argument("--min-idle", type=float, default=0.0)
    ap.add_argument("--budget", type=float, default=60.0)
    ap.add_argument("--foreground", action="store_true",
                    help="raise the target app while measuring and restore the previous app")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()

    with screen_lock():
        driver = MacDriver(allow_foreground=args.foreground, min_idle=args.min_idle)
        if driver.screen_locked():
            print("screen is locked; no live notification measurement; exit 3", flush=True)
            return 3
        if args.foreground:
            print(f"idle {driver.idle_seconds()}s front {driver.frontmost()!r}", flush=True)
            with driver.foreground(budget=args.budget):
                driver.activate(args.app)
                time.sleep(0.5)
                record = measure(driver, args)
                print(f"restored to {driver.frontmost()!r} after "
                      f"{driver.last_foreground_seconds:.2f}s", flush=True)
        else:
            record = measure(driver, args)

    Path(args.out).write_text(json.dumps(record, indent=1))
    md = Path(args.out).with_suffix(".md")
    md.write_text(render(record))
    print(f"wrote {args.out} and {md}")
    print(json.dumps(record["checks"], indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
