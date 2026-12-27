"""The orchestrator on a fake event stream: no screen, no model, no GUI.

Every test runs the same `SkyfallLoop` the live harness runs: change events
from a fake source, a fake tree, the real pruner/hybrid `Policy` where the test
is about escalation, and a fake target app that counts stale clicks itself.
"""

from __future__ import annotations

import random
import unittest

from harness.elements import Element
from harness.policy import Choice, Policy
from harness.skyfall import Decision
from harness.skyfall_loop import (Change, CompositeSource, FakeClock, ListSource, QueueSource,
                                  SkyfallLoop, StreamSource, SystemClock, tree_verify)


def target(x: int = 100, y: int = 100, w: int = 80, h: int = 30, label: str = "Target") -> Element:
    return Element("button", label, x, y, w, h, "code")


def panel() -> Element:
    return Element("text", "Panel", 0, 0, 300, 20, "code")


# --------------------------------------------------------------- fake world


class FakeWorld:
    """A seedable screen plus a clock. `at` schedules a change, `tick` fires what is due."""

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

    def emit(self, at: float, kind: str, source: str = "fake") -> None:
        self.pending.append(Change(at=at, source=source, kind=kind))


class WorldSource:
    def __init__(self, world: FakeWorld):
        self.world = world

    def poll(self) -> list[Change]:
        self.world.tick()
        out = sorted(self.world.pending, key=lambda c: c.at)
        self.world.pending = []
        return out


class FakeTargetApp:
    """A screen with one target button. Counts hits and stale clicks independently."""

    def __init__(self, world: FakeWorld, *, observe_s: float = 0.012, act_s: float = 0.002):
        self.world = world
        self.target: Element | None = None
        self.observe_s = observe_s
        self.act_s = act_s
        self.hits: list[tuple[float, Element]] = []
        self.stale = 0
        self.observes = 0

    def tree(self) -> list[Element]:
        self.world.clock.advance(self.observe_s)
        self.observes += 1
        return [panel()] + ([self.target] if self.target is not None else [])

    def show(self, t: float, rect: tuple[int, int, int, int] = (100, 100, 80, 30)) -> None:
        x, y, w, h = rect
        self.target = target(x, y, w, h)
        self.world.emit(t, "show")

    def hide(self, t: float) -> None:
        if self.target is None:
            return
        self.target = None
        self.world.emit(t, "hide")

    def move(self, t: float, x: int, y: int) -> None:
        if self.target is None:
            return
        self.target = Element("button", self.target.label, x, y, self.target.w, self.target.h, "code")
        self.world.emit(t, "move")

    def act(self, action) -> dict:
        self.world.clock.advance(self.act_s)
        el = action.element
        if self.target is None:
            self.stale += 1
            return {"did": "stale, target gone"}
        if (el.role, el.label, el.x, el.y) != (self.target.role, self.target.label,
                                               self.target.x, self.target.y):
            self.stale += 1
            return {"did": "stale, target moved"}
        self.hits.append((self.world.clock.now(), el))
        t = self.world.clock.now()
        self.target = None
        self.world.emit(t, "clicked")
        return {"did": "click", "x": el.cx, "y": el.cy}


class TargetPolicy:
    """Picks the element named `label`; optionally spends fake time in the decision."""

    def __init__(self, world: FakeWorld | None = None, *, delay_s: float = 0.0,
                 label: str = "Target"):
        self.world = world
        self.delay_s = delay_s
        self.label = label
        self.calls = 0

    def choose(self, query: str, elements: list[Element]) -> Choice:
        self.calls += 1
        if self.world is not None and self.delay_s > 0:
            self.world.clock.advance(self.delay_s)
        for el in elements:
            if el.label == self.label:
                return Choice(el, "pruner", ms=self.delay_s * 1000)
        return Choice(None, "none", 0.0, detail="no target in the tree")


class FakeBurst:
    def __init__(self, seq: int, last: float, **names: int):
        self.seq, self.last, self.names = seq, last, names


