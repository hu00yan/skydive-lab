#!/usr/bin/env python3
"""Reaction harness: how fast does a loop notice a random target change and act,
without acting on a stale observation?

Three arms over the same seeded trial sequence (24 show / 6 cancel / 6 move):

  poll-250      turn-based: re-read the whole window every 250 ms and click from
                that snapshot, verify only after the click.
  notify-pruner change-driven: AX notification -> read -> harness.prune decides
                -> pre-click re-read -> click -> post-click re-read.
  notify-model  same as notify-pruner with the on-device Skyfall model deciding.

Metrics: reaction time (show event -> click receipt) p50/p95 over the plain-show
trials; stale clicks (the target hid or moved between the observation a click
was based on and the click landing); post-click verification (re-read confirms
the target left the tree).

Two backends share the reporting code:

  --synthetic   virtual-time event stream, no screen access, instant. Uses the
                measured budget numbers for the clock model and is labelled
                derived, not measured.
  --live        the Swift target app (experiments/reaction_target.swift) with a
                real AX tree, AXObserver and AXPress. Needs the screen lock and
                the console unlocked; run through
                `flock -w 600 ~/.capy/locks/screen.lock`.

    python3 experiments/reaction_harness.py --synthetic
    python3 experiments/reaction_harness.py --live --all-arms --trials 36
"""

from __future__ import annotations

import argparse
import json
import math
import random
import subprocess
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Measured budget numbers (results/policy-frontier.md). Anything else here is
# derived for the synthetic clock and is labelled as such in the output.
NOTIFY_MS = 13.0            # measured: AX notification ~13 ms after the change
PRUNER_MS = 0.2             # measured: deterministic pruner
MODEL_P50_MS = 210.0        # measured: on-device decision p50
MODEL_P95_MS = 359.2        # measured: on-device decision p95
MODEL_SIGMA_MS = (MODEL_P95_MS - MODEL_P50_MS) / 1.6449
READ_MS = 8.0               # derived: tree read of the small target window
READ_JITTER_MS = 3.0        # derived
CLICK_MS = 6.0              # derived: click delivery
POLL_PERIOD_MS = 250.0      # protocol choice

TARGET_LABEL = "Target"
WINDOW_TITLE = "Skydive Reaction Target"
SLOT_A = (200, 160, 110, 36)
SLOT_B = (340, 200, 110, 36)
BIN = Path.home() / ".capy/work/reaction-bin/reaction_target"
SWIFT_SRC = ROOT / "experiments/reaction_target.swift"
MODEL_PATH = Path.home() / ".capy/work/skyfall-eval/models/gemma-4-E2B-skyfall_coreai_4k.litertlm"
CACHE_PATH = Path.home() / ".capy/work/skyfall-eval/litert-cache"
OUT = ROOT / "results/reaction-harness.json"
_window_helper = None


@dataclass
class Trial:
    index: int
    kind: str                    # show | cancel | move
    show_at: float
    change_at: float | None
    rect0: tuple[int, int, int, int]
    rect1: tuple[int, int, int, int]

    @property
    def gen(self) -> int:
        return self.index + 1


@dataclass
class Attempt:
    gen: int
    arrival: float               # when the click landed
    snapshot_rect: tuple[int, int, int, int] | None
    acted_rect: tuple[int, int, int, int] | None
    outcome: str                 # ok | moved | gone | other
    stale: bool
    verified: bool
    decision_ms: float
    reads_ms: float
    calls: int
    observation_at: float        # when the observation the click was based on completed


@dataclass
class Snap:
    visible: bool
    gen: int | None
    rect: tuple[int, int, int, int] | None


# ----------------------------------------------------------------- trials


def make_trials(seed: int, n: int = 36, show_n: int = 24, cancel_n: int = 6,
                move_n: int = 6, gap=(0.8, 1.6), hold=(0.06, 0.30)) -> list[Trial]:
    rng = random.Random(seed)
    kinds = ["show"] * show_n + ["cancel"] * cancel_n + ["move"] * move_n
    assert len(kinds) == n
    rng.shuffle(kinds)
    trials: list[Trial] = []
    cursor = 0.5
    for index, kind in enumerate(kinds):
        change = None if kind == "show" else cursor + rng.uniform(*hold)
        trials.append(Trial(index, kind, cursor, change, SLOT_A, SLOT_B))
        cursor += rng.uniform(*gap)
    return trials


