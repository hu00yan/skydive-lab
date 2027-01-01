"""One shape for every platform's eyes and hands.

The loop, the resolver and the verifier all speak `Element`. A driver is the
only thing that knows how a platform turns that into a pixel, an accessibility
node or a key event. Every platform answers the same four questions:

    capabilities()  what can this host actually do right now, and why not
    capture()       a fresh screenshot
    elements()      the accessibility tree, flattened to Elements
    act(...)        click / press / type / key / scroll / open

A driver reports what it cannot do instead of faking it: an empty element list
from a denied permission looks exactly like a screen with nothing on it, and
telling those two apart is the whole reason this shell exists.

Coordinates in `Element` are screen points (what Accessibility reports), while
screenshots are pixels. `Capabilities.scale` is the ratio between them.
"""

from __future__ import annotations

import contextlib
import sys
import tempfile
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from .elements import Element

ACTIONS = ("click", "press", "focus", "type", "key", "scroll", "open")


def _text_landed(expected: str, seen: str) -> bool:
    """Did `expected` land in `seen`? Exact first, then ignoring whitespace and case.

    An IME or input-source change can space the characters out ("s k y fa l l"
    for "skyfall"): the same characters in order still prove the text arrived.
    """
    if not expected:
        return False
    if expected in seen:
        return True
    compact_expected = "".join(expected.split()).casefold()
    compact_seen = "".join(seen.split()).casefold()
    return bool(compact_expected) and compact_expected in compact_seen


class Unsupported(RuntimeError):
    """This host cannot do that, or cannot prove it can. Never silently faked."""


class ForegroundBusy(Unsupported):
    """The machine is being used; taking the foreground now would interrupt someone."""


@dataclass(frozen=True)
class Capabilities:
    name: str
    capture: bool
    tree: bool
    input: bool
    scale: float = 1.0
    reason: str = ""

    @property
    def ready(self) -> bool:
        return self.capture and self.tree and self.input

    def missing(self) -> list[str]:
        keys = [(self.capture, "capture"), (self.tree, "tree"), (self.input, "input")]
        return [name for ok, name in keys if not ok]

    def as_dict(self) -> dict:
        return {"driver": self.name, "capture": self.capture, "tree": self.tree,
                "input": self.input, "scale": self.scale, "ready": self.ready,
                "missing": self.missing(), "reason": self.reason}

    def __str__(self) -> str:
        mark = lambda ok: "yes" if ok else "no"  # noqa: E731
        tail = f" ({self.reason})" if self.reason else ""
        return (f"{self.name}: capture={mark(self.capture)} tree={mark(self.tree)} "
                f"input={mark(self.input)} scale={self.scale:g}{tail}")


class Driver(ABC):
    """The interface the harness holds. Subclasses implement what their OS has."""

    name = "base"

    @abstractmethod
    def capabilities(self) -> Capabilities:
        """Ask the host, right now, not what the docs promise."""

    @abstractmethod
    def capture(self, path: Path | None = None) -> Path:
        """Write a screenshot and return where it landed."""

    @abstractmethod
    def elements(self, *, depth: int = 6, limit: int = 400) -> list[Element]:
        """Flatten the frontmost application's accessibility tree."""

    def frontmost(self) -> str:
        raise Unsupported(f"{self.name}: cannot name the frontmost application")

    def activate(self, app: str) -> dict:
        raise Unsupported(f"{self.name}: cannot activate {app!r}")

    def click(self, x: int, y: int, *, button: str = "left", double: bool = False) -> dict:
        raise Unsupported(f"{self.name}: no pointer input")

    def press(self, element: Element) -> dict:
        """Invoke the element through its accessibility action, without a pointer."""
        raise Unsupported(f"{self.name}: no accessibility actions")

    def focus(self, element: Element) -> dict:
        """Put keyboard focus on the element without a pointer."""
        raise Unsupported(f"{self.name}: no focus control")

    def set_value(self, element: Element, text: str) -> dict:
        """Write text into a control through its accessibility value, no keys."""
        raise Unsupported(f"{self.name}: cannot set an element's value")

    def type_text(self, text: str) -> dict:
        raise Unsupported(f"{self.name}: no keyboard input")

    def key(self, combo: str) -> dict:
        raise Unsupported(f"{self.name}: no keyboard input")

    def scroll(self, dy: int, dx: int = 0) -> dict:
        raise Unsupported(f"{self.name}: no scroll input")

    def open_app(self, name: str) -> dict:
        raise Unsupported(f"{self.name}: cannot launch applications")

    def focused(self, element: Element) -> bool:
        """Is keyboard focus on this element right now? A read, never a guess."""
        raise Unsupported(f"{self.name}: cannot read keyboard focus")

    def verify_focus(self, element: Element) -> dict:
        ok = bool(self.focused(element))
        return {"ok": ok,
                "why": f"{element.label!r} {'has' if ok else 'does not have'} keyboard focus"}

    def read_text(self, element: Element) -> str:
        """What the control holds right now, when the platform will say.

        Read-back is the only proof a keystroke landed: the receipt from the
        event backend says what we posted, never what was received.
        """
        raise Unsupported(f"{self.name}: cannot read a control's text back")

    def verify_typed(self, element: Element, expected: str) -> dict:
        seen = self.read_text(element)
        return {"expected": expected, "seen": seen,
                "ok": bool(expected) and _text_landed(expected, seen)}

    def act(self, action: str, element: Element | None = None, text: str = "",
            **kw) -> dict:
        """The single entry point the loop calls. One action, one receipt."""
        caps = self.capabilities()
        if action == "click":
            if element is None:
                raise ValueError("click needs an element to click")
            receipt = self.click(element.cx, element.cy, **kw)
        elif action == "press":
            if element is None:
                raise ValueError("press needs an element to press")
            receipt = self.press(element)
        elif action == "focus":
            if element is None:
                raise ValueError("focus needs an element")
            receipt = self.focus(element)
        elif action == "type":
            receipt = self.type_text(text)
        elif action == "key":
            receipt = self.key(text)
        elif action == "scroll":
            receipt = self.scroll(int(text or 0))
        elif action == "open":
            receipt = self.open_app(text or (element.label if element else ""))
        else:
            raise ValueError(f"unsupported action {action!r}; known: {', '.join(ACTIONS)}")
        return {"did": "executed", "action": action, "driver": self.name,
                "target": str(element) if element is not None else None,
                "text": text, **receipt}


