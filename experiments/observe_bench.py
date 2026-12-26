#!/usr/bin/env python3
"""Snapshot measurement for `harness/skyfall_observe.py`.

Two parts, both offline except one read-only probe:

1. `--calibrate` times a read-only AX tree read of the running Finder on this
   Mac (no window is raised, nothing is clicked) and reports the measured
   per-IPC-call cost. That number is the latency of the in-memory AX backend
   used below, so the snapshot bench is in real milliseconds, not a guess.
2. `--bench` replays the frozen `results/policy-trees.json` trees (Hybrid
   Folder, 77 nodes; rich.rtf, 22 nodes) through `IncrementalObserver` and a
   `flatten`-equivalent cold read, reporting calls/nodes/ms for a cold read, a
   leaf change, a branch change, and a window-only change. It then replays the
   committed wave-15 step table (`git show HEAD:...`) with the measured
   incremental/full ratio applied to every full-tree read inside a step and
   reports the predicted p50 step.

    python3 experiments/observe_bench.py --bench              # uses measured cost
    python3 experiments/observe_bench.py --bench --cost-ms 0.6
"""

from __future__ import annotations

import argparse
import json
import subprocess
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.driver_macos import flatten, normalise_role  # noqa: E402
from harness.skyfall_observe import ChangeHint, IncrementalObserver  # noqa: E402

TREES = ROOT / "results/policy-trees.json"
RUNS = "results/skyfall-live-eval/runs"
WAVE15_COMMIT = "0bf4207"   # wave-15 run (8/10, 33/36, p50 891.0 ms)

RAW_ROLE = {
    "window": "AXWindow", "outline": "AXOutline", "text": "AXStaticText",
    "image": "AXImage", "button": "AXButton", "radio": "AXRadioButton",
    "list": "AXList", "menubutton": "AXMenuButton", "slider": "AXSlider",
    "group": "AXGroup", "checkbox": "AXCheckBox", "popup": "AXPopUpButton",
    "combo": "AXComboBox", "editor": "AXTextArea", "row": "AXRow",
    "cell": "AXCell", "link": "AXLink", "table": "AXTable",
    "toolbar": "AXToolbar", "scroll": "AXScrollArea", "tabgroup": "AXTabGroup",
    "menu": "AXMenu", "menuitem": "AXMenuItem", "menubar": "AXMenuBar",
    "menubaritem": "AXMenuBarItem",
}


def raw_role(role: str) -> str:
    return RAW_ROLE.get(role, "AX" + role.capitalize())


class FakeNode:
    """One AX element: the FakeAX backend reads attributes from its fields."""

    def __init__(self, role: str = "AXGroup", *, title: str | None = None,
                 desc: str | None = None, value=None, x: int | None = None,
                 y: int | None = None, w: int | None = None, h: int | None = None,
                 focused: bool = False, actions=(), children=()):
        self.role = role
        self.title = title
        self.desc = desc
        self.value = value
        self.x, self.y, self.w, self.h = x, y, w, h
        self.focused = focused
        self.actions = list(actions)
        self.children = list(children)
        self.parent: FakeNode | None = None
        self.windows: list[FakeNode] = []
        for child in self.children:
            child.parent = self

    def add(self, child: "FakeNode") -> "FakeNode":
        child.parent = self
        self.children.append(child)
        return child


