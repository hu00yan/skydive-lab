"""The event-driven Skydive loop: change -> snapshot -> decide -> gate -> act -> re-read.

The published Skydive loop has a 607 ms stale-click blind spot: it decides from
one tree and acts after the screen has moved on. Every stage between the event
and the click is therefore a gate in this loop:

    event(s)            a source (capture diff, AX notification, or a fake) says
                        the tree may have changed; `Change.at` is the clock time
                        the change happened
    snapshot            one tree read (`observe`) -- the only tree this decision
                        is allowed to look at
    decide              `policy.choose(query, elements)`: the deterministic
                        pruner first (0.2 ms), the on-device model only where it
                        declines -- exactly the `harness.policy` contract
    barge-in gate       before every commit, poll again; a newer event cancels
                        the pending action and the newest tree is re-read
    act                 the injected action callback (driver.act in the live run)
    verify              re-read the tree and check that it actually changed

The loop owns no I/O of its own. `source`, `observe`, `policy`, `act`, and
`verify` are injected, so the whole thing runs headless on a fake event stream
and a fake clock, and the live harness only has to wrap its real event streams
in a `poll() -> list[Change]` object.
"""

from __future__ import annotations

import queue
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from .elements import Element
from .verify import Verdict


@dataclass(frozen=True)
class Change:
    """One screen-change event. `at` is on the loop's clock (perf_counter)."""

    at: float
    source: str = ""            # "ax" | "capture" | "fake"
    kind: str = ""              # notification name or "tile-diff"
    detail: dict = field(default_factory=dict)


class Source(Protocol):
    def poll(self) -> list[Change]:
        """Return every change seen since the last poll; never block."""


class SystemClock:
    def now(self) -> float:
        return time.perf_counter()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


class FakeClock:
    """A clock tests can step; every `sleep` is a deterministic advance."""

    def __init__(self, t: float = 0.0):
        self.t = float(t)

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self.t += seconds

    def advance(self, seconds: float) -> None:
        if seconds > 0:
            self.t += seconds


class ListSource:
    """In-memory source. `emit` is immediate; `schedule` releases by clock time."""

    def __init__(self, changes: list[Change] | None = None, clock: FakeClock | None = None):
        self._pending: list[Change] = list(changes or [])
        self._scheduled: list[Change] = []
        self.clock = clock

    def emit(self, change: Change) -> None:
        self._pending.append(change)

    def schedule(self, change: Change) -> None:
        self._scheduled.append(change)
        self._scheduled.sort(key=lambda c: c.at)

    def next_scheduled_at(self) -> float | None:
        return self._scheduled[0].at if self._scheduled else None

    def poll(self) -> list[Change]:
        if self.clock is not None and self._scheduled:
            now = self.clock.now()
            due = [c for c in self._scheduled if c.at <= now]
            if due:
                self._scheduled = [c for c in self._scheduled if c.at > now]
                self._pending.extend(due)
        out = sorted(self._pending, key=lambda c: c.at)
        self._pending = []
        return out


class QueueSource:
    """Thread-safe adapter for a real listener thread: push from the callback."""

    def __init__(self):
        self._q: queue.Queue[Change] = queue.Queue()

    def push(self, change: Change) -> None:
        self._q.put(change)

    def poll(self) -> list[Change]:
        out: list[Change] = []
        while True:
            try:
                out.append(self._q.get_nowait())
            except queue.Empty:
                break
        out.sort(key=lambda c: c.at)
        return out


class CompositeSource:
    """Merge several sources of change (capture + AX, say) into one stream."""

    def __init__(self, *sources: Source):
        self.sources = list(sources)

    def poll(self) -> list[Change]:
        out: list[Change] = []
        for source in self.sources:
            out.extend(source.poll())
        out.sort(key=lambda c: c.at)
        return out


