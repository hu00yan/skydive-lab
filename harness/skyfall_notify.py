"""The app's accessibility notification stream, as an event source.

`AXObserverAddNotification` makes the platform call back when an app's UI
changes. This module wraps that as an object a loop can await:

    stream = NotificationStream(pid, ax=driver.ax).start()
    press(element)
    change = stream.wait_change(timeout=0.5)   # first coalesced burst, or None

What the benchmark measured on this Mac (2026-12-25, Finder, 24 trials,
`results/notify-bench.md`): the first callback lands 0.07-1.1 ms after
`AXUIElementPerformAction` returns (p50 0.14 ms, p95 0.85 ms), and a view
flip delivers 5-15 raw callbacks (median 9) inside 0.2 ms; the AXPress call
itself takes ~104 ms, so most of the wait is the synchronous action. A Quiet
window of 6 ms sometimes splits off one trailing `AXValueChanged` a few ms
later (reported as a second burst). The unit an agent loop consumes is the
*burst*, not the callback: `wait_change` holds the run loop until the
callbacks have been quiet for `quiet_ms`, then returns one `Change` with
first/last timestamps, raw event count and name counts. The retained raw
events are bounded by `cap`; callbacks beyond the cap still advance the burst
counters and are counted in `dropped`.

Read-only: it adds a run-loop source and observes. Nothing is raised, clicked
or written.
"""

from __future__ import annotations

import time
from collections import Counter, deque
from ctypes import CFUNCTYPE, POINTER, byref, c_bool, c_double, c_int32, c_void_p
from dataclasses import dataclass, field

from .driver_macos import _cfstr, _libs, _to_str

DEFAULT_NOTIFICATIONS = (
    "AXValueChanged",
    "AXTitleChanged",
    "AXLayoutChanged",
    "AXFocusedUIElementChanged",
    "AXFocusedWindowChanged",
    "AXWindowCreated",
    "AXWindowMoved",
    "AXWindowResized",
    "AXWindowMiniaturized",
    "AXWindowDeminiaturized",
    "AXUIElementDestroyed",
    "AXSelectedChildrenChanged",
    "AXSelectedTextChanged",
    "AXSelectedRowsChanged",
    "AXSelectedColumnsChanged",
    "AXRowCountChanged",
    "AXRowExpanded",
    "AXRowCollapsed",
    "AXMenuOpened",
    "AXMenuClosed",
    "AXApplicationActivated",
    "AXApplicationDeactivated",
    "AXApplicationHidden",
    "AXApplicationShown",
    "AXMoved",
    "AXResized",
)

CALLBACK = CFUNCTYPE(None, c_void_p, c_void_p, c_void_p, c_void_p)
_MODE = "kCFRunLoopDefaultMode"


@dataclass(frozen=True)
class NotifyEvent:
    seq: int
    at: float          # perf_counter when the callback ran
    wall: float        # epoch seconds when the callback ran
    since: float       # seconds since the observer started
    name: str
    target: str        # "app", "window0", ... or "?"
    element: int = 0   # raw AXUIElement pointer, for late inspection


@dataclass
class Change:
    """One coalesced UI change: all callbacks inside a quiet window."""

    seq: int
    first: float       # perf_counter of the first callback in the burst
    last: float        # perf_counter of the last callback in the burst
    wall: float
    events: int        # raw callbacks in the burst (not capped)
    stored: int        # how many of them the bounded buffer kept
    names: dict[str, int] = field(default_factory=dict)
    targets: dict[str, int] = field(default_factory=dict)

    @property
    def span_ms(self) -> float:
        return (self.last - self.first) * 1000.0

    def as_dict(self) -> dict:
        return {"seq": self.seq, "first": round(self.first, 6), "last": round(self.last, 6),
                "events": self.events, "stored": self.stored,
                "span_ms": round(self.span_ms, 3), "names": dict(self.names),
                "targets": dict(self.targets)}


@dataclass
class _Burst:
    seq: int
    first: NotifyEvent
    last: NotifyEvent
    events: int = 1
    names: Counter = field(default_factory=Counter)
    targets: Counter = field(default_factory=Counter)