class FakeAX:
    """In-memory accessibility backend with the same surface as CtypesAX."""

    def __init__(self, app_title: str = "Finder", windows=(), cost_ms: float = 0.0):
        self.app_root = FakeNode("AXApplication", title=app_title)
        self.app_root.windows = list(windows)
        self.cost_ms = float(cost_ms)
        self.calls = 0

    def _tick(self) -> None:
        self.calls += 1
        if self.cost_ms > 0:
            time.sleep(self.cost_ms / 1000.0)

    def attr(self, element, name: str):
        self._tick()
        node = element
        if name == "AXRole":
            return node.role
        if name == "AXTitle":
            return node.title
        if name == "AXDescription":
            return node.desc
        if name == "AXValue":
            return node.value
        if name == "AXPosition":
            return None if node.x is None else ("point", node.x, node.y)
        if name == "AXSize":
            return None if node.w is None else ("size", node.w, node.h)
        if name == "AXFocused":
            return node.focused
        if name == "AXChildren":
            return list(node.children)
        if name == "AXWindows":
            return list(getattr(node, "windows", []) or [])
        if name == "AXParent":
            return node.parent
        return None

    def children(self, element) -> list:
        self._tick()
        return list(element.children)

    def actions(self, element) -> list[str]:
        self._tick()
        return list(element.actions)

    def equal(self, a, b) -> bool:
        return a is b

    def trusted(self) -> bool:
        return True

    def pid_named(self, name: str) -> int | None:
        return 1

    def app(self, pid: int):
        return self.app_root

    def front_pid(self) -> int:
        return 1

    def window_list(self) -> list:
        return []


class FakeDriver:
    """The pieces of MacDriver that IncrementalObserver calls."""

    def __init__(self, ax: FakeAX):
        self.ax = ax

    def _app_element(self, app=None):
        return self.ax.app_root, 1

    def _window_roots(self, element, window: str, pid=None):
        return list(element.windows)

    def _window_title(self, root) -> str:
        return str(root.title or "")

    def _bound_roots(self, roots, window: str, app_name: str, pid=None):
        from harness.driver_macos import WindowMismatch
        wanted = window.strip().lower()
        matched = [r for r in roots if wanted in str(r.title or "").lower()]
        if not matched:
            raise WindowMismatch(f"bound window {window!r} not open; "
                                 f"open windows are {[r.title for r in roots]}")
        return list(matched)


def ax_from_nodes(nodes: list[dict], app_title: str = "Finder") -> FakeAX:
    """Rebuild an AX tree from a frozen surface's flat node list."""
    by_path = {tuple(n["path"]): n for n in nodes}
    nodes_at: dict[tuple, FakeNode] = {}

    def make(spec: dict) -> FakeNode:
        return FakeNode(raw_role(spec["role"]), title=spec.get("label"),
                        x=spec["x"], y=spec["y"], w=spec["w"], h=spec["h"],
                        actions=spec.get("actions") or ())

    def get(path: tuple) -> FakeNode:
        if path in nodes_at:
            return nodes_at[path]
        if path == ():
            root = make(by_path[()])
            nodes_at[()] = root
            return root
        parent = get(path[:-1])
        idx = path[-1]
        while len(parent.children) <= idx:
            k = len(parent.children)
            key = path[:-1] + (k,)
            spec = by_path.get(key)
            child = make(spec) if spec is not None else FakeNode("AXGroup")
            child.parent = parent
            parent.children.append(child)
            nodes_at[key] = child
        return nodes_at[path]

    # create every node and every intermediate container up to each labelled node
    for path in sorted(by_path, key=lambda p: (len(p), p)):
        get(path)
    root = nodes_at[()]
    ax = FakeAX(app_title=app_title, windows=[root])
    return ax


def load_surfaces() -> dict[str, FakeAX]:
    payload = json.loads(TREES.read_text())
    out = {}
    for name, surface in payload["surfaces"].items():
        out[name] = ax_from_nodes(surface["nodes"], app_title=surface.get("app") or name)
    return out


def subtree_sizes(root: FakeNode) -> dict[int, FakeNode]:
    sizes: dict[int, int] = {}

    def walk(node: FakeNode) -> int:
        total = 1
        for c in node.children:
            total += walk(c)
        sizes[id(node)] = total
        return total

    walk(root)
    return sizes


def pick_branch(root: FakeNode, low: int = 6, high: int = 15) -> tuple[FakeNode, int]:
    """Largest node whose subtree has between `low` and `high` nodes."""
    sizes = subtree_sizes(root)
    best, best_size = root, 0
    stack = [root]
    while stack:
        node = stack.pop()
        size = sizes[id(node)]
        if low <= size <= high and size > best_size:
            best, best_size = node, size
        stack.extend(node.children)
    return best, best_size