class StreamSource:
    """Cursor-adapter for a stream that keeps its own list (Skyfall notify/capture).

    If the stream has a `pump(seconds)` method (an AXObserver run-loop source),
    `poll()` pumps it for `pump_s` first so callbacks are delivered and quiet
    bursts close before the cursor reads them. `attr` is the list attribute:
    "changes" for `skyfall_notify.NotificationStream` (fields `first`/`last`,
    perf_counter), "events" for `skyfall_capture.CaptureStream` (field `t_wall`,
    epoch seconds -- converted onto the loop's clock).
    """

    def __init__(self, stream: Any, *, attr: str = "changes", source: str = "",
                 clock=None, pump_s: float = 0.0005):
        self.stream = stream
        self.attr = attr
        self.source = source
        self.clock = clock
        self.pump_s = max(0.0, float(pump_s))
        self.seen = 0

    def poll(self) -> list[Change]:
        pump = getattr(self.stream, "pump", None)
        if callable(pump):
            pump(self.pump_s)
        items = list(getattr(self.stream, self.attr, []) or [])
        if len(items) < self.seen:
            self.seen = 0
        fresh = items[self.seen:]
        self.seen = len(items)
        out: list[Change] = []
        for item in fresh:
            at = getattr(item, "last", None)
            if at is None:
                at = getattr(item, "at", None)
            if at is None:
                wall = getattr(item, "t_wall", None)
                if wall is None:
                    at = (self.clock or SystemClock()).now()
                else:
                    at = time.perf_counter() - (time.time() - float(wall))
            kind = getattr(item, "kind", None) or getattr(item, "name", None) or ""
            names = getattr(item, "names", None)
            if isinstance(names, dict) and names:
                kind = ",".join(f"{k}x{v}" for k, v in sorted(names.items()))
            seq = getattr(item, "seq", len(out))
            out.append(Change(float(at), self.source, kind, {"seq": seq}))
        out.sort(key=lambda c: c.at)
        return out


@dataclass
class Action:
    kind: str        # "click" | "press" | ...
    element: Element
    query: str = ""


@dataclass
class Record:
    outcome: str                 # verified | unverified | idle | cancelled | error
    event_at: float              # newest event that triggered this attempt
    seen_at: float               # when the snapshot was taken
    observe_ms: float | None
    decide_ms: float | None
    react_ms: float | None       # newest event time -> action issued
    act_ms: float | None         # act callback duration
    verify_ms: float | None
    by: str = "none"             # pruner | model | none
    calls: int = 0               # model calls spent on this attempt
    target: dict | None = None
    verified: bool | None = None
    reason: str = ""
    events: int = 0
    barge_in: bool = False

    def as_dict(self) -> dict:
        return {k: v for k, v in vars(self).items()}


def _key(el: Element) -> tuple:
    meta = el.meta or {}
    return (el.role, el.label, el.x, el.y, el.w, el.h,
            meta.get("value") if not isinstance(meta.get("value"), (list, dict)) else None,
            bool(meta.get("focused")), bool(meta.get("selected")))


def tree_digest(elements: list[Element]) -> tuple:
    return tuple(_key(e) for e in elements)


def settle_tree(observe: Callable[[], list[Element]], before: list[Element],
                after: list[Element], *, clock: Any, poll_s: float = 0.05,
                quiet_s: float = 0.15, cap_s: float = 1.2) -> list[Element]:
    """Poll the tree after an action until it stops changing (quiet `quiet_s`), capped.

    The read right after a click or key can still be the old tree: a permission
    card animating in, a focus ring one frame late, a menu closing. Polling
    until ~150 ms pass with no change (cap 1.2 s) gives the action its chance
    to land before the verify decides it did nothing. A tree that never
    changes before the cap is returned unchanged and verifies as such.
    """
    if cap_s <= 0:
        return after
    deadline = clock.now() + cap_s
    last = tree_digest(after)
    changed_at = clock.now() if tree_digest(before) != last else None
    while clock.now() < deadline:
        if changed_at is not None and clock.now() - changed_at >= quiet_s:
            break
        clock.sleep(poll_s)
        try:
            fresh = list(observe() or [])
        except Exception:  # noqa: BLE001 - a failed re-read keeps the last tree
            break
        key = tree_digest(fresh)
        if key != last:
            last = key
            after = fresh
            changed_at = clock.now()
    return after


def tree_verify(before: list[Element], after: list[Element], choice: Any) -> Verdict:
    """The default re-read check: did the tree actually change after the action?

    The cheap version has no semantics. A target that is gone is the strongest
    signal; a tree that changed while the target stayed is reported changed at a
    lower confidence; an unchanged tree is never a verification. Callers who
    know the expected effect (a menu appears, text is typed) pass their own.
    """
    target = getattr(choice, "element", None)
    if target is None:
        return Verdict(False, "no target was chosen", 0.0)
    still = any(_key(e) == _key(target) for e in after)
    if tree_digest(before) == tree_digest(after):
        return Verdict(False, f"tree re-read unchanged; {target.role}:{target.label!r} still present", 0.8)
    if not still:
        return Verdict(True, f"tree re-read: {target.role}:{target.label!r} is gone after the action", 0.9)
    return Verdict(True, f"tree re-read: tree changed, {target.role}:{target.label!r} still present", 0.5)


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return round(ordered[index], 2)