class FakeModel:
    def __init__(self, index: int | None = 0, p: float = 0.9):
        self.index = index
        self.p = p
        self.seen: list[list[str]] = []

    def decide(self, task: str, elements: list[Element]) -> Decision:
        self.seen.append([e.label for e in elements])
        return Decision(index=self.index, p=self.p, ms=1.0, scores=[])


def drive(loop: SkyfallLoop, world: FakeWorld, until: float) -> list:
    """Run the loop through a fake timeline: deliver each event at its own time."""
    while world.clock.now() < until:
        world.tick()
        if world.pending:
            loop.run_once()
            continue
        nxt = world.next_t()
        if nxt is None or nxt > until:
            world.clock.t = until
            world.tick()
            if world.pending:
                loop.run_once()
            break
        world.clock.t = max(world.clock.now(), nxt)
    return loop.records


def rig(world=None, *, query="Click the Target button", delay_s=0.0, coalesce_ms=0.0,
        policy=None, confirm=None, observe_s=0.012, act_s=0.002):
    world = world or FakeWorld()
    app = FakeTargetApp(world, observe_s=observe_s, act_s=act_s)
    source = WorldSource(world)
    policy = policy if policy is not None else TargetPolicy(world, delay_s=delay_s)
    loop = SkyfallLoop(query, source=source, observe=app.tree, policy=policy,
                       act=app.act, clock=world.clock, coalesce_ms=coalesce_ms,
                       confirm=confirm)
    return world, app, source, loop


# ------------------------------------------------------------------- tests


class HappyPath(unittest.TestCase):
    def test_event_observe_decide_act_verify(self):
        world, app, source, loop = rig()
        world.at(0.0, lambda t: app.show(t))
        drive(loop, world, 0.2)

        self.assertEqual(len(app.hits), 1)
        self.assertEqual(app.stale, 0)
        verified = [r for r in loop.records if r.outcome == "verified"]
        self.assertEqual(len(verified), 1)
        rec = verified[0]
        self.assertTrue(rec.verified)
        self.assertEqual(rec.by, "pruner")
        self.assertEqual(rec.calls, 0)
        self.assertEqual(rec.events, 1)
        self.assertAlmostEqual(rec.react_ms, 12.0, places=1)   # event -> click issued
        self.assertEqual(app.observes, 5)       # snapshot + verify re-read + 2 settle polls + the idle pass

    def test_empty_source_does_no_work(self):
        world, app, source, loop = rig()
        self.assertEqual(loop.run_once(), [])
        self.assertEqual(app.observes, 0)
        self.assertEqual(loop.records, [])

    def test_no_target_is_idle_not_an_action(self):
        world, app, source, loop = rig()
        world.at(0.0, lambda t: world.emit(t, "focus"))
        drive(loop, world, 0.1)
        self.assertEqual(app.hits, [])
        self.assertEqual([r.outcome for r in loop.records], ["idle"])
        self.assertEqual(loop.stats()["acted"], 0)

    def test_verify_failure_is_reported_not_hidden(self):
        world = FakeWorld()
        tree = [panel(), target()]
        source = WorldSource(world)
        loop = SkyfallLoop("Click the Target button", source=source,
                           observe=lambda: tree, policy=Policy("pruner"),
                           act=lambda action: {"did": "no-op"}, clock=world.clock)
        world.at(0.0, lambda t: world.emit(t, "show"))
        drive(loop, world, 0.05)
        self.assertEqual([r.outcome for r in loop.records], ["unverified"])
        self.assertFalse(loop.records[0].verified)
        self.assertIn("unchanged", loop.records[0].reason)

    def test_exception_in_policy_is_recorded_as_error(self):
        class Boom:
            def choose(self, query, elements):
                raise RuntimeError("boom")

        world, app, source, loop = rig(policy=Boom())
        world.at(0.0, lambda t: world.emit(t, "show"))
        drive(loop, world, 0.05)
        self.assertEqual(loop.records[-1].outcome, "error")
        self.assertIn("boom", loop.records[-1].reason)
        self.assertEqual(app.hits, [])