# --------------------------------------------------------- virtual world


class VirtualWorld:
    """The synthetic target's event stream, evaluated at any virtual time."""

    def __init__(self, trials: list[Trial]):
        self.trials = trials
        self.timeline: list[tuple[float, str, int, tuple | None]] = []
        for tr in trials:
            self.timeline.append((tr.show_at, "show", tr.gen, tr.rect0))
            if tr.kind == "cancel":
                self.timeline.append((tr.change_at, "hide", tr.gen, None))
            elif tr.kind == "move":
                self.timeline.append((tr.change_at, "move", tr.gen, tr.rect1))
        self.timeline.sort(key=lambda e: e[0])
        self.scheduled = list(self.timeline)
        self.click_events: list[tuple[float, str, int, tuple | None]] = []

    def state_at(self, t: float) -> Snap:
        visible, gen, rect = False, None, None
        events = self.timeline + self.click_events
        events.sort(key=lambda e: e[0])
        for et, ev, g, rc in events:
            if et > t:
                break
            if ev == "show":
                visible, gen, rect = True, g, rc
            elif ev == "move" and g == gen:
                rect = rc
            elif ev in ("hide", "clicked") and g == gen:
                visible, rect = False, None
        return Snap(visible, gen, rect)

    def receive_click(self, arrival: float, rect, expected_gen: int):
        st = self.state_at(arrival)
        if not st.visible:
            outcome = "gone"
        elif st.gen != expected_gen:
            outcome = "other"
        elif rect is not None and st.rect != rect:
            outcome = "moved"
        else:
            outcome = "ok"
        if outcome == "ok":
            self.click_events.append((arrival, "clicked", st.gen, None))
        return outcome


def sample_read_ms(rng: random.Random) -> float:
    return max(1.0, rng.gauss(READ_MS, READ_JITTER_MS))


def sample_model_ms(rng: random.Random) -> float:
    return min(420.0, max(120.0, rng.gauss(MODEL_P50_MS, MODEL_SIGMA_MS)))


def arm_poll(world: VirtualWorld, rng: random.Random, end: float) -> dict:
    period = POLL_PERIOD_MS / 1000.0
    attempts: list[Attempt] = []
    reads, read_costs = 0, []
    t = 0.0
    while True:
        tick = (math.floor(t / period) + 1) * period
        if tick > end:
            break
        d = sample_read_ms(rng)
        t = tick + d / 1000.0
        reads += 1
        read_costs.append(d)
        snap = world.state_at(t)
        obs_at = t
        t += PRUNER_MS / 1000.0
        if snap.visible:
            arrival = t + CLICK_MS / 1000.0
            outcome = world.receive_click(arrival, snap.rect, snap.gen)
            t = arrival
            d2 = sample_read_ms(rng)
            t += d2 / 1000.0
            reads += 1
            read_costs.append(d2)
            post = world.state_at(t)
            verified = outcome == "ok" and not post.visible
            attempts.append(Attempt(snap.gen, arrival, snap.rect, snap.rect, outcome,
                                    outcome != "ok", verified, PRUNER_MS, d + d2, 0, obs_at))
    return {"attempts": attempts, "reads": reads, "read_costs": read_costs,
            "calls": 0, "skipped": 0}


def arm_notify(world: VirtualWorld, rng: random.Random, end: float, *,
               decision: str, verify: bool) -> dict:
    notes = [(et + NOTIFY_MS / 1000.0, ev, gen) for et, ev, gen, _ in world.scheduled
             if ev in ("show", "hide", "move")]
    notes.sort(key=lambda n: n[0])
    attempts: list[Attempt] = []
    reads, read_costs, calls, skipped = 0, [], 0, 0
    t = 0.0
    for n_at, _ev, _gen in notes:
        if n_at > end:
            break
        if n_at < t:
            skipped += 1          # arrived while the arm was blocked; fresh read decides
            continue
        t = n_at
        d = sample_read_ms(rng)
        t += d / 1000.0
        reads += 1
        read_costs.append(d)
        snap = world.state_at(t)
        if not snap.visible:
            continue
        obs_at = t
        if decision == "pruner":
            dec_ms, call = PRUNER_MS, 0
        else:
            dec_ms, call = sample_model_ms(rng), 1
        calls += call
        t += dec_ms / 1000.0
        if verify:
            d2 = sample_read_ms(rng)
            t += d2 / 1000.0
            reads += 1
            read_costs.append(d2)
            fresh = world.state_at(t)
            if not fresh.visible:
                continue
            obs_at = t
            act_rect, act_gen = fresh.rect, fresh.gen
            reads_this = d + d2
        else:
            act_rect, act_gen = snap.rect, snap.gen
            reads_this = d
        arrival = t + CLICK_MS / 1000.0
        outcome = world.receive_click(arrival, act_rect, act_gen)
        t = arrival
        d3 = sample_read_ms(rng)
        t += d3 / 1000.0
        reads += 1
        read_costs.append(d3)
        post = world.state_at(t)
        verified = outcome == "ok" and not post.visible
        attempts.append(Attempt(act_gen, arrival, snap.rect, act_rect, outcome,
                                outcome != "ok", verified, dec_ms, reads_this + d3,
                                call, obs_at))
    return {"attempts": attempts, "reads": reads, "read_costs": read_costs,
            "calls": calls, "skipped": skipped}