class ForegroundGate:
    """The one place either platform decides whether it may take the pointer.

    A mixin, not a wrapper, so a driver's click path is visibly gated rather
    than gated by convention. The subclass supplies `name`, `idle` (something
    with `idle_seconds()`), `allow_foreground`, `min_idle`, `frontmost()` and
    `_restore(app)`.

    Two refusal paths, and they differ:

    * outside a session, the machine must be idle *now* -- our own posted
      events reset the idle clock, so this can only be a check on starting;
    * inside a session, only the time budget applies, because re-checking
      idle after the first keystroke would fail on the second.
    """

    name = "base"
    allow_foreground = False
    min_idle = 120
    idle = None
    _session: float | None = None

    def idle_seconds(self) -> int | None:
        return self.idle.idle_seconds() if self.idle is not None else None

    def screen_locked(self) -> bool | None:
        """Is the console session locked? None when the host cannot tell."""
        return None

    def _guard_foreground(self, *, budget_check: bool = True) -> None:
        if not self.allow_foreground:
            raise Unsupported(
                f"foreground input gated off (allow_foreground=False): {self.name} "
                "input would take the foreground from whoever is using this machine")
        if self._session is not None:
            if budget_check and time.monotonic() > self._session:
                raise ForegroundBusy("foreground budget spent; restore the machine and stop")
            return
        if self.screen_locked():
            # A locked console has its own keyboard focus: posted events would
            # go to the login window, which is the one place they must never go.
            raise ForegroundBusy("the screen is locked: keystrokes would land in the login "
                                 "window; nothing was sent")
        idle = self.idle_seconds()
        if idle is None:
            raise Unsupported("could not read input idle time; refusing foreground input blind")
        if idle < self.min_idle:
            raise ForegroundBusy(
                f"machine is in use: {idle}s idle < {self.min_idle}s required before "
                "foreground input; nothing was sent")

    @contextlib.contextmanager
    def foreground(self, budget: float = 30.0):
        """A bounded stretch of foreground control that gives the screen back.

        Refuses to start unless the machine is idle, remembers who was in
        front, and re-activates that app on the way out -- including when the
        body raises.
        """
        self._guard_foreground()
        previous: str | None = None
        try:
            previous = self.frontmost()
        except Unsupported:
            previous = None
        started = time.monotonic()
        self._session = started + budget
        try:
            yield {"previous": previous, "budget": budget}
        finally:
            self._session = None
            self.park_pointer()
            if previous:
                with contextlib.suppress(Unsupported, OSError, RuntimeError):
                    self._restore(previous)
            self.last_foreground_seconds = time.monotonic() - started

    def park_pointer(self) -> None:
        """Move the synthetic pointer to the middle of the screen.

        This Mac has hot corners armed (bottom-right starts the screen saver
        and locks the session at once); a run that ends with the pointer in one
        locks the machine for everyone. Parking it mid-screen ends every
        session the same way.
        """
        events = getattr(self, "events", None)
        display = getattr(self, "display", None)
        if events is None or display is None:
            return
        try:
            width, height = display.size()
            events.move(int(width) // 2, int(height) // 2)
        except Exception:  # noqa: BLE001 - parking is courtesy, never a failure
            pass

    def _restore(self, app: str) -> dict:
        raise Unsupported(f"{self.name}: cannot give the front back to {app!r}")


class NullDriver(Driver):
    """A platform with no implementation yet. It refuses, and says why."""

    name = "null"

    def __init__(self, reason: str | None = None):
        self._reason = reason or f"no driver for {sys.platform}"

    def capabilities(self) -> Capabilities:
        return Capabilities(self.name, False, False, False, reason=self._reason)

    def capture(self, path: Path | None = None) -> Path:
        raise Unsupported(self._reason)

    def elements(self, *, depth: int = 6, limit: int = 400) -> list[Element]:
        raise Unsupported(self._reason)


class FakeDriver(Driver):
    """A headless app for tests and CI: elements in, action receipts out.

    `on_act` may return a new element list, so a test can express "clicking
    Save closes the panel and a dialog appears". The frame digest moves on
    every action, which is what `verify` checks.
    """

    name = "fake"

    def __init__(self, elements: list[Element] | None = None, *, front: str = "Fake",
                 on_act=None, scale: float = 1.0):
        self._elements = list(elements or [])
        self.front = front
        self.on_act = on_act
        self.scale = scale
        self.frames = 0
        self.acts: list[dict] = []
        self.shots: list[Path] = []

    def capabilities(self) -> Capabilities:
        return Capabilities(self.name, True, True, True, scale=self.scale)

    def capture(self, path: Path | None = None) -> Path:
        target = path or Path(tempfile.mkstemp(suffix=".png")[1])
        target.write_text(f"frame {self.frames}\n")
        self.shots.append(target)
        return target

    def elements(self, *, depth: int = 6, limit: int = 400) -> list[Element]:
        return list(self._elements[:limit])

    def frontmost(self) -> str:
        return self.front

    def activate(self, app: str) -> dict:
        self.front = app
        return {"did": "executed", "app": app}

    def click(self, x: int, y: int, *, button: str = "left", double: bool = False) -> dict:
        self.frames += 1
        self.acts.append({"kind": "click", "x": x, "y": y, "button": button, "double": double})
        return {"x": x, "y": y, "button": button}

    def press(self, element: Element) -> dict:
        self.frames += 1
        self.acts.append({"kind": "press", "label": element.label})
        return {"pressed": element.label}

    def focus(self, element: Element) -> dict:
        self.frames += 1
        self.acts.append({"kind": "focus", "label": element.label})
        return {"focused": element.label}

    def type_text(self, text: str) -> dict:
        self.frames += 1
        self.acts.append({"kind": "type", "text": text})
        return {"typed": text}

    def key(self, combo: str) -> dict:
        self.frames += 1
        self.acts.append({"kind": "key", "combo": combo})
        return {"key": combo}

    def scroll(self, dy: int, dx: int = 0) -> dict:
        self.frames += 1
        self.acts.append({"kind": "scroll", "dy": dy, "dx": dx})
        return {"scrolled": dy}

    def open_app(self, name: str) -> dict:
        self.frames += 1
        self.front = name
        self.acts.append({"kind": "open", "app": name})
        return {"opened": name}

    def act(self, action: str, element: Element | None = None, text: str = "",
            **kw) -> dict:
        receipt = super().act(action, element, text, **kw)
        if self.on_act is not None:
            nxt = self.on_act(action, element, text)
            if nxt is not None:
                self._elements = list(nxt)
        return receipt


def driver_by_name(name: str, *, allow_foreground: bool = False) -> Driver:
    if name == "fake":
        return FakeDriver()
    if name == "macos":
        from .driver_macos import MacDriver
        return MacDriver(allow_foreground=allow_foreground)
    if name == "windows":
        from .driver_windows import WindowsDriver
        return WindowsDriver()
    if name == "auto":
        return platform_driver(allow_foreground=allow_foreground)
    raise ValueError(f"unknown driver {name!r}; try auto, macos, windows or fake")


def platform_driver(*, allow_foreground: bool = False) -> Driver:
    """The driver this host would use, without touching the screen yet."""
    if sys.platform == "darwin":
        from .driver_macos import MacDriver
        return MacDriver(allow_foreground=allow_foreground)
    if sys.platform == "win32":
        from .driver_windows import WindowsDriver
        return WindowsDriver()
    return NullDriver()


def doctor(driver: Driver | None = None) -> dict:
    """Capabilities plus one live probe, so a denial is visible, not inferred."""
    d = driver or platform_driver()
    caps = d.capabilities()
    report: dict = {"capabilities": caps.as_dict(), "probes": {}}
    try:
        shot = d.capture()
        report["probes"]["capture"] = {"ok": True, "path": str(shot),
                                       "bytes": shot.stat().st_size}
    except Exception as exc:  # noqa: BLE001 - the report is the point
        report["probes"]["capture"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    try:
        els = d.elements()
        labels = [e.label for e in els if e.label]
        report["probes"]["tree"] = {"ok": bool(els), "count": len(els),
                                    "first": labels[:8]}
    except Exception as exc:  # noqa: BLE001
        report["probes"]["tree"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    try:
        report["probes"]["frontmost"] = {"ok": True, "app": d.frontmost()}
    except Exception as exc:  # noqa: BLE001
        report["probes"]["frontmost"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if hasattr(d, "idle_seconds"):
        idle = d.idle_seconds()
        report["probes"]["idle"] = {"ok": idle is not None, "seconds": idle,
                                    "needed_for_foreground": getattr(d, "min_idle", None)}
    return report
