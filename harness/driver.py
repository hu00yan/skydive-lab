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

import sys
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from .elements import Element

ACTIONS = ("click", "press", "focus", "type", "key", "scroll", "open")


class Unsupported(RuntimeError):
    """This host cannot do that, or cannot prove it can. Never silently faked."""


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

    def type_text(self, text: str) -> dict:
        raise Unsupported(f"{self.name}: no keyboard input")

    def key(self, combo: str) -> dict:
        raise Unsupported(f"{self.name}: no keyboard input")

    def scroll(self, dy: int, dx: int = 0) -> dict:
        raise Unsupported(f"{self.name}: no scroll input")

    def open_app(self, name: str) -> dict:
        raise Unsupported(f"{self.name}: cannot launch applications")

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