# ------------------------------------------------------------- reporting


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100.0 * len(ordered)))
    return round(ordered[min(rank, len(ordered)) - 1], 1)


def summarize(arm: dict) -> dict:
    trials: list[Trial] = arm["trials"]
    attempts: list[Attempt] = arm["attempts"]
    by_gen: dict[int, Attempt] = {}
    for att in attempts:
        by_gen.setdefault(att.gen, att)
    show_trials = [tr for tr in trials if tr.kind == "show"]
    reactions: list[float] = []
    missed = 0
    for tr in show_trials:
        att = by_gen.get(tr.gen)
        if att is None:
            missed += 1
        else:
            reactions.append((att.arrival - tr.show_at) * 1000.0)
    kind_clicks = {"cancel": [a for a in attempts
                              if a.gen in {t.gen for t in trials if t.kind == "cancel"}],
                   "move": [a for a in attempts
                            if a.gen in {t.gen for t in trials if t.kind == "move"}]}
    stale = [a for a in attempts if a.stale]
    verified = [a for a in attempts if a.verified]
    read_costs = arm.get("read_costs", [])
    return {
        "arm": arm["name"],
        "backend": arm["backend"],
        "basis": arm.get("basis", ""),
        "trials": len(trials),
        "show_trials": len(show_trials),
        "clicks": len(attempts),
        "reactions_n": len(reactions),
        "missed": missed,
        "reaction_p50_ms": pct(reactions, 50),
        "reaction_p95_ms": pct(reactions, 95),
        "reaction_max_ms": round(max(reactions), 1) if reactions else None,
        "stale_clicks": len(stale),
        "stale_on_cancel": sum(a.stale for a in kind_clicks["cancel"]),
        "stale_on_move": sum(a.stale for a in kind_clicks["move"]),
        "clicks_on_cancel_trials": len(kind_clicks["cancel"]),
        "clicks_on_move_trials": len(kind_clicks["move"]),
        "verified": len(verified),
        "verified_rate": round(len(verified) / len(attempts), 3) if attempts else None,
        "model_calls": arm.get("calls", 0),
        "reads": arm.get("reads", 0),
        "read_ms_p50": pct(read_costs, 50),
        "read_ms_total": round(sum(read_costs), 1),
        "skipped_notifications": arm.get("skipped", 0),
        "attempts": [asdict(a) for a in attempts],
    }


def gates(rows: dict[str, dict]) -> dict:
    """The pre-registered gates from docs/benchmarks.md (Test 4)."""
    out: dict[str, dict] = {}

    def get(name):
        return rows.get(name)

    pol, pru, mod = get("poll-250"), get("notify-pruner"), get("notify-model")
    if pru and mod:
        out["G1_p50_le_300_change_driven"] = {
            "pass": all(r["reaction_p50_ms"] is not None and r["reaction_p50_ms"] <= 300
                        for r in (pru, mod)),
            "detail": {"notify-pruner": pru["reaction_p50_ms"],
                       "notify-model": mod["reaction_p50_ms"]}}
        out["G2_zero_stale_change_driven"] = {
            "pass": pru["stale_clicks"] == 0 and mod["stale_clicks"] == 0,
            "detail": {"notify-pruner": pru["stale_clicks"],
                       "notify-model": mod["stale_clicks"]}}
    pool = [r for r in (pol, pru, mod) if r]
    if pool:
        out["G3_every_click_post_verified"] = {
            "pass": all(r["verified_rate"] == 1.0 for r in pool),
            "detail": {r["arm"]: r["verified_rate"] for r in pool}}
    if pru:
        out["G5a_pruner_p50_le_60"] = {"pass": pru["reaction_p50_ms"] is not None
                                       and pru["reaction_p50_ms"] <= 60,
                                       "detail": pru["reaction_p50_ms"]}
    abl = get("notify-model-no-verify")
    if abl:
        out["G4_ablation_without_verify_stales"] = {
            "pass": abl["stale_clicks"] >= 1, "detail": abl["stale_clicks"]}
    if mod:
        out["G5b_model_p50_200_300_and_p95_gt_300"] = {
            "pass": (mod["reaction_p50_ms"] is not None
                     and 200 <= mod["reaction_p50_ms"] <= 300
                     and (mod["reaction_p95_ms"] or 0) > 300),
            "detail": {"p50": mod["reaction_p50_ms"], "p95": mod["reaction_p95_ms"]}}
    return out