def pick_leaf(root: FakeNode) -> FakeNode:
    stack = [root]
    while stack:
        node = stack.pop()
        if not node.children:
            return node
        stack.extend(node.children)
    return root


def calibrate_live_read() -> dict:
    """Time one read-only Finder window read on this Mac; report ms per call."""
    from harness.driver_macos import CtypesAX, flatten as fl, MacDriver

    raw = CtypesAX()
    pid = raw.pid_named("Finder")
    if pid is None:
        return {"ok": False, "reason": "Finder is not running"}
    app = raw.app(pid)
    roots = raw.attr(app, "AXWindows") or []
    if not roots:
        return {"ok": False, "reason": "Finder has no open window"}
    counts = {"attr": 0, "children": 0, "actions": 0}

    class Counter:
        def attr(self, el, name):
            counts["attr"] += 1
            return raw.attr(el, name)

        def children(self, el):
            counts["children"] += 1
            return raw.children(el)

        def actions(self, el):
            counts["actions"] += 1
            return raw.actions(el)

    counter = Counter()
    started = time.perf_counter()
    elements = fl(counter, roots[:1], app_name="Finder", depth=8, limit=400)
    ms = (time.perf_counter() - started) * 1000.0
    calls = sum(counts.values())
    return {"ok": True, "calls": calls, "elements": len(elements), "ms": round(ms, 1),
            "ms_per_call": round(ms / max(calls, 1), 3) if calls else None,
            "counts": counts}


def measure(ax: FakeAX, observer: IncrementalObserver, hints, *, window: str | None = None):
    ax.calls = 0
    started = time.perf_counter()
    elements = observer.observe(hints, window=window)
    wall_ms = (time.perf_counter() - started) * 1000.0
    stats = observer.stats
    return {"elements": len(elements), "calls": ax.calls, "nodes_read": stats.nodes_read,
            "nodes_kept": stats.nodes_kept, "fresh_roots": stats.fresh_roots,
            "patched": stats.patched, "mode": stats.mode, "ms": round(wall_ms, 2),
            "stats_ms": round(stats.ms, 2)}