class SkyfallLoop:
    """Change-driven orchestrator. One event (or burst) -> at most one verified action."""

    VALID_OUTCOMES = ("verified", "unverified", "idle", "cancelled", "error")

    def __init__(self, query: str, *, source: Source,
                 observe: Callable[[], list[Element]],
                 policy: Any,                      # .choose(query, elements) -> Choice
                 act: Callable[[Action], Any],
                 verify: Callable[[list[Element], list[Element], Any], Verdict] = tree_verify,
                 clock: Any = None,
                 coalesce_ms: float = 0.0,
                 accept: Callable[[Change], bool] | None = None,
                 confirm: Callable[[Any], bool] | None = None,
                 barge: Callable[[Change], bool] | None = None,
                 max_attempts: int = 64,
                 settle_retry_s: float = 0.0,
                 settle_poll_s: float = 0.05,
                 settle_quiet_s: float = 0.15,
                 settle_cap_s: float = 1.2):
        self.query = query
        self.source = source
        self.observe = observe
        self.policy = policy
        self.act = act
        self.verify = verify
        self.clock = clock or SystemClock()
        self.coalesce = max(0.0, coalesce_ms) / 1000.0
        self.accept = accept
        self.confirm = confirm
        self.barge = barge
        self.max_attempts = max(1, max_attempts)
        self.settle_retry_s = max(0.0, float(settle_retry_s or 0.0))
        self.settle_poll_s = max(0.0, float(settle_poll_s))
        self.settle_quiet_s = max(0.0, float(settle_quiet_s))
        self.settle_cap_s = max(0.0, float(settle_cap_s))
        self.records: list[Record] = []
        self.stale_clicks = 0
        self.halted = False

    def poll(self) -> list[Change]:
        events = list(self.source.poll() or [])
        if self.accept is not None:
            events = [e for e in events if self.accept(e)]
        events.sort(key=lambda c: c.at)
        return events

    def _gather(self, pending: list[Change]) -> list[Change]:
        """Coalesce a burst: wait until `coalesce` seconds of quiet since the latest."""
        if self.coalesce <= 0:
            return pending
        while True:
            latest = max(e.at for e in pending)
            due = latest + self.coalesce
            now = self.clock.now()
            if now >= due:
                return pending
            self.clock.sleep(min(due - now, 0.01))
            pending.extend(self.poll())

    def _query(self, elements: list[Element]) -> str:
        return self.query(elements) if callable(self.query) else self.query

    def run_once(self) -> list[Record]:
        """Drain what is due now and process it; an empty source does no work."""
        if self.halted:
            self.poll()
            return []
        pending = self.poll()
        if not pending:
            return []
        made: list[Record] = []
        for _ in range(self.max_attempts):
            if not pending:
                break
            pending = self._gather(pending)
            if self.barge is not None:
                stop = [e for e in pending if self.barge(e)]
                if stop:
                    last = stop[-1]
                    detail = last.detail or {}
                    record = self._make(
                        pending, max(e.at for e in pending), len(pending), self.clock.now(),
                        None, None, None, None, None, None, "cancelled",
                        barge_in=True, reason=f"barge-in: {detail.get('keyword') or last.kind}")
                    self.records.append(record)
                    made.append(record)
                    self.halted = True
                    break
            record, newer = self._attempt(pending)
            self.records.append(record)
            made.append(record)
            if self.halted:
                self.poll()
                break
            if not newer:
                break
            pending = newer
        return made

    def run(self, seconds: float | None = None, *, wait_ms: float = 10.0) -> list[Record]:
        """Poll loop for live use; returns when `seconds` elapse (or never, if None)."""
        deadline = None if seconds is None else self.clock.now() + seconds
        while (not self.halted) and (deadline is None or self.clock.now() < deadline):
            made = self.run_once()
            if not made and wait_ms > 0:
                left = None if deadline is None else deadline - self.clock.now()
                step = wait_ms / 1000.0 if left is None else min(wait_ms / 1000.0, max(left, 0.0))
                if step > 0:
                    self.clock.sleep(step)
        return self.records

    # ------------------------------------------------------------- one attempt

    def _attempt(self, pending: list[Change]) -> tuple[Record, list[Change]]:
        trigger_at = max(e.at for e in pending)
        n_events = len(pending)
        seen_at = self.clock.now()

        t0 = self.clock.now()
        try:
            elements = list(self.observe() or [])
            observe_ms: float | None = (self.clock.now() - t0) * 1000.0
        except Exception as exc:
            return self._make(pending, trigger_at, n_events, seen_at, None, None,
                              None, None, None, None, "error",
                              reason=f"observe: {exc!r}"), []

        newer = self.poll()
        if newer:
            return self._make(pending, trigger_at, n_events, seen_at, observe_ms,
                              None, None, None, None, None, "cancelled",
                              reason="event during observe", barge_in=True), newer

        query = self._query(elements)
        t1 = self.clock.now()
        try:
            choice = self.policy.choose(query, elements)
        except Exception as exc:
            return self._make(pending, trigger_at, n_events, seen_at, observe_ms,
                              (self.clock.now() - t1) * 1000.0, None, None, None, None,
                              "error", reason=f"policy: {exc!r}"), []
        decide_ms = (self.clock.now() - t1) * 1000.0
        by = getattr(choice, "by", "none")
        calls = int(getattr(choice, "calls", 0) or 0)
        element = getattr(choice, "element", None)
        target = None if element is None else {
            "role": element.role, "label": element.label,
            "x": element.x, "y": element.y, "w": element.w, "h": element.h}

        newer = self.poll()
        if newer:
            return self._make(pending, trigger_at, n_events, seen_at, observe_ms, decide_ms,
                              None, None, None, target, "cancelled", by=by, calls=calls,
                              reason="event during decide", barge_in=True), newer

        if element is None:
            return self._make(pending, trigger_at, n_events, seen_at, observe_ms, decide_ms,
                              None, None, None, None, "idle", by=by, calls=calls,
                              reason=getattr(choice, "detail", "") or "no target"), []

        if self.confirm is not None:
            try:
                ok = bool(self.confirm(choice))
            except Exception as exc:
                return self._make(pending, trigger_at, n_events, seen_at, observe_ms, decide_ms,
                                  None, None, None, target, "error", by=by, calls=calls,
                                  reason=f"confirm: {exc!r}"), []
            if not ok:
                return self._make(pending, trigger_at, n_events, seen_at, observe_ms, decide_ms,
                                  None, None, None, target, "cancelled", by=by, calls=calls,
                                  reason="confirm rejected the pending action", barge_in=True), []

        newer = self.poll()
        if newer:
            return self._make(pending, trigger_at, n_events, seen_at, observe_ms, decide_ms,
                              None, None, None, target, "cancelled", by=by, calls=calls,
                              reason="event at the commit gate", barge_in=True), newer

        action = Action("click", element, query)
        act_started = self.clock.now()
        react_ms = (act_started - trigger_at) * 1000.0
        try:
            self.act(action)
        except Exception as exc:
            return self._make(pending, trigger_at, n_events, seen_at, observe_ms, decide_ms,
                              react_ms, None, None, target, "error", by=by, calls=calls,
                              reason=f"act: {exc!r}"), []
        act_ms = (self.clock.now() - act_started) * 1000.0

        t3 = self.clock.now()
        try:
            after = list(self.observe() or [])
            after = settle_tree(self.observe, elements, after, clock=self.clock,
                                poll_s=self.settle_poll_s, quiet_s=self.settle_quiet_s,
                                cap_s=self.settle_cap_s)
        except Exception as exc:
            return self._make(pending, trigger_at, n_events, seen_at, observe_ms, decide_ms,
                              react_ms, act_ms, None, target, "error", by=by, calls=calls,
                              reason=f"verify observe: {exc!r}"), []
        verify_ms = (self.clock.now() - t3) * 1000.0
        try:
            verdict = self.verify(elements, after, choice)
        except Exception as exc:
            return self._make(pending, trigger_at, n_events, seen_at, observe_ms, decide_ms,
                              react_ms, act_ms, verify_ms, target, "error", by=by, calls=calls,
                              reason=f"verify: {exc!r}"), []
        outcome = "verified" if verdict.changed else "unverified"
        verified = bool(verdict.changed)
        reason = f"{verdict.reason} (confidence {verdict.confidence:.2f})"
        if (not verdict.changed and action.kind == "click" and element is not None
                and "AXPress" in ((element.meta or {}).get("actions") or [])):
            # The pointer click landed somewhere else (a clipped row, an
            # overlay) and nothing changed: the same element exposes AXPress,
            # so press it through accessibility instead of blaming the query.
            press_started = self.clock.now()
            try:
                self.act(Action("press", element, query))
            except Exception:  # noqa: BLE001 - a refused press leaves the click verdict
                pass
            else:
                act_ms += (self.clock.now() - press_started) * 1000.0
                try:
                    after_press = list(self.observe() or [])
                    pressed = self.verify(elements, after_press, choice)
                except Exception:  # noqa: BLE001
                    pressed = None
                if pressed is not None and pressed.changed:
                    outcome = "verified"
                    verified = True
                    reason = (f"pointer click unchanged; AXPress verified: "
                              f"{pressed.reason} (confidence {pressed.confidence:.2f})")
        if not verified and self.settle_retry_s > 0 and element is not None:
            # The click was delivered while the panel was still settling and
            # the tree stayed unchanged for the whole settle window: act once
            # more while the target is still on screen before failing.
            if any(_key(e) == _key(element) for e in after):
                retry_started = self.clock.now()
                try:
                    self.act(Action("click", element, query))
                except Exception:  # noqa: BLE001 - a refused retry leaves the first verdict
                    pass
                else:
                    act_ms += (self.clock.now() - retry_started) * 1000.0
                    try:
                        after_retry = list(self.observe() or [])
                        after_retry = settle_tree(self.observe, elements, after_retry,
                                                  clock=self.clock,
                                                  poll_s=self.settle_poll_s,
                                                  quiet_s=self.settle_quiet_s,
                                                  cap_s=self.settle_cap_s)
                        retried = self.verify(elements, after_retry, choice)
                    except Exception:  # noqa: BLE001
                        retried = None
                    if retried is not None and retried.changed:
                        outcome = "verified"
                        verified = True
                        reason = (f"{retried.reason} (confidence {retried.confidence:.2f}); "
                                  f"click retried once the settled tree stayed unchanged")
        return self._make(pending, trigger_at, n_events, seen_at, observe_ms, decide_ms,
                          react_ms, act_ms, verify_ms, target, outcome, by=by, calls=calls,
                          verified=verified, reason=reason), []

    def _make(self, pending, trigger_at, n_events, seen_at, observe_ms, decide_ms,
              react_ms, act_ms, verify_ms, target, outcome, *, by="none", calls=0,
              verified=None, reason="", barge_in=False) -> Record:
        return Record(outcome=outcome, event_at=trigger_at, seen_at=seen_at,
                      observe_ms=None if observe_ms is None else round(observe_ms, 3),
                      decide_ms=None if decide_ms is None else round(decide_ms, 3),
                      react_ms=None if react_ms is None else round(react_ms, 3),
                      act_ms=None if act_ms is None else round(act_ms, 3),
                      verify_ms=None if verify_ms is None else round(verify_ms, 3),
                      by=by, calls=calls, target=target, verified=verified,
                      reason=reason, events=n_events, barge_in=barge_in)

    # ------------------------------------------------------------------ stats

    def stats(self) -> dict:
        recs = self.records
        acted = [r for r in recs if r.outcome in ("verified", "unverified")]
        react = [r.react_ms for r in acted if r.react_ms is not None]
        decide = [r.decide_ms for r in recs if r.decide_ms is not None]
        observe = [r.observe_ms for r in recs if r.observe_ms is not None]
        return {
            "attempts": len(recs),
            "acted": len(acted),
            "verified": sum(1 for r in acted if r.verified),
            "unverified": sum(1 for r in acted if r.verified is False),
            "idle": sum(1 for r in recs if r.outcome == "idle"),
            "cancelled": sum(1 for r in recs if r.outcome == "cancelled"),
            "errors": sum(1 for r in recs if r.outcome == "error"),
            "by_pruner": sum(1 for r in acted if r.by == "pruner"),
            "by_model": sum(1 for r in acted if r.by == "model"),
            "model_calls": sum(r.calls for r in recs),
            "stale_clicks": self.stale_clicks,
            "react_p50_ms": _pct(react, 0.5),
            "react_p95_ms": _pct(react, 0.95),
            "decide_p50_ms": _pct(decide, 0.5),
            "observe_p50_ms": _pct(observe, 0.5),
        }