# ------------------------------------------------------------- synthetic


def run_synthetic(seed: int, trials_n: int) -> dict:
    trials = make_trials(seed, trials_n)
    end = max(tr.change_at or tr.show_at for tr in trials) + 2.0
    arms = {}

    def build(name, fn, *, basis, **kw):
        rng = random.Random(seed + 1)
        world = VirtualWorld(trials)
        result = fn(world, rng, end, **kw) if kw or fn is arm_notify else fn(world, rng, end)
        result.update(name=name, trials=trials, backend="synthetic", basis=basis)
        arms[name] = result

    build("poll-250", arm_poll, basis="virtual time; notify 13 ms / pruner 0.2 ms / "
          "model 210-359 ms measured; read 8 ms / click 6 ms derived")
    build("notify-pruner", arm_notify, basis=arms["poll-250"]["basis"],
          decision="pruner", verify=True)
    build("notify-model", arm_notify, basis=arms["poll-250"]["basis"],
          decision="model", verify=True)
    build("notify-model-no-verify", arm_notify, basis=arms["poll-250"]["basis"],
          decision="model", verify=False)

    rows = {name: summarize(arm) for name, arm in arms.items()}
    return {
        "mode": "synthetic",
        "seed": seed,
        "trials_per_arm": trials_n,
        "params": {"notify_ms": NOTIFY_MS, "pruner_ms": PRUNER_MS,
                   "model_p50_ms": MODEL_P50_MS, "model_p95_ms": MODEL_P95_MS,
                   "read_ms": READ_MS, "click_ms": CLICK_MS, "poll_period_ms": POLL_PERIOD_MS},
        "arms": rows,
        "gates": gates(rows),
    }


# ------------------------------------------------------------------ live


def compile_target(force: bool = False) -> Path:
    if BIN.exists() and not force and BIN.stat().st_mtime >= SWIFT_SRC.stat().st_mtime:
        return BIN
    BIN.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["swiftc", "-O", str(SWIFT_SRC), "-o", str(BIN)], check=True)
    return BIN


def own_window(ax, pid: int, title: str = WINDOW_TITLE, tries: int = 80,
               pause: float = 0.1):
    """The title-matching AX window of a process we launched ourselves.

    AXTitle on this box intermittently reads empty while the app is busy, which
    makes a title-only lookup fail for seconds; fall back to AXMainWindow, then
    to the first window that has children.
    """
    for _ in range(tries):
        app = ax.app(pid)
        windows = ax.attr(app, "AXWindows")
        windows = windows if isinstance(windows, list) else []
        for candidate in windows:
            name = str(ax.attr(candidate, "AXTitle") or "")
            if title.lower() in name.lower():
                return candidate
        main = ax.attr(app, "AXMainWindow")
        if main:
            return main
        for candidate in windows:
            if ax.children(candidate):
                return candidate
        time.sleep(pause)
    raise LookupError(f"no AX window for pid {pid} after {tries} reads")


def handle_for(ax, pid: int, path):
    root = own_window(ax, pid)
    for index in path:
        kids = ax.children(root)
        if index >= len(kids):
            return None
        root = kids[index]
    return root