class NotificationStream:
    """An AXObserver for one process, coalescing callbacks into changes.

    `targets` picks where notifications are registered: "app" (the application
    element), "windows" (each window element at start). Registration results
    are kept in `added` and `refused` as "<target>:<name>".
    """

    def __init__(self, pid: int, *, ax=None, notifications=DEFAULT_NOTIFICATIONS,
                 targets=("app", "windows"), cap: int = 256, quiet_ms: float = 6.0,
                 on_change=None, retain: bool = False):
        self.pid = int(pid)
        self.ax = ax
        self.notifications = tuple(notifications)
        self.targets = tuple(targets)
        self.cap = max(int(cap), 0)
        self.quiet_ms = float(quiet_ms)
        self.on_change = on_change
        self.retain = bool(retain)
        self._retained: list[int] = []
        self.events: deque[NotifyEvent] = deque()
        self.changes: list[Change] = []
        self.added: list[str] = []
        self.refused: list[str] = []
        self.dropped = 0
        self.raw = 0
        self.callback_us_max = 0.0
        self._seq = 0
        self._next_seq = 0
        self._open: _Burst | None = None
        self._t0 = 0.0
        self._observer = None
        self._source = None
        self._loop = None
        self._callback = None
        self._app_element = None
        self._windows: list = []
        self._labels: dict[int, str] = {}
        self._clock = time.perf_counter

    # ------------------------------------------------------------ lifecycle

    def start(self) -> "NotificationStream":
        asx = _libs()["asx"]
        cf = _libs()["cf"]
        asx.AXObserverCreate.restype = c_int32
        asx.AXObserverCreate.argtypes = [c_int32, CALLBACK, POINTER(c_void_p)]
        asx.AXObserverAddNotification.restype = c_int32
        asx.AXObserverAddNotification.argtypes = [c_void_p, c_void_p, c_void_p, c_void_p]
        cf.CFRelease.argtypes = [c_void_p]
        cf.CFRelease.restype = None
        asx.AXObserverGetRunLoopSource.restype = c_void_p
        asx.AXObserverGetRunLoopSource.argtypes = [c_void_p]
        asx.AXUIElementCreateApplication.restype = c_void_p
        asx.AXUIElementCreateApplication.argtypes = [c_int32]
        cf.CFRunLoopGetCurrent.restype = c_void_p
        cf.CFRunLoopAddSource.argtypes = [c_void_p, c_void_p, c_void_p]
        cf.CFRunLoopRemoveSource.argtypes = [c_void_p, c_void_p, c_void_p]
        cf.CFRunLoopRunInMode.restype = c_int32
        # macOS declares CFRunLoopRunInMode(mode, seconds, returnAfterSourceHandled):
        # three arguments; the mode is the run-loop mode string, not a loop ref.
        cf.CFRunLoopRunInMode.argtypes = [c_void_p, c_double, c_bool]

        self._callback = CALLBACK(self._on_event)
        observer = c_void_p()
        status = asx.AXObserverCreate(self.pid, self._callback, byref(observer))
        if status != 0 or not observer:
            raise RuntimeError(f"AXObserverCreate failed (AXError {status}) for pid {self.pid}")
        self._observer = observer
        self._t0 = self._clock()

        targets: list[tuple[str, object]] = []
        app_element = asx.AXUIElementCreateApplication(self.pid)
        self._app_element = app_element
        if "app" in self.targets:
            targets.append(("app", app_element))
        if "windows" in self.targets:
            windows = []
            if self.ax is not None:
                try:
                    windows = self.ax.attr(app_element, "AXWindows") or []
                except Exception:
                    windows = []
            if isinstance(windows, list):
                self._windows = windows
            for index, window in enumerate(self._windows):
                targets.append((f"window{index}", window))
        self._labels = {int(element or 0): label for label, element in targets}

        for label, element in targets:
            for name in self.notifications:
                status = asx.AXObserverAddNotification(
                    observer, element, _cfstr(name), c_void_p())
                (self.added if status == 0 else self.refused).append(f"{label}:{name}")

        self._source = asx.AXObserverGetRunLoopSource(observer)
        self._loop = cf.CFRunLoopGetCurrent()
        cf.CFRunLoopAddSource(self._loop, self._source, _cfstr(_MODE))
        return self

    def stop(self) -> None:
        if self._observer is None:
            return
        try:
            cf = _libs()["cf"]
            if self._source and self._loop:
                cf.CFRunLoopRemoveSource(self._loop, self._source, _cfstr(_MODE))
            if self._loop is not None and self._open is not None:
                self._close_if_quiet(self._clock(), force=True)
            _libs()["cf"].CFRelease(self._observer)
        finally:
            self._observer = None
            self._source = None
            self._loop = None
            self.release_retained()

    def release_retained(self) -> None:
        """Release the callback elements kept alive for post-callback matching."""
        if not self._retained:
            return
        cf = _libs()["cf"]
        cf.CFRelease.argtypes = [c_void_p]
        cf.CFRelease.restype = None
        ptrs, self._retained = self._retained, []
        for ptr in ptrs:
            try:
                cf.CFRelease(c_void_p(ptr))
            except Exception:
                pass

    # -------------------------------------------------------------- ingest

    def _label_of(self, element) -> str:
        try:
            return self._labels.get(int(element or 0), "element")
        except Exception:
            return "element"

    def _on_event(self, _observer, element, note, _refcon):
        # The callback must never raise: a dead callback and a quiet app look
        # identical from the caller's side.
        started = self._clock()
        try:
            name = _to_str(note) or "?"
        except Exception:
            name = "?"
        try:
            self._ingest(name, element)
            spent = (self._clock() - started) * 1e6
            if spent > self.callback_us_max:
                self.callback_us_max = spent
        except Exception:
            pass

    def _ingest(self, name: str, element=None, now: float | None = None) -> NotifyEvent:
        """Record one callback; public only for tests without an observer."""
        at = self._clock() if now is None else now
        self.raw += 1
        self._seq += 1
        event = NotifyEvent(seq=self._seq, at=at, wall=time.time(),
                            since=at - self._t0, name=name,
                            target=self._label_of(element), element=int(element or 0))
        if self.retain and event.element:
            try:
                cf = _libs()["cf"]
                cf.CFRetain.restype = c_void_p
                cf.CFRetain.argtypes = [c_void_p]
                cf.CFRetain(c_void_p(event.element))
                self._retained.append(event.element)
            except Exception:
                pass
        if self.cap <= 0:
            self.dropped += 1
        else:
            if len(self.events) >= self.cap:
                self.events.popleft()
                self.dropped += 1
            self.events.append(event)

        quiet = self.quiet_ms / 1000.0
        if self._open is not None and at - self._open.last.at > quiet:
            self._close_burst()
        if self._open is None:
            self._open = _Burst(seq=self._next_seq, first=event, last=event,
                                names=Counter({name: 1}),
                                targets=Counter({event.target: 1}))
            self._next_seq += 1
        else:
            self._open.last = event
            self._open.events += 1
            self._open.names[name] += 1
            self._open.targets[event.target] += 1
        return event

    def _close_burst(self) -> Change | None:
        burst = self._open
        if burst is None:
            return None
        self._open = None
        change = Change(seq=burst.seq, first=burst.first.at, last=burst.last.at,
                        wall=burst.first.wall, events=burst.events,
                        stored=min(burst.events, self.cap),
                        names=dict(burst.names), targets=dict(burst.targets))
        self.changes.append(change)
        if self.on_change is not None:
            try:
                self.on_change(change)
            except Exception:
                pass
        return change

    def _close_if_quiet(self, now: float | None = None, *, force: bool = False) -> Change | None:
        at = self._clock() if now is None else now
        if self._open is None:
            return None
        if force or at - self._open.last.at > self.quiet_ms / 1000.0:
            return self._close_burst()
        return None

    # ---------------------------------------------------------------- loop

    def _run(self, seconds: float) -> None:
        if self._loop is None:
            raise RuntimeError("start() first")
        cf = _libs()["cf"]
        cf.CFRunLoopRunInMode(_cfstr(_MODE), max(seconds, 0.0), False)

    def pump(self, seconds: float) -> list[Change]:
        """Run the loop for `seconds`, closing bursts as they go quiet."""
        deadline = self._clock() + seconds
        quiet = self.quiet_ms / 1000.0
        while True:
            now = self._clock()
            self._close_if_quiet(now)
            left = deadline - now
            if left <= 0:
                break
            self._run(min(left, max(quiet, 0.001)))
        return self.changes

    def wait_change(self, timeout: float = 1.0) -> Change | None:
        """Block until the next coalesced burst, or None after `timeout`."""
        if self._open is not None and self._open.first.at < self._clock():
            self._close_burst()
        floor = self._next_seq
        deadline = self._clock() + timeout
        quiet = self.quiet_ms / 1000.0
        while True:
            now = self._clock()
            self._close_if_quiet(now)
            for change in self.changes:
                if change.seq >= floor:
                    return change
            left = deadline - now
            if left <= 0:
                return None
            self._run(min(left, max(quiet, 0.0005)))

    def settle(self, timeout: float = 0.5, idle_ms: float = 80.0) -> list[Change]:
        """Drain until callbacks have been quiet for `idle_ms`; returns what closed."""
        before = len(self.changes)
        deadline = self._clock() + timeout
        idle = idle_ms / 1000.0
        quiet = self.quiet_ms / 1000.0
        mark = self._clock()
        last_raw = self.raw
        while True:
            now = self._clock()
            self._close_if_quiet(now)
            if self.raw != last_raw:
                last_raw = self.raw
                mark = now
            if self._open is None and now - mark >= idle:
                break
            left = deadline - now
            if left <= 0:
                self._close_if_quiet(now, force=True)
                break
            self._run(min(left, idle, max(quiet, 0.001)))
        return self.changes[before:]

    def stats(self) -> dict:
        bursts = [c.events for c in self.changes]
        spans = [c.span_ms for c in self.changes]
        return {
            "pid": self.pid,
            "targets": list(self.targets),
            "notifications": len(self.notifications),
            "added": len(self.added),
            "refused": len(self.refused),
            "refused_list": list(self.refused),
            "raw": self.raw,
            "stored": len(self.events),
            "cap": self.cap,
            "dropped": self.dropped,
            "bursts": len(self.changes),
            "open_events": self._open.events if self._open is not None else 0,
            "max_burst": max(bursts) if bursts else 0,
            "median_burst": sorted(bursts)[len(bursts) // 2] if bursts else 0,
            "max_span_ms": round(max(spans), 3) if spans else None,
            "callback_us_max": round(self.callback_us_max, 1),
        }


def open_stream(pid) -> NotificationStream:
    return NotificationStream(int(pid)).start()
