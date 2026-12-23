"""Wait for the screen to change instead of asking it every 400 ms.

A vision-first agent polls: grab a frame, look, grab another. On this machine a
Finder window's accessibility tree costs ~1.4 s to read, so a "400 ms poll" is
not a 400 ms poll -- each tick overruns its own period, and every tick is spent
whether anything happened or not.

macOS gives the alternative away for free: `AXObserverAddNotification` calls
back when a window is created, focused, moved, updated or destroyed. The
observer is a run-loop source, so a loop can sleep until the platform says the
state it planned against has changed, then read once.

Read-only: adding an observer changes nothing on screen and needs the same
Accessibility grant the tree read already needs.
"""

from __future__ import annotations

import ctypes
import time
from ctypes import (CFUNCTYPE, POINTER, byref, c_int32, c_uint32, c_void_p)
from dataclasses import dataclass, field

from .driver_macos import _cfstr, _libs

NOTIFICATIONS = (
    "AXWindowCreated",
    "AXUIElementDestroyed",
    "AXFocusedWindowChanged",
    "AXFocusedUIElementChanged",
    "AXWindowMoved",
    "AXWindowResized",
    "AXTitleChanged",
    "AXValueChanged",
    "AXSelectedChildrenChanged",
    "AXLayoutChanged",
    "AXMenuOpened",
    "AXMenuClosed",
)

CALLBACK = CFUNCTYPE(None, c_void_p, c_void_p, c_void_p, c_void_p)


@dataclass
class Event:
    at: float             # perf_counter when the callback ran
    name: str
    since: float          # seconds since the observer started


@dataclass
class Watcher:
    pid: int
    notes: list[str] = field(default_factory=lambda: list(NOTIFICATIONS))
    events: list[Event] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    ax: object | None = None          # the driver's AX adapter, for the tree read
    _observer: c_void_p | None = None
    _source: c_void_p | None = None
    _started: float = 0.0
    _keep: list = field(default_factory=list)

    def start(self) -> "Watcher":
        asx = _libs()["asx"]
        cf = _libs()["cf"]
        asx.AXObserverCreate.restype = c_int32
        asx.AXObserverCreate.argtypes = [c_int32, CALLBACK, POINTER(c_void_p)]
        asx.AXObserverAddNotification.restype = c_int32
        asx.AXObserverAddNotification.argtypes = [c_void_p, c_void_p, c_void_p, c_void_p]
        asx.AXObserverGetRunLoopSource.restype = c_void_p
        asx.AXObserverGetRunLoopSource.argtypes = [c_void_p]
        asx.AXUIElementCreateApplication.restype = c_void_p
        asx.AXUIElementCreateApplication.argtypes = [c_int32]
        cf.CFRunLoopGetCurrent.restype = c_void_p
        cf.CFRunLoopAddSource.argtypes = [c_void_p, c_void_p, c_void_p]
        cf.CFRunLoopRunInMode.restype = c_int32
        cf.CFRunLoopRunInMode.argtypes = [c_void_p, ctypes.c_double, ctypes.c_bool]

        def on_event(_observer, element, note, _refcon):
            # Never let a decode failure kill the callback: ctypes prints and
            # swallows it, and a silent observer looks exactly like "nothing
            # changed", which is the one wrong answer this module exists to
            # distinguish.
            now = time.perf_counter()
            try:
                name = _to_str(note)
            except Exception:
                name = "?"
            self.events.append(Event(now, name, now - self._started))

        self._callback = CALLBACK(on_event)
        self._keep.append(self._callback)
        observer = c_void_p()
        status = asx.AXObserverCreate(self.pid, self._callback, byref(observer))
        if status != 0 or not observer:
            raise RuntimeError(f"AXObserverCreate failed (AXError {status})")
        self._observer = observer
        self._started = time.perf_counter()

        targets = [("app", asx.AXUIElementCreateApplication(self.pid))]
        self._app_element = targets[0][1]
        windows = []
        if self.ax is not None:
            try:
                windows = self.ax.attr(targets[0][1], "AXWindows") or []
            except Exception:
                windows = []
        for index, window in enumerate(windows if isinstance(windows, list) else []):
            targets.append((f"window{index}", window))
        for label, element in targets:
            for name in self.notes:
                status = asx.AXObserverAddNotification(
                    observer, element, _cfstr(name), c_void_p())
                (self.added if status == 0 else self.refused).append(f"{label}:{name}")
        self._source = asx.AXObserverGetRunLoopSource(observer)
        cf.CFRunLoopAddSource(cf.CFRunLoopGetCurrent(), self._source,
                              _cfstr("kCFRunLoopDefaultMode"))
        self._cf = cf
        return self

    def pump(self, seconds: float) -> list[Event]:
        """Run the loop for `seconds`, delivering callbacks as they arrive."""
        if self._observer is None:
            raise RuntimeError("Watcher.start() first")
        deadline = time.perf_counter() + seconds
        while True:
            left = deadline - time.perf_counter()
            if left <= 0:
                break
            self._cf.CFRunLoopRunInMode(_cfstr("kCFRunLoopDefaultMode"),
                                        min(left, 0.5), False)
        return self.events

    def stop(self) -> None:
        self._observer = None
        self._source = None

    def summary(self) -> dict:
        gaps = [b.at - a.at for a, b in zip(self.events, self.events[1:])]
        return {"pid": self.pid, "added": len(self.added), "refused": len(self.refused),
                "events": len(self.events),
                "first_ms": round(self.events[0].since * 1000, 1) if self.events else None,
                "names": sorted({e.name for e in self.events}),
                "min_gap_ms": round(min(gaps) * 1000, 1) if gaps else None}