def scan_pid(ax, pid: int, title: str, *, depth: int = 12, limit: int = 400):
    """pins.scan against a pid we launched ourselves (no app-name lookup)."""
    from harness.pins import Node, label_of, rect_of, window

    global _window_helper
    _window_helper = window

    root = own_window(ax, pid)
    name = str(ax.attr(root, "AXTitle") or title)
    nodes: list[Node] = []

    def visit(node, path, level):
        if len(nodes) >= limit or level > depth:
            return
        role, label = label_of(ax, node)
        rect = rect_of(ax, node)
        if label and rect:
            nodes.append(Node(path, role, label, rect[0], rect[1], rect[2], rect[3],
                              level, list(ax.actions(node)), True))
        for index, kid in enumerate(ax.children(node)):
            visit(kid, path + (index,), level + 1)

    visit(root, (), 1)
    return nodes, name


def read_target(ax, pid: int):
    """One tree read: (target Element or None, read_ms, nodes_ms)."""
    from harness.elements import Element

    started = time.perf_counter()
    nodes, _ = scan_pid(ax, pid, WINDOW_TITLE)
    ms = (time.perf_counter() - started) * 1000.0
    for node in nodes:
        if node.role == "button" and node.label.strip().lower() == TARGET_LABEL.lower():
            el = Element(node.role, node.label, node.x, node.y, node.w, node.h, "ax", 1.0,
                         {"path": node.path})
            return el, ms, nodes
    return None, ms, nodes


def rect_of_el(el) -> tuple[int, int, int, int] | None:
    return None if el is None else (el.x, el.y, el.w, el.h)


def live_decision(arm: str, elements, model=None):
    from harness.policy import pruner_choice, model_choice

    if arm == "notify-pruner":
        choice = pruner_choice("Click the Target button", elements)
    else:
        choice = model_choice(model, "Click the Target button", elements)
    return choice