def bench(cost_ms: float) -> dict:
    surfaces = load_surfaces()
    finder_ax = surfaces["Hybrid Folder"]
    te_ax = surfaces["rich.rtf"]
    finder_root = finder_ax.app_root.windows[0]
    te_root = te_ax.app_root.windows[0]

    # ---- parity of a cold read against flatten (the full read being replaced)
    fd = FakeDriver(finder_ax)
    obs = IncrementalObserver(fd, depth=14, limit=400)
    cold = obs.observe()
    full = flatten(finder_ax, finder_ax.app_root.windows, app_name="Finder", depth=14, limit=400)
    parity = ([(e.role, e.label, e.x, e.y, e.w, e.h, e.meta.get("path"),
                e.meta.get("window_index"), e.meta.get("actions")) for e in cold]
              == [(e.role, e.label, e.x, e.y, e.w, e.h, e.meta.get("path"),
                   e.meta.get("window_index"), e.meta.get("actions")) for e in full])

    results = {"cost_ms": cost_ms, "parity": parity,
               "finder_nodes_full": obs._count_nodes()}

    # ---- cold read (Finder window, 77 elements) vs incremental variants
    finder_ax = ax_from_nodes(json.loads(TREES.read_text())["surfaces"]["Hybrid Folder"]["nodes"])
    finder_ax.cost_ms = cost_ms
    finder_root = finder_ax.app_root.windows[0]
    leaf = pick_leaf(finder_root)
    branch, branch_size = pick_branch(finder_root)
    obs = IncrementalObserver(FakeDriver(finder_ax), depth=14, limit=400)
    results["full"] = measure(finder_ax, obs, None)
    results["leaf"] = measure(finder_ax, obs, [ChangeHint("AXValueChanged", leaf)])
    results["branch"] = measure(finder_ax, obs, [ChangeHint("AXLayoutChanged", branch)])
    results["branch_size"] = branch_size
    results["leaf_title"] = leaf.title
    # a leaf change with a new value must show up in the returned elements
    leaf.value = "changed-after-event"
    obs2 = IncrementalObserver(FakeDriver(finder_ax), depth=14, limit=400)
    obs2.observe()
    after = obs2.observe([ChangeHint("AXValueChanged", leaf)])
    results["leaf_value_seen"] = any(e.meta.get("value") == "changed-after-event"
                                     for e in after)

    # ---- two windows: window-only hint on TextEdit reuses the Finder window
    both_payload = json.loads(TREES.read_text())["surfaces"]
    finder_ax2 = ax_from_nodes(both_payload["Hybrid Folder"]["nodes"])
    te_ax2 = ax_from_nodes(both_payload["rich.rtf"]["nodes"], app_title="Finder")
    finder_ax2.cost_ms = cost_ms
    roots = [finder_ax2.app_root.windows[0], te_ax2.app_root.windows[0]]
    roots[1].parent = None
    finder_ax2.app_root.windows = roots
    ax_both = finder_ax2
    obs = IncrementalObserver(FakeDriver(ax_both), depth=14, limit=400)
    results["both_full"] = measure(ax_both, obs, None)
    results["window_only_te"] = measure(ax_both, obs,
                                         [ChangeHint("AXLayoutChanged", window="rich.rtf")])
    results["both_second_full"] = measure(ax_both, obs, None)

    # ---- the step table: committed wave-15 runs, predicted p50 under the ratio
    ratio_finder = results["branch"]["ms"] / max(results["full"]["ms"], 1e-9)
    ratio_te = results["window_only_te"]["ms"] / max(results["both_full"]["ms"], 1e-9)
    steps = load_wave15_steps()
    predicted = predict_steps(steps, ratio_finder, ratio_te,
                              results["leaf"]["ms"], results["branch"]["ms"])
    results["ratio_finder_branch"] = round(ratio_finder, 4)
    results["ratio_textedit_window"] = round(ratio_te, 4)
    results["wave15"] = predicted
    return results


def load_wave15_steps() -> list[dict]:
    """Read the committed (wave-15, main 0bf4207) run files without touching the worktree."""
    out = []
    for name in ("E1", "E2", "E2r", "E3", "E4", "E5", "E6", "E7", "E8", "E9", "E10"):
        raw = subprocess.run(["git", "show", f"{WAVE15_COMMIT}:{RUNS}/{name}.json"],
                             capture_output=True, text=True, cwd=ROOT)
        if raw.returncode != 0:
            continue
        payload = json.loads(raw.stdout)
        for step in payload.get("steps") or []:
            if step.get("ms") is None:
                continue
            out.append({"task": name, "action": step.get("action"), "ms": float(step["ms"]),
                        "observe_ms": step.get("observe_ms"),
                        "verify_ms": step.get("verify_ms"),
                        "outcome": step.get("outcome")})
    return out


ACT_FLOOR = 150.0  # recorded act_ms is 153-220 ms; keep a floor under every step


