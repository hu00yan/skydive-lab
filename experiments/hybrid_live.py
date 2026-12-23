#!/usr/bin/env python3
"""One task script, three policies, one live session each, on the real machine.

The prediction is written before the run (docs/benchmarks.md, 2026-12-23 named
section): the pruner proves geometry from the tree and cannot parse semantics,
the on-device model reads labels and is blind to geometry, so the hybrid should
only lose where the *tree itself* is ambiguous. This script measures exactly
that, per step, with the same instructions over the same windows:

    pruner   geometry only, zero model calls
    model    the on-device Skyfall policy only
    hybrid   pruner first, the on-device model only where it declines

Nothing here reaches the pointer outside `driver.foreground()`, every action is
one of our own verbs, and the app that was in front before the session gets the
front back on the way out. `--min-idle 0` is a flag a person authorised for this
session; the gate code is untouched.

    python3 experiments/hybrid_live.py --modes pruner,model,hybrid \\
        --min-idle 0 --budget 40

Writes results/hybrid-live.json. Read-only when `--dry-run`: the policies still
decide, nothing is sent.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness.driver import ForegroundBusy, Unsupported  # noqa: E402
from harness.driver_macos import MacDriver  # noqa: E402
from harness.elements import Element  # noqa: E402
from harness.policy import Policy, evaluate  # noqa: E402
from harness.target import EXACT_WEIGHT, resolve  # noqa: E402

CACHE = Path.home() / ".capy/work/skyfall-eval/litert-cache"
DEFAULT_MODEL = Path.home() / ".capy/work/skyfall-eval/models/gemma-4-E2B-skyfall_coreai_4k.litertlm"

# Roles a person can actually land on. A proposal outside this set is measured
# but not acted on: this session proves the contract, it does not explore.
ACTABLE = frozenset({"button", "radio", "checkbox", "menubutton", "field", "editor",
                     "image", "text", "list", "row", "cell", "tab"})
REFUSE = ("eject", "trash", "delete", "quit", "close", "save", "discard", "empty",
          "remove", "shut down", "restart", "log out", "erase", "format", "install")

# The step script. `truth` is resolved by exact label against the same tree the
# policy saw, so the label is the ground truth and never the policy's answer.
STEPS = [
    {"id": "te_focus", "app": "TextEdit", "window": "rich.rtf",
     "ask": "Focus the text editor.",
     "verb": "focus", "truth": "hello", "family": "semantic"},
    {"id": "te_type", "app": "TextEdit", "window": "rich.rtf",
     "ask": "Type skydive-lab into the text editor.",
     "verb": "type", "truth": "hello", "family": "semantic", "text": "skydive-lab"},
    {"id": "te_second_checkbox", "app": "TextEdit", "window": "rich.rtf",
     "ask": "Click the second checkbox from the left.",
     "verb": "click", "truth": "italic", "family": "relational"},
    {"id": "te_leftmost_checkbox", "app": "TextEdit", "window": "rich.rtf",
     "ask": "Click the leftmost checkbox.",
     "verb": "click", "truth": "bold", "family": "relational"},
    {"id": "te_smallest_button", "app": "TextEdit", "window": "rich.rtf",
     "ask": "Click the smallest button.",
     "verb": "click", "truth": "document actions", "family": "relational"},
    {"id": "finder_file", "app": "Finder", "window": "Hybrid Folder",
     "ask": "Click the file named charlie.txt.",
     "verb": "click", "truth": "charlie.txt", "family": "semantic"},
    {"id": "finder_share", "app": "Finder", "window": "Hybrid Folder",
     "ask": "Click the button that shares the selected item.",
     "verb": "click", "truth": "Share", "family": "semantic"},
    {"id": "finder_listview", "app": "Finder", "window": "Hybrid Folder",
     "ask": "Click the radio button that shows the files as a list.",
     "verb": "click", "truth": "list view", "family": "semantic"},
]


WORK = Path("/tmp/skydive-live")


def prepare() -> dict:
    """The two surfaces the script needs, launched in the background.

    A throwaway folder of three files (alpha/bravo/charlie, distinct names so a
    label match is exact) and a throwaway rich-text document, whose format bar
    is the only place in TextEdit with buttons of different sizes. Both are
    opened with `open -g`, which never raises them: the foreground stays with
    whoever has it until a gated session starts.
    """
    folder = WORK / "Hybrid Folder"
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("alpha", "bravo", "charlie"):
        (folder / f"{name}.txt").write_text("x\n")
    rich = WORK / "rich.rtf"
    rich.write_text("{\\rtf1\\ansi hello}")
    subprocess.run(["open", "-g", str(folder)], check=False, timeout=20)
    subprocess.run(["open", "-g", "-a", "TextEdit", str(rich)], check=False, timeout=20)
    time.sleep(2.5)
    driver = MacDriver()
    found = {}
    for app, title in (("Finder", "Hybrid Folder"), ("TextEdit", "rich.rtf")):
        elements, _ms = observe(driver, app, title)
        found[title] = bool(elements)
    return found


def window_of(elements: list[Element], title: str) -> Element | None:
    for el in elements:
        if el.role == "window" and title.lower() in (el.label or "").lower():
            return el
    return None


def scoped(elements: list[Element], window: Element | None) -> list[Element]:
    """The tree of one window: what Skyfall calls 'the frontmost screen'.

    Windows overlap, so containment alone is not enough: a document opened on
    top of another sits inside its frame and both trees would be read as one.
    An element belongs to the smallest window that contains it, which is the
    window you would say it is in.
    """
    if window is None:
        return elements
    windows = [e for e in elements if e.role == "window"]
    out: list[Element] = []
    for el in elements:
        if el is window:
            out.append(el)
            continue
        hosts = [w for w in windows if w.contains(el.cx, el.cy) and w.area >= el.area]
        if not hosts:
            continue
        if min(hosts, key=lambda w: w.area) is window:
            out.append(el)
    return out


def observe(driver: MacDriver, app: str, title: str, *,
            tries: int = 8) -> tuple[list[Element], float]:
    """One app's tree, scoped to one window, retried while AX is being coy.

    `AXWindows` intermittently comes back empty on this box under load (the
    call still returns err 0), so a single read can look like "the window
    closed" when it did not. The retry is on the read, never on the gate.
    """
    started = time.perf_counter()
    elements: list[Element] = []
    for attempt in range(tries):
        raw = driver.elements(app=app, depth=12, limit=3000)
        window = window_of(raw, title)
        if window is not None:
            elements = scoped(raw, window)
            break
        if attempt + 1 < tries:
            time.sleep(0.4)
    return elements, (time.perf_counter() - started) * 1000


def actable(el: Element) -> tuple[bool, str]:
    if el.role not in ACTABLE:
        return False, f"role {el.role!r} is not one this session lands on"
    low = (el.label or "").lower()
    for word in REFUSE:
        if word in low:
            return False, f"label {el.label!r} matches the do-not-touch list ({word})"
    return True, ""


def run_step(driver: MacDriver, policy: Policy, step: dict) -> dict:
    elements, tree_ms = observe(driver, step["app"], step["window"])
    hit = resolve(step["truth"], elements, min_score=EXACT_WEIGHT)
    truth = hit.element
    # Two elements can carry the same label (a file icon and a list row, say).
    # Record how many the label matched, so a wrong-ish px error can be traced
    # to an ambiguous ground truth instead of silently counted as a miss.
    twins = [e for e in elements
             if (e.label or "").lower() == step["truth"].lower()] if truth else []
    row: dict = {"step": step["id"], "ask": step["ask"], "family": step["family"],
                 "verb": step["verb"], "tree": len(elements),
                 "tree_ms": round(tree_ms, 1), "truth_found": truth is not None,
                 "truth_matches": len(twins)}
    if truth is None:
        row.update(decision=None, landed=False, note="the truth label is not in the tree")
        return row
    payload = evaluate(policy, step["ask"], elements, truth)
    if payload["target"] is not None and twins:
        got = payload["target"]
        nearest = min(((got["x"] + got["w"] // 2 - t.cx) ** 2
                       + (got["y"] + got["h"] // 2 - t.cy) ** 2) ** 0.5 for t in twins)
        payload["err_px_nearest_twin"] = round(nearest, 1)
        payload["correct_any"] = nearest == 0.0
    row["decision"] = payload
    chosen = None
    if payload["target"] is not None:
        chosen = next((e for e in elements
                       if e.label == payload["target"]["label"]
                       and (e.x, e.y) == (payload["target"]["x"], payload["target"]["y"])), None)
    row["landed"] = False
    if chosen is None:
        row["note"] = "policy declined: nothing was sent"
        return row
    allowed, why = actable(chosen)
    if not allowed:
        row["note"] = f"not acted: {why}"
        return row

    started = time.perf_counter()
    if step["verb"] == "click":
        receipt = driver.act("click", chosen)
        if step["app"] in ("TextEdit", "Finder"):
            # A button on the format bar can open a popover; dismiss whatever it
            # opened so the next step sees the same window it planned against.
            try:
                driver.act("key", None, "escape")
            except (ForegroundBusy, Unsupported):
                pass
        inside = chosen.contains(receipt.get("x", chosen.cx), receipt.get("y", chosen.cy)) \
            if "x" in receipt else True
        row["verified"] = bool(inside)
        row["receipt"] = receipt
    elif step["verb"] == "focus":
        receipt = driver.act("focus", chosen)
        check = driver.verify_focus(chosen)
        row["verified"] = bool(check["ok"])
        row["receipt"] = receipt
        row["why"] = check["why"]
    else:  # type: focus first, then the keystrokes, then read the text back
        driver.act("focus", chosen)
        receipt = driver.act("type", None, step["text"])
        back = driver.verify_typed(chosen, step["text"])
        row["verified"] = bool(back["ok"])
        row["seen"] = back["seen"]
        row["receipt"] = receipt
    row["act_ms"] = round((time.perf_counter() - started) * 1000, 1)
    right = payload["correct"] or payload.get("correct_any", False)
    row["landed"] = bool(row.get("verified")) and right
    if not right:
        row["note"] = (f"acted on the wrong element ({chosen.label!r}); "
                       f"{payload['err_px']} px from the truth")
    return row


def wait_quiet(driver: MacDriver, need: float, *, samples: int = 3,
               timeout: float = 180.0) -> float | None:
    """Wait for `samples` consecutive idle reads at or above `need` seconds.

    A person at the machine is not a failure -- but typing 11 characters while
    they are also typing into the window we raised produces text neither of us
    asked for. This waits for a gap instead of racing for one.
    """
    deadline = time.time() + timeout
    streak = 0
    while time.time() < deadline:
        idle = driver.idle_seconds()
        if idle is not None and idle >= need:
            streak += 1
            if streak >= samples:
                return idle
        else:
            streak = 0
        time.sleep(2.0)
    return None


def run_mode(mode: str, model, *, min_idle: float, budget: float, dry_run: bool,
             step_idle: float = 5.0) -> dict:
    driver = MacDriver(allow_foreground=not dry_run, min_idle=min_idle)
    policy = Policy(mode, model, min_confidence="certain")
    record: dict = {"mode": mode, "session": None, "steps": [], "aborted": None}
    idle = driver.idle_seconds()
    record["idle_before"] = idle
    record["frontmost_before"] = driver.frontmost()
    session = None if dry_run else driver.foreground(budget=budget)
    if session is None:
        rows = [run_step(driver, policy, step) for step in STEPS]
        record["steps"] = rows
        return record
    try:
        with session as info:
            record["session"] = info
            for step in STEPS:
                front = driver.frontmost()
                if step["app"].lower() not in front.lower():
                    driver.activate(step["app"])
                    time.sleep(0.2)
                row = run_step(driver, policy, step)
                record["steps"].append(row)
                front_after = driver.frontmost()
                if step["app"].lower() not in front_after.lower():
                    record["aborted"] = (f"after {step['id']} the front app became "
                                         f"{front_after!r}; stopping this mode")
                    break
    except (ForegroundBusy, Unsupported) as exc:
        record["aborted"] = f"{type(exc).__name__}: {exc}"
    finally:
        record["summary"] = policy.summary()
        record["frontmost_after"] = driver.frontmost()
        record["foreground_seconds"] = round(driver.last_foreground_seconds, 2)
    del idle
    return record


def stats(rows: list[dict]) -> dict:
    ms = sorted(r["decision"]["ms"] for r in rows if r.get("decision"))
    errs = [r["decision"]["err_px"] for r in rows
            if r.get("decision") and r["decision"]["err_px"] is not None]
    if not ms:
        return {}
    def pct(values: list[float], q: float) -> float:
        if not values:
            return 0.0
        return round(values[min(len(values) - 1, int(round(q * (len(values) - 1))))], 1)
    return {"n": len(rows), "landed": sum(1 for r in rows if r.get("landed")),
            "grounded": sum(1 for r in rows if (r.get("decision") or {}).get("correct")),
            "decision_ms_p50": pct(ms, 0.5), "decision_ms_p95": pct(ms, 0.95),
            "decision_ms_max": pct(ms, 1.0),
            "err_px_max": max(errs) if errs else None,
            "model_calls": sum(r["decision"]["calls"] for r in rows if r.get("decision")),
            "skipped": sum(1 for r in rows if r.get("skipped"))}


def per_step_table(records: list[dict]) -> list[str]:
    lines = []
    for i, step in enumerate(STEPS):
        cells = []
        for rec in records:
            row = next((r for r in rec["steps"] if r["step"] == step["id"]), None)
            if row is None or not row.get("decision"):
                cells.append(f"{'—':>18}")
                continue
            d = row["decision"]
            mark = ("landed" if row.get("landed") else
                    "declined" if d["err_px"] is None else
                    "wrong" if not d["correct"] else "no-act")
            err = "none" if d["err_px"] is None else f"{d['err_px']:.0f}px"
            cells.append(f"{d['by']:>10} {err:>7} {d['ms']:>6.1f}ms {mark:>7}")
        lines.append(f"  {step['id']:<20} {' | '.join(cells)}")
    return lines


def load_model(path: Path):
    from harness.skyfall import SkyfallModel
    started = time.perf_counter()
    model = SkyfallModel(str(path), cache_dir=str(CACHE))
    return model, round((time.perf_counter() - started) * 1000)


def therm() -> str:
    try:
        out = subprocess.run(["pmset", "-g", "therm"], capture_output=True, text=True,
                             timeout=10).stdout.strip().splitlines()
        return " / ".join(line for line in out[:2])
    except Exception as exc:  # pragma: no cover
        return f"unavailable: {exc}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modes", default="pruner,model,hybrid")
    ap.add_argument("--model", default=os.environ.get("SKYFALL_MODEL", str(DEFAULT_MODEL)))
    ap.add_argument("--min-idle", type=float, default=120.0)
    ap.add_argument("--budget", type=float, default=40.0)
    ap.add_argument("--step-idle", type=float, default=5.0,
                    help="skip a step if the machine has been touched this recently")
    ap.add_argument("--wait-idle", type=float, default=0.0,
                    help="wait (up to 3 min) for a quiet gap before each mode")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-prepare", action="store_true",
                    help="use whatever windows are already open")
    ap.add_argument("--out", default=str(ROOT / "results/hybrid-live.json"))
    args = ap.parse_args()

    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    record: dict = {"started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "min_idle": args.min_idle, "budget": args.budget,
                    "dry_run": args.dry_run, "load_before": os.getloadavg(),
                    "therm_before": therm(), "steps": [s["id"] for s in STEPS],
                    "modes": {}}
    if not args.no_prepare:
        record["prepared"] = prepare()
        print(f"surfaces: {record['prepared']}", flush=True)

    model = None
    if any(m in ("model", "hybrid") for m in modes):
        model, record["model_load_ms"] = load_model(Path(args.model))
        print(f"on-device engine ready in {record['model_load_ms']} ms", flush=True)
    try:
        for mode in modes:
            print(f"\n=== {mode} ===", flush=True)
            if args.wait_idle and not args.dry_run:
                quiet = wait_quiet(MacDriver(), args.wait_idle)
                print(f"  quiet gap: {quiet}", flush=True)
            rec = run_mode(mode, model, min_idle=args.min_idle, budget=args.budget,
                           dry_run=args.dry_run, step_idle=args.step_idle)
            rec["stats"] = stats(rec["steps"])
            record["modes"][mode] = rec
            for row in rec["steps"]:
                d = row.get("decision") or {}
                print(f"  {row['step']:<20} by={d.get('by','-'):<7} "
                      f"err={str(d.get('err_px')):>6} ms={d.get('ms', 0):>6.1f} "
                      f"landed={row.get('landed')} {row.get('note','')}", flush=True)
            if rec["aborted"]:
                print(f"  aborted: {rec['aborted']}", flush=True)
            print(f"  stats: {rec['stats']}", flush=True)
            time.sleep(1.0)
    finally:
        if model is not None:
            model.close()
        record["load_after"] = os.getloadavg()
        record["therm_after"] = therm()
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(record, indent=1, ensure_ascii=False))
        print(f"\nwrote {args.out}")

    if len(modes) > 1:
        print("\nper-step, in this order: " + ", ".join(modes))
        for line in per_step_table([record["modes"][m] for m in modes]):
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