def read_log(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


class TimerSource:
    """A change source that ticks on a fixed period: the poll-250 arm."""

    def __init__(self, period_s: float = POLL_PERIOD_MS / 1000.0):
        self.period = period_s
        self.next = time.perf_counter() + period_s

    def poll(self):
        from harness.skyfall_loop import Change

        now = time.perf_counter()
        if now >= self.next:
            self.next = now + self.period
            return [Change(now, "timer", "poll")]
        return []


def _frontmost_app(ax) -> str | None:
    try:
        pid = ax.front_pid()
        if pid is None:
            return None
        name = ax.attr(ax.app(pid), "AXTitle")
        return str(name) if name else None
    except Exception:
        return None


def _restore_frontmost(name: str | None, ax) -> None:
    if not name or name in ("reaction_target", "Skydive Reaction Target"):
        return
    try:
        subprocess.run(["open", "-a", name], capture_output=True, timeout=15)
    except Exception:
        pass


def _acquire_screen_lock(timeout: float = 600.0):
    import fcntl

    path = Path.home() / ".capy/locks/screen.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    deadline = time.time() + timeout
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except BlockingIOError:
            if time.time() >= deadline:
                fh.close()
                raise TimeoutError("screen lock busy")
            time.sleep(0.5)


def drive_live_arm(arm: str, seed: int, trials_n: int, log_path: Path,
                  hold=(0.06, 0.30), gap=(0.8, 1.6)) -> dict:
    from harness.driver_macos import CtypesAX
    from harness.elements import Element
    from harness.policy import Policy
    from harness.skyfall_loop import StreamSource, SkyfallLoop, tree_verify

    ax = CtypesAX()
    compile_target()
    if log_path.exists():
        log_path.unlink()
    model = None
    if arm == "notify-model":
        from harness.skyfall import SkyfallModel
        model = SkyfallModel(str(MODEL_PATH), cache_dir=str(CACHE_PATH))
    proc = subprocess.Popen([
        str(BIN), "--seed", str(seed), "--trials", str(trials_n),
        "--hold-min", str(hold[0]), "--hold-max", str(hold[1]),
        "--gap-min", str(gap[0]), "--gap-max", str(gap[1]),
        "--start-delay", "1.5", "--log", str(log_path)])

    # wait for the window, then attach the notification stream before the first show
    try:
        scan_pid(ax, proc.pid, WINDOW_TITLE)
    except Exception:
        proc.terminate()
        raise
    stream = None
    if arm == "poll-250":
        source = TimerSource()
        policy = Policy("pruner")
    else:
        from harness.skyfall_notify import NotificationStream
        stream = NotificationStream(proc.pid, ax=ax, targets=("app", "windows"),
                                    quiet_ms=12.0).start()
        source = StreamSource(stream, attr="changes", source="ax", pump_s=0.0005)
        policy = Policy("pruner") if arm == "notify-pruner" else Policy("model", model)

    reads = [0]
    read_costs: list[float] = []
    sent_times: list[float] = []
    obs_times: list[float] = []
    verify_absent: list[bool] = []
    last_observe_wall = [0.0]

    def observe():
        el, read_ms, nodes = read_target(ax, proc.pid)
        reads[0] += 1
        read_costs.append(read_ms)
        last_observe_wall[0] = time.time()
        return [Element(n.role, n.label, n.x, n.y, n.w, n.h, "ax", 1.0, {"path": n.path})
                for n in nodes]

    def act(action):
        el = action.element
        obs_times.append(last_observe_wall[0])
        handle = handle_for(ax, proc.pid, el.meta.get("path") or ())
        if handle is None:
            return
        from harness.pins import label_of, rect_of
        role, label = label_of(ax, handle)
        rect = rect_of(ax, handle)
        if (role != el.role or label.strip() != el.label.strip()
                or rect is None or abs(rect[0] - el.x) > 2 or abs(rect[1] - el.y) > 2):
            return
        sent_times.append(time.time())
        ax.perform(handle, "AXPress")

    def confirm(choice):
        # Close the gate->act window without changing the decision: the target
        # must still be present at the same rect (one cheap tree read).
        el = choice.element
        if el is None:
            return False
        fresh, read_ms, _ = read_target(ax, proc.pid)
        reads[0] += 1
        read_costs.append(read_ms)
        return fresh is not None and abs(fresh.x - el.x) <= 2 and abs(fresh.y - el.y) <= 2

    def verify(before, after, choice):
        verdict = tree_verify(before, after, choice)
        verify_absent.append(not any(
            e.role == "button" and e.label.strip().lower() == TARGET_LABEL.lower()
            for e in after))
        return verdict

    loop = SkyfallLoop("Click the Target button", source=source, observe=observe,
                       policy=policy, act=act, verify=verify,
                       confirm=None if arm == "poll-250" else confirm)
    t_end = time.time() + 1.5 + trials_n * (gap[1] + 0.6) + 10.0
    while time.time() < t_end:
        loop.run_once()
        log = read_log(log_path)
        if any(e.get("ev") == "end" for e in log):
            break
        time.sleep(0.002)
    if stream is not None:
        stream.stop()
    try:
        proc.wait(timeout=3.0)
    except subprocess.TimeoutExpired:
        proc.terminate()
    log = read_log(log_path)

    shows = {e["gen"]: e for e in log if e.get("ev") == "show"}
    changes = [e for e in log if e.get("ev") in ("hide", "move")]
    receipts = [e for e in log if e.get("ev") == "click"]
    used: set[int] = set()

    # trial kinds from the app's own log
    kinds: dict[int, str] = {}
    for gen in shows:
        if any(c.get("gen") == gen and c.get("ev") == "hide" for c in changes):
            kinds[gen] = "cancel"
        elif any(c.get("gen") == gen and c.get("ev") == "move" for c in changes):
            kinds[gen] = "move"
        else:
            kinds[gen] = "show"
    trials = [Trial(index=gen - 1, kind=kinds[gen], show_at=shows[gen]["t"],
                    change_at=next((c["t"] for c in changes if c.get("gen") == gen), None),
                    rect0=SLOT_A, rect1=SLOT_B) for gen in sorted(shows)]

    out_attempts: list[Attempt] = []
    acted_records = [r for r in loop.records if r.act_ms is not None]
    for i, sent in enumerate(sent_times):
        obs_at = obs_times[i] if i < len(obs_times) else sent
        receipt, ridx = None, None
        for j, r in enumerate(receipts):
            if j in used:
                continue
            if abs(r["t"] - sent) <= 0.5:
                receipt, ridx = r, j
                break
        post_absent = verify_absent[i] if i < len(verify_absent) else False
        decision_ms = (acted_records[i].decide_ms if i < len(acted_records) and
                       acted_records[i].decide_ms is not None else 0.0)
        if receipt is None:
            out_attempts.append(Attempt(0, time.time(), None, None, "gone", True, False,
                                        decision_ms, 0.0, 0, obs_at))
            continue
        used.add(ridx)
        gen = receipt.get("gen", 0)
        change_between = [c for c in changes if c.get("gen") == gen
                          and obs_at < c["t"] <= receipt["t"]]
        if not receipt.get("visible", False):
            outcome = "gone"
        elif any(c["ev"] == "move" for c in change_between):
            outcome = "moved"
        elif any(c["ev"] == "hide" for c in change_between):
            outcome = "gone"
        else:
            outcome = "ok"
        out_attempts.append(Attempt(gen, receipt["t"], None,
                                    tuple(receipt.get("ax", ())) or None,
                                    outcome, outcome != "ok",
                                    outcome == "ok" and post_absent,
                                    decision_ms, 0.0, 1 if arm == "notify-model" else 0,
                                    obs_at))

    stats = loop.stats()
    return {"name": arm, "trials": trials, "attempts": out_attempts, "reads": reads[0],
            "read_costs": read_costs, "calls": stats["model_calls"],
            "skipped": 0, "backend": "live", "basis": "live: real AX tree + AXObserver + AXPress",
            "loop": stats, "loop_records": [r.as_dict() for r in loop.records]}


def run_live(arms: list[str], seed: int, trials_n: int, outdir: Path) -> dict:
    """Run each arm in its own interpreter: a second live arm in the same
    process has stale AX/window-server state and misses windows (measured)."""
    import os

    outdir.mkdir(parents=True, exist_ok=True)
    isolated = os.environ.get("REACTION_LOCK_HELD") == "1"
    lock = ax_top = before = None
    if not isolated:
        from harness.driver_macos import CtypesAX
        lock = _acquire_screen_lock()
        ax_top = CtypesAX()
        before = _frontmost_app(ax_top)
        print(f"frontmost before: {before!r}", flush=True)
    rows = {}
    try:
        for arm in arms:
            arm_out = outdir / f"arm-{arm}-{seed}.json"
            if isolated:
                log_path = outdir / f"reaction-{arm}-{seed}.jsonl"
                result = drive_live_arm(arm, seed, trials_n, log_path)
                result.setdefault("basis", "live")
                rows[arm] = summarize(result)
                rows[arm]["log"] = str(log_path)
                rows[arm]["loop"] = result.get("loop")
                rows[arm]["loop_records"] = result.get("loop_records")
                continue
            cmd = [sys.executable, str(Path(__file__).resolve()), "--live",
                   "--arm", arm, "--seed", str(seed), "--trials", str(trials_n),
                   "--out", str(arm_out)]
            env = dict(os.environ, REACTION_LOCK_HELD="1")
            subprocess.run(cmd, env=env, check=True)
            data = json.loads(arm_out.read_text())
            rows[arm] = data["arms"][arm]
        if isolated:
            return {"mode": "live", "seed": seed, "trials_per_arm": trials_n,
                    "arms": rows, "gates": gates(rows)}
    finally:
        if not isolated:
            _restore_frontmost(before, ax_top)
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()
    return {"mode": "live", "seed": seed, "trials_per_arm": trials_n,
            "arms": rows, "gates": gates(rows)}


# ------------------------------------------------------------------- main


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--synthetic", action="store_true")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--all-arms", action="store_true")
    ap.add_argument("--arm", default="")
    ap.add_argument("--seed", type=int, default=20261225)
    ap.add_argument("--trials", type=int, default=36)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--compile-only", action="store_true")
    args = ap.parse_args()
    if args.compile_only:
        print(compile_target())
        return 0
    if args.synthetic == args.live:
        ap.error("choose exactly one of --synthetic / --live")
    if args.synthetic:
        result = run_synthetic(args.seed, args.trials)
    else:
        arms = (["poll-250", "notify-pruner", "notify-model"] if args.all_arms
                else [args.arm] if args.arm else [])
        if not arms:
            ap.error("--live needs --all-arms or --arm NAME")
        parent = args.out.parent
        result = run_live(arms, args.seed, args.trials,
                          parent if parent.name == "reaction-logs" else parent / "reaction-logs")
    args.out.write_text(json.dumps(result, indent=1))
    for name, row in result["arms"].items():
        print(f"{name:24s} p50 {row['reaction_p50_ms']} p95 {row['reaction_p95_ms']} "
              f"stale {row['stale_clicks']} verified {row['verified_rate']} "
              f"calls {row['model_calls']} reads {row['reads']}")
    for name, gate in result["gates"].items():
        print(f"  {name}: {'PASS' if gate['pass'] else 'FAIL'} {gate['detail']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