def predict_steps(steps: list[dict], ratio_finder: float, ratio_te: float,
                  leaf_ms: float, branch_ms: float) -> dict:
    """Apply the snapshot ratio to the full-tree reads inside each recorded step."""
    by_task = {}
    for s in steps:
        if s["observe_ms"] is not None:
            by_task.setdefault(s["task"], []).append(float(s["observe_ms"]))
    finder_obs = [v for k, vals in by_task.items() for v in vals if k != "E5" and k != "E6"]
    te_obs = [v for k, vals in by_task.items() for v in vals if k in ("E5", "E6")]
    med_finder = statistics.median(finder_obs) if finder_obs else 700.0
    med_te = statistics.median(te_obs) if te_obs else 380.0

    rows = []
    for s in steps:
        ms = s["ms"]
        action = s["action"]
        if action == "open":
            new = ms
            parts = {"observe": 0.0, "verify": 0.0}
        elif s["observe_ms"] is not None:
            obs = float(s["observe_ms"])
            ver = float(s["verify_ms"] or 0.0)
            app_te = s["task"] in ("E5", "E6")
            r = ratio_te if app_te else ratio_finder
            new_obs = max(leaf_ms, branch_ms) if app_te else branch_ms
            # keep the measured full-read baseline for the part not re-read
            new_obs = min(obs, new_obs) if r > 0 else obs
            new_ver = min(ver, new_obs)
            new = ms - obs - ver + new_obs + new_ver
            parts = {"observe": round(obs, 1), "verify": round(ver, 1),
                     "new_observe": round(new_obs, 1), "new_verify": round(new_ver, 1)}
        else:
            # key / type steps: full-tree reads inside the step (key: before + after;
            # type: before; a successful read-back is one element, not a tree read).
            app_te = s["task"] in ("E5", "E6")
            baseline = med_te if app_te else med_finder
            reads = 2 if action == "key" else 1
            full_reads = min(reads * baseline, max(0.0, ms - ACT_FLOOR))
            new_read = min(baseline, leaf_ms if app_te else branch_ms)
            new = ms - full_reads + reads * new_read
            parts = {"baseline_read": round(baseline, 1),
                     "full_reads_ms": round(full_reads, 1),
                     "new_read": round(new_read, 1)}
        rows.append({"task": s["task"], "action": action, "ms": ms,
                     "predicted_ms": round(new, 1), **parts})

    old = sorted(r["ms"] for r in rows)
    new = sorted(r["predicted_ms"] for r in rows)
    p50_old = old[len(old) // 2]
    p50_new = new[len(new) // 2]
    below = sum(1 for v in new if v < 500.0)
    return {"n_steps": len(rows), "p50_now_ms": round(p50_old, 1),
            "p50_predicted_ms": round(p50_new, 1), "steps_below_500": below,
            "open_steps_unchanged": sum(1 for r in rows if r["action"] == "open"),
            "rows": rows,
            "sorted_predicted": [round(v, 1) for v in new]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--calibrate", action="store_true")
    parser.add_argument("--bench", action="store_true")
    parser.add_argument("--cost-ms", type=float, default=None,
                        help="override the measured per-call latency (ms)")
    parser.add_argument("--json", default=None, help="write the bench result here")
    args = parser.parse_args()

    cost = args.cost_ms
    calibration = None
    if args.calibrate or cost is None:
        calibration = calibrate_live_read()
        print("calibration:", json.dumps(calibration, ensure_ascii=False))
        if calibration.get("ok") and cost is None:
            cost = float(calibration["ms_per_call"])
    if cost is None:
        cost = 0.6
    if not args.bench:
        return 0
    result = bench(cost)
    if args.json:
        Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2))
    for key in ("parity", "full", "leaf", "branch", "branch_size",
                "both_full", "window_only_te", "leaf_value_seen",
                "ratio_finder_branch", "ratio_textedit_window"):
        print(f"{key}: {json.dumps(result[key], ensure_ascii=False)}")
    w = result["wave15"]
    print("\nwave-15 predicted under snapshot ratio")
    print(f"n_steps {w['n_steps']}  p50 now {w['p50_now_ms']} ms -> "
          f"predicted {w['p50_predicted_ms']} ms  steps<500 {w['steps_below_500']}/"
          f"{w['n_steps']}")
    for r in w["rows"]:
        print(f"  {r['task']:3} {str(r['action']):5} {r['ms']:8.1f} -> "
              f"{r['predicted_ms']:8.1f}  {json.dumps({k: v for k, v in r.items() if k not in ('task', 'action', 'ms', 'predicted_ms')})}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