class Escalation(unittest.TestCase):
    def test_pruner_answers_geometry_without_a_model(self):
        world = FakeWorld()
        tree = [Element("button", "Alpha button", 300, 240, 90, 40, "code"),
                Element("button", "Beta button", 820, 520, 180, 64, "code")]
        model = FakeModel(0)
        loop = SkyfallLoop("Click the smaller of the two buttons.", source=WorldSource(world),
                           observe=lambda: tree, policy=Policy("hybrid", model=model),
                           act=lambda a: tree.pop(0), clock=world.clock)
        world.at(0.0, lambda t: world.emit(t, "show"))
        loop.run_once()
        rec = loop.records[0]
        self.assertEqual(rec.by, "pruner")
        self.assertEqual(model.seen, [])
        self.assertEqual(rec.target["label"], "Alpha button")

    def test_model_only_where_the_pruner_declines(self):
        world = FakeWorld()
        tree = [Element("button", "Alpha button", 300, 240, 90, 40, "code"),
                Element("button", "Beta button", 820, 520, 180, 64, "code")]
        model = FakeModel(0)
        acted: list = []
        loop = SkyfallLoop("Click the button that goes back.", source=WorldSource(world),
                           observe=lambda: tree, policy=Policy("hybrid", model=model),
                           act=lambda a: (acted.append(a), tree.clear()), clock=world.clock)
        world.at(0.0, lambda t: world.emit(t, "show"))
        loop.run_once()
        rec = loop.records[0]
        self.assertEqual(rec.by, "model")
        self.assertEqual(rec.calls, 1)
        self.assertEqual(len(model.seen), 1)
        self.assertEqual(len(acted), 1)
        self.assertTrue(rec.verified)


class BargeIn(unittest.TestCase):
    def test_event_during_decide_cancels_the_pending_click(self):
        world, app, source, loop = rig(delay_s=0.200)
        world.at(0.0, lambda t: app.show(t))
        world.at(0.050, lambda t: app.hide(t))
        drive(loop, world, 0.6)

        self.assertEqual(app.hits, [])
        self.assertEqual(app.stale, 0)
        outcomes = [r.outcome for r in loop.records]
        self.assertIn("cancelled", outcomes)
        cancelled = next(r for r in loop.records if r.outcome == "cancelled")
        self.assertTrue(cancelled.barge_in)
        self.assertIn("decide", cancelled.reason)
        self.assertEqual(loop.stats()["stale_clicks"], 0)

    def test_target_move_during_decide_clicks_the_new_rect(self):
        world, app, source, loop = rig(delay_s=0.200)
        world.at(0.0, lambda t: app.show(t, (100, 100, 80, 30)))
        world.at(0.050, lambda t: app.move(t, 400, 300))
        drive(loop, world, 0.6)

        self.assertEqual(len(app.hits), 1)
        hit_at, element = app.hits[0]
        self.assertEqual((element.x, element.y), (400, 300))
        self.assertEqual(app.stale, 0)
        cancelled = [r for r in loop.records if r.outcome == "cancelled"]
        self.assertEqual(len(cancelled), 1)
        acted = [r for r in loop.records if r.outcome == "verified"]
        self.assertEqual(len(acted), 1)
        self.assertEqual(acted[0].target["x"], 400)
        # The second attempt is timed from the move (the newest event), not the show.
        self.assertAlmostEqual(acted[0].event_at, 0.050, places=3)
        self.assertAlmostEqual(cancelled[0].event_at, 0.000, places=3)

    def test_event_during_observe_cancels_before_deciding(self):
        world, app, source, loop = rig()
        fire = {"done": False}

        def observe():
            tree = app.tree()
            if not fire["done"]:
                fire["done"] = True
                world.clock.advance(0.001)
                world.emit(world.clock.now(), "focus")
            return tree

        loop.observe = observe
        world.at(0.0, lambda t: app.show(t))
        drive(loop, world, 0.3)

        self.assertEqual(loop.records[0].outcome, "cancelled")
        self.assertIn("observe", loop.records[0].reason)
        self.assertIsNone(loop.records[0].decide_ms)   # the cancelled attempt never decided
        self.assertEqual(loop.records[0].by, "none")
        self.assertEqual(len(app.hits), 1)
        self.assertEqual(app.stale, 0)

    def test_confirm_hook_can_veto_the_commit(self):
        world, app, source, loop = rig(confirm=lambda choice: False)
        world.at(0.0, lambda t: app.show(t))
        drive(loop, world, 0.2)

        self.assertEqual(app.hits, [])
        self.assertEqual(loop.records[0].outcome, "cancelled")
        self.assertIn("confirm", loop.records[0].reason)

    def test_a_burst_coalesces_into_one_decision(self):
        world, app, source, loop = rig(coalesce_ms=10)
        world.at(0.000, lambda t: app.show(t))
        world.at(0.003, lambda t: world.emit(t, "focus"))
        world.at(0.006, lambda t: world.emit(t, "value"))
        drive(loop, world, 0.2)

        self.assertEqual(len(app.hits), 1)
        acted = [r for r in loop.records if r.outcome == "verified"]
        self.assertEqual(len(acted), 1)
        self.assertEqual(acted[0].events, 3)
        self.assertEqual(app.observes, 5)           # snapshot + verify + 2 settle polls + the idle re-read

    def test_older_event_is_superseded_not_acted_on(self):
        world, app, source, loop = rig(delay_s=0.050)
        world.at(0.000, lambda t: app.show(t, (50, 50, 80, 30)))
        world.at(0.010, lambda t: app.move(t, 500, 450))
        world.at(0.020, lambda t: app.move(t, 700, 200))
        drive(loop, world, 0.5)

        self.assertEqual(len(app.hits), 1)
        self.assertEqual((app.hits[0][1].x, app.hits[0][1].y), (700, 200))
        self.assertEqual(app.stale, 0)


