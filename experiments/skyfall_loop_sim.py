"""Fake-stream check of `harness/skyfall_loop.py`: virtual time, 36 trials, two arms.

This is NOT a measurement of the Mac. It runs the orchestrator over a synthetic
target app with the measured component latencies plugged in as constants, to
check the loop's own behaviour: p50 reaction, zero stale clicks, every action
verified by a re-read, and barge-in cancels when a newer event arrives mid-flight.

Protocol (frozen in results/skyfall-loop.md before this ran): 36 trials, 24 show,
6 cancel, 6 move; holds 60-300 ms; move delta (+140, +40); seed 20261225;
notification delivery 13 ms, tree read 8 ms, click 6 ms, pruner 0.2 ms, model
N(210, 90) ms clipped to [120, 420].
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from harness.elements import Element
from harness.policy import Choice
from harness.skyfall_loop import Change, FakeClock, SkyfallLoop

NOTIFY_S = 0.013
READ_S = 0.008
CLICK_S = 0.006
PRUNER_S = 0.0002


class World:
    def __init__(self):
        self.clock = FakeClock(0.0)
        self.timeline: list[tuple[float, int, object]] = []
        self.seq = 0
        self.pending: list[Change] = []

    def at(self, t: float, fn) -> None:
        self.timeline.append((t, self.seq, fn))
        self.seq += 1
        self.timeline.sort(key=lambda row: (row[0], row[1]))

    def next_t(self) -> float | None:
        return self.timeline[0][0] if self.timeline else None

    def tick(self) -> None:
        while self.timeline and self.timeline[0][0] <= self.clock.now() + 1e-12:
            t, _, fn = self.timeline.pop(0)
            fn(t)

    def emit(self, at: float, kind: str) -> None:
        self.pending.append(Change(at=at, source="ax", kind=kind))


class Source:
    def __init__(self, world: World):
        self.world = world

    def poll(self) -> list[Change]:
        self.world.tick()
        out = sorted(self.world.pending, key=lambda c: c.at)
        self.world.pending = []
        return out


class App:
    def __init__(self, world: World):
        self.world = world
        self.target: Element | None = None
        self.hits: list[tuple[float, Element, int]] = []
        self.stale = 0

    def tree(self) -> list[Element]:
        self.world.clock.advance(READ_S)
        return [Element("text", "Panel", 0, 0, 400, 24, "code")] + (
            [self.target] if self.target is not None else [])

    def set_target(self, rect: tuple[int, int, int, int] | None, generation: int) -> None:
        if rect is None:
            self.target = None
            return
        x, y, w, h = rect
        self.target = Element("button", "Target", x, y, w, h, "code", 1.0,
                              {"generation": generation})

    def act(self, action) -> dict:
        self.world.tick()
        el = action.element
        gen = (el.meta or {}).get("generation", -1)
        self.world.clock.advance(CLICK_S)
        if self.target is None:
            self.stale += 1
            return {"did": "stale, target gone"}
        if (el.x, el.y) != (self.target.x, self.target.y):
            self.stale += 1
            return {"did": "stale, target moved"}
        self.hits.append((self.world.clock.now(), el, gen))
        self.target = None
        return {"did": "click"}


class Policy:
    def __init__(self, world: World, rng: random.Random, model: bool):
        self.world = world
        self.rng = rng
        self.model = model
        self.calls = 0

    def choose(self, query: str, elements: list[Element]) -> Choice:
        self.calls += 1
        if self.model:
            delay = min(0.420, max(0.120, self.rng.gauss(0.210, 0.090)))
        else:
            delay = PRUNER_S
        self.world.clock.advance(delay)
        for el in elements:
            if el.label == "Target":
                return Choice(el, "model" if self.model else "pruner", ms=delay * 1000,
                              calls=1 if self.model else 0)
        return Choice(None, "none", 0.0, detail="no target")


def make_trials(seed: int, show: int = 24, cancel: int = 6, move: int = 6) -> list[dict]:
    rng = random.Random(seed)
    kinds = ["show"] * show + ["cancel"] * cancel + ["move"] * move
    rng.shuffle(kinds)
    trials, t = [], 0.2
    for i, kind in enumerate(kinds):
        x, y = rng.randint(60, 700), rng.randint(60, 420)
        trials.append({"i": i, "kind": kind, "rect": (x, y, 90, 36),
                       "at": t, "hold": rng.uniform(0.060, 0.300)})
        t += rng.uniform(0.8, 1.6)
    return trials


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    return round(v[min(len(v) - 1, int(round(q * (len(v) - 1))))], 2)


def run_arm(model: bool, seed: int = 20261225) -> dict:
    trials = make_trials(seed)
    world = World()
    app = App(world)
    source = Source(world)
    rng = random.Random(seed + (1 if model else 0))
    loop = SkyfallLoop("Click the Target button", source=source, observe=app.tree,
                       policy=Policy(world, rng, model), act=app.act, clock=world.clock)
    gen = 0
    for tr in trials:
        gen += 1
        rect = tr["rect"]
        t0 = tr["at"]
        hold = tr["hold"]

        def show(t, rect=rect, gen=gen):
            app.set_target(rect, gen)

        world.at(t0, show)
        world.at(t0 + NOTIFY_S, lambda t: world.emit(t, "show"))
        if tr["kind"] == "cancel":
            world.at(t0 + hold, lambda t, gen=gen: (
                app.set_target(None, gen) if (app.target and (app.target.meta or {}).get("generation") == gen) else None))
            world.at(t0 + hold + NOTIFY_S, lambda t: world.emit(t, "hide"))
        elif tr["kind"] == "move":
            x, y, w, h = rect

            def move(t, x=x, y=y, w=w, h=h, gen=gen):
                if app.target and (app.target.meta or {}).get("generation") == gen:
                    app.set_target((x + 140, y + 40, w, h), gen)

            world.at(t0 + hold, move)
            world.at(t0 + hold + NOTIFY_S, lambda t: world.emit(t, "move"))

    end = trials[-1]["at"] + 1.5
    while world.clock.now() < end:
        world.tick()
        if world.pending:
            loop.run_once()
            continue
        nxt = world.next_t()
        if nxt is None or nxt > end:
            world.clock.t = end
            world.tick()
            if world.pending:
                loop.run_once()
            break
        world.clock.t = max(world.clock.now(), nxt)

    stats = loop.stats()
    show_trials = [tr for tr in trials if tr["kind"] == "show"]
    show_at = {tr["i"]: tr["at"] for tr in show_trials}
    reactions = []
    show_hits = 0
    for act_at, el, hit_gen in app.hits:
        tr = next((t for t in show_trials if t["i"] == hit_gen - 1), None)
        if tr is not None:
            show_hits += 1
            reactions.append((act_at - tr["at"]) * 1000.0)
    acted = [r for r in loop.records if r.outcome in ("verified", "unverified")]
    return {
        "arm": "loop-model" if model else "loop-pruner",
        "basis": "simulated (virtual time)",
        "trials": len(trials),
        "show_trials": len(show_trials),
        "hits_total": len(app.hits),
        "show_hits": show_hits,
        "show_hit_rate": round(show_hits / len(show_trials), 3),
        "stale_clicks": app.stale,
        "verified": stats["verified"],
        "unverified": stats["unverified"],
        "verified_rate": round(stats["verified"] / max(len(acted), 1), 3),
        "cancelled": stats["cancelled"],
        "barge_in_cancels": sum(1 for r in loop.records if r.barge_in),
        "react_p50_ms": pct(reactions, 0.5),
        "react_p95_ms": pct(reactions, 0.95),
        "decide_p50_ms": stats["decide_p50_ms"],
        "model_calls": stats["model_calls"],
        "records": len(loop.records),
        "outcomes": {k: sum(1 for r in loop.records if r.outcome == k)
                     for k in ("verified", "unverified", "idle", "cancelled", "error")},
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=20261225)
    parser.add_argument("--out", default="results/skyfall-loop-sim.json")
    args = parser.parse_args()
    rows = [run_arm(False, args.seed), run_arm(True, args.seed)]
    payload = {"seed": args.seed, "basis": "simulated (virtual time), not a Mac measurement",
               "arms": rows}
    Path(args.out).write_text(json.dumps(payload, indent=2) + "\n")
    for row in rows:
        print(f"{row['arm']:12s} show {row['show_hits']}/{row['show_trials']} "
              f"stale {row['stale_clicks']} verified {row['verified']}/{row['verified']+row['unverified']} "
              f"cancelled {row['cancelled']} p50 {row['react_p50_ms']} ms "
              f"p95 {row['react_p95_ms']} ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