def _to_str(value) -> str:
    cf = _libs()["cf"]
    cf.CFStringGetCStringPtr.restype = ctypes.c_char_p
    cf.CFStringGetCStringPtr.argtypes = [c_void_p, c_uint32]
    cf.CFStringGetCString.restype = ctypes.c_bool
    cf.CFStringGetCString.argtypes = [c_void_p, ctypes.c_char_p, ctypes.c_long, c_uint32]
    if not value:
        return ""
    fast = cf.CFStringGetCStringPtr(value, 0x08000100)
    if fast:
        return fast.decode()
    buf = ctypes.create_string_buffer(256)
    if cf.CFStringGetCString(value, buf, 256, 0x08000100):
        return buf.value.decode()
    return ""


# ------------------------------------------------------------- poll vs notify


def tree_signature(driver, app: str) -> tuple[int, int]:
    """A cheap fingerprint of the app's tree, plus how long the read took."""
    started = time.perf_counter()
    elements = driver.elements(app=app, depth=6, limit=300)
    ms = (time.perf_counter() - started) * 1000
    signature = hash(tuple((e.role, e.label) for e in elements))
    return signature, ms


def poll_loop(driver, app: str, *, interval: float, seconds: float,
              on_tick=None) -> dict:
    """The naive loop: read every `interval` seconds, whether or not it changed."""
    started = time.perf_counter()
    ticks, changes, costs = 0, 0, []
    signatures = set()
    while time.perf_counter() - started < seconds:
        tick_at = time.perf_counter()
        signature, ms = tree_signature(driver, app)
        costs.append(ms)
        ticks += 1
        if signature not in signatures:
            signatures.add(signature)
            changes += 1
        if on_tick:
            on_tick(ticks, tick_at - started)
        spent = (time.perf_counter() - tick_at) * 1000
        sleep = interval * 1000 - spent
        if sleep > 0:
            time.sleep(sleep / 1000)
    elapsed = time.perf_counter() - started
    return {"ticks": ticks, "changes": changes, "seconds": round(elapsed, 2),
            "period_ms": round(elapsed / max(ticks, 1) * 1000, 1),
            "read_ms_p50": round(sorted(costs)[len(costs) // 2], 1) if costs else None,
            "duty": round(sum(costs) / 1000 / max(elapsed, 1e-9), 3),
            "signatures": len(signatures)}