class SourcesAndStats(unittest.TestCase):
    def test_composite_merges_and_sorts(self):
        a = ListSource([Change(0.02, "capture", "tile-diff")])
        b = ListSource([Change(0.01, "ax", "AXLayoutChanged")])
        merged = CompositeSource(a, b).poll()
        self.assertEqual([c.kind for c in merged], ["AXLayoutChanged", "tile-diff"])

    def test_queue_source_drains_without_blocking(self):
        q = QueueSource()
        q.push(Change(0.3, "ax", "b"))
        q.push(Change(0.1, "ax", "a"))
        self.assertEqual([c.kind for c in q.poll()], ["a", "b"])
        self.assertEqual(q.poll(), [])

    def test_accept_filter_drops_irrelevant_noise(self):
        world, app, source, loop = rig()
        loop.accept = lambda c: c.kind == "show"
        world.at(0.0, lambda t: world.emit(t, "focus"))
        drive(loop, world, 0.1)
        self.assertEqual(loop.records, [])
        self.assertEqual(app.observes, 0)

    def test_system_clock_is_monotonic(self):
        clock = SystemClock()
        self.assertGreaterEqual(clock.now(), 0.0)
        a = clock.now()
        clock.sleep(0.001)
        self.assertGreater(clock.now(), a)

    def test_stream_source_reads_new_entries_only(self):
        stream = type("S", (), {"changes": [FakeBurst(0, 1.00, AXLayoutChanged=3)]})()
        source = StreamSource(stream, attr="changes", source="ax")
        first = source.poll()
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0].at, 1.00)
        self.assertEqual(first[0].source, "ax")
        self.assertIn("AXLayoutChanged", first[0].kind)
        self.assertEqual(source.poll(), [])
        stream.changes.append(FakeBurst(1, 1.20, AXValueChanged=1))
        self.assertEqual([c.at for c in source.poll()], [1.20])


class FakeStreamTrials(unittest.TestCase):
    """24 seeded trials on the fake stream: the shape of the bar, in simulation.

    This is NOT a measurement of the Mac. It checks the loop's own bookkeeping:
    every hit is verified by a re-read, stale clicks stay zero when targets are
    cancelled or moved mid-flight, and the reaction stays inside the budget with
    the measured component latencies plugged in as fakes (12 ms tree read,
    0.2 ms pruner, 13 ms notification delay, 2 ms act).
    """

    def test_twenty_four_seeded_trials(self):
        rng = random.Random(20261225)
        world = FakeWorld()
        app = FakeTargetApp(world, observe_s=0.012, act_s=0.002)
        source = WorldSource(world)
        loop = SkyfallLoop("Click the Target button", source=source, observe=app.tree,
                           policy=TargetPolicy(world, delay_s=0.0002), act=app.act,
                           clock=world.clock)
        trials: list[dict] = []
        spacing = 0.7
        arrivals: dict[int, float] = {}
        for i in range(24):
            t0 = 0.05 + i * spacing
            rect = (rng.randint(40, 700), rng.randint(40, 500), 80, 30)
            kind = rng.choices(["show", "cancel", "move"], weights=[4, 3, 3])[0]
            arrivals[i] = t0

            def show(t, rect=rect, i=i):
                app.show(t, rect)
                world.at(t + 0.013, lambda tt: world.emit(tt, "show"))

            world.at(t0, show)
            if kind == "cancel":
                world.at(t0 + rng.uniform(0.005, 0.08),
                         lambda t: app.hide(t))
            elif kind == "move":
                nx, ny = rng.randint(40, 700), rng.randint(40, 500)
                world.at(t0 + rng.uniform(0.002, 0.06), lambda t, nx=nx, ny=ny: app.move(t, nx, ny))
            trials.append({"i": i, "t0": t0, "kind": kind, "rect": rect})

        drive(loop, world, 0.05 + 24 * spacing + 0.5)
        stats = loop.stats()

        self.assertEqual(app.stale, 0)
        self.assertGreaterEqual(len(app.hits), 16)
        self.assertEqual(stats["verified"], len(app.hits))
        self.assertEqual(stats["unverified"], 0)
        self.assertEqual(stats["errors"], 0)
        self.assertEqual(stats["stale_clicks"], 0)
        # Reaction from the change (not from event arrival): act_time - change_time.
        reactions = []
        act_times = sorted(t for t, _ in app.hits)
        change_times = [tr["t0"] for tr in sorted(trials, key=lambda tr: tr["t0"])]
        # Each act belongs to a trial by nearest preceding change; measure conservatively.
        for at in act_times:
            prior = [ct for ct in change_times if ct <= at]
            if prior:
                reactions.append((at - prior[-1]) * 1000.0)
        reactions.sort()
        p50 = reactions[len(reactions) // 2]
        self.assertLessEqual(p50, 300.0, f"simulated reaction p50 {p50:.1f} ms")
        # At least one attempt was cancelled at a gate instead of acted on stale.
        self.assertGreaterEqual(stats["cancelled"], 1)


class StreamPumpTests(unittest.TestCase):
    def test_stream_source_pumps_run_loop_inside_poll(self):
        from harness.skyfall_loop import StreamSource

        class FakeStream:
            def __init__(self):
                self.pumps = []
                self.changes = []

            def pump(self, seconds):
                self.pumps.append(seconds)
                if len(self.pumps) == 1:
                    from types import SimpleNamespace
                    self.changes.append(SimpleNamespace(seq=0, first=1.0, last=1.2))

        stream = FakeStream()
        source = StreamSource(stream, pump_s=0.001)
        events = source.poll()
        self.assertEqual(stream.pumps, [0.001])
        self.assertEqual(len(events), 1)
        self.assertAlmostEqual(events[0].at, 1.2)


class SettleRetryTests(unittest.TestCase):
    def test_a_click_that_raced_a_settling_panel_is_retried_after_the_wait(self):
        world = FakeWorld()
        tree = [panel(), target()]
        state = {"clicks": 0, "dismissed": False}

        def observe():
            return [panel()] if state["dismissed"] else list(tree)

        def act(action):
            state["clicks"] += 1
            if state["clicks"] >= 2:
                state["dismissed"] = True
            return {"did": "click"}

        loop = SkyfallLoop("Click the Target button", source=WorldSource(world),
                           observe=observe, policy=Policy("pruner"), act=act,
                           clock=world.clock, settle_retry_s=0.35)
        world.at(0.0, lambda t: world.emit(t, "show"))
        loop.run_once()
        rec = loop.records[-1]
        self.assertEqual(rec.outcome, "verified")
        self.assertTrue(rec.verified)
        self.assertEqual(state["clicks"], 2)
        self.assertIn("settle", rec.reason)
        self.assertGreaterEqual(world.clock.now(), 0.35)

    def test_a_tree_that_settles_on_its_own_needs_no_second_click(self):
        world = FakeWorld()
        tree = [panel(), target()]
        state = {"clicks": 0, "dismissed": False}

        def observe():
            if state["clicks"] and world.clock.now() >= 0.35:
                state["dismissed"] = True
            return [panel()] if state["dismissed"] else list(tree)

        def act(action):
            state["clicks"] += 1
            return {"did": "click"}

        loop = SkyfallLoop("Click the Target button", source=WorldSource(world),
                           observe=observe, policy=Policy("pruner"), act=act,
                           clock=world.clock, settle_retry_s=0.35)
        world.at(0.0, lambda t: world.emit(t, "show"))
        loop.run_once()
        rec = loop.records[-1]
        self.assertEqual(rec.outcome, "verified")
        self.assertEqual(state["clicks"], 1)
        self.assertIn("is gone", rec.reason)

    def test_a_change_after_the_first_read_is_caught_by_the_settle_poll(self):
        world = FakeWorld()
        tree = [panel(), target()]
        state = {"clicks": 0, "dismissed": False}

        def observe():
            if state["clicks"] and world.clock.now() >= 0.4:
                state["dismissed"] = True
            return [panel()] if state["dismissed"] else list(tree)

        def act(action):
            state["clicks"] += 1
            return {"did": "click"}

        loop = SkyfallLoop("Click the Target button", source=WorldSource(world),
                           observe=observe, policy=Policy("pruner"), act=act,
                           clock=world.clock)
        world.at(0.0, lambda t: world.emit(t, "show"))
        loop.run_once()
        rec = loop.records[-1]
        self.assertEqual(rec.outcome, "verified")
        self.assertEqual(state["clicks"], 1)
        self.assertGreaterEqual(world.clock.now(), 0.4)

    def test_an_unchanged_tree_is_polled_to_the_cap_then_unverified(self):
        world = FakeWorld()
        tree = [panel(), target()]
        loop = SkyfallLoop("Click the Target button", source=WorldSource(world),
                           observe=lambda: tree, policy=Policy("pruner"),
                           act=lambda action: {"did": "click"}, clock=world.clock)
        world.at(0.0, lambda t: world.emit(t, "show"))
        loop.run_once()
        rec = loop.records[-1]
        self.assertEqual(rec.outcome, "unverified")
        self.assertGreaterEqual(world.clock.now(), 1.2)

    def test_without_a_settle_wait_an_unchanged_tree_is_not_retried(self):
        world = FakeWorld()
        tree = [panel(), target()]
        clicks = []

        loop = SkyfallLoop("Click the Target button", source=WorldSource(world),
                           observe=lambda: tree, policy=Policy("pruner"),
                           act=lambda action: clicks.append(action) or {"did": "click"},
                           clock=world.clock)
        world.at(0.0, lambda t: world.emit(t, "show"))
        loop.run_once()
        rec = loop.records[-1]
        self.assertEqual(rec.outcome, "unverified")
        self.assertEqual(len(clicks), 1)


if __name__ == "__main__":
    unittest.main()
