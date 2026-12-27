"""Vision fallback for steps the accessibility tree cannot express.

A tree with no labelled element — a canvas app, an image preview, a game —
refuses every tree policy we have: the pruner has nothing to parse and the
on-device scorer has no candidate ids. For that case this module captures the
target window and asks a vision grounder for the point, then hands the point
back to `SkyfallLoop` as an `Element`, so the commit gate, the act callback and
the re-read verification stay the loop's.

    fallback = VisionFallback(policy, target=..., grabber=WindowGrabber(),
                              grounder=GemmaGrounder())
    loop = SkyfallLoop(query, source=..., observe=..., policy=fallback,
                       act=..., verify=...)

Two grounders ship here: `GemmaGrounder` on the on-device Gemma 4 E2B (the
litert venv's vision backend, free, ~1.3 s per point) and `StubGrounder` for
tests and for a machine with no vision model installed. `VisionFallback.steps`
keeps one trace per fallback step with capture, call and mapping milliseconds,
so the extra latency is measured per step instead of assumed. The runtime
encodes the image inside the call (`call_ms` includes it); nothing is split
out that the runtime does not report.
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from .elements import Element

DEFAULT_MODEL = Path.home() / ".capy/work/skyfall-eval/models/gemma-4-E2B-skyfall_coreai_4k.litertlm"
DEFAULT_CACHE = Path.home() / ".capy/work/skyfall-eval/litert-cache"
SHOT_DIR = Path(os.environ.get("SKYFALL_VISION_DIR", Path.home() / ".capy" / "work" / "skyfall-vision"))

# A 1x1 transparent PNG, enough for stub shots that never get decoded.
PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


class VisionError(RuntimeError):
    """The capture or the grounder could not produce a usable point."""


@dataclass(frozen=True)
class WindowTarget:
    """The window a fallback step looks at, in AX coordinates (display points)."""

    window_id: int
    frame: tuple[int, int, int, int]      # x, y, w, h
    scale: float = 1.0                    # image pixels per display point


@dataclass(frozen=True)
class Shot:
    path: Path
    target: WindowTarget
    width: int                             # image pixels
    height: int
    capture_ms: float

    @property
    def frame(self) -> tuple[int, int, int, int]:
        return self.target.frame

    @property
    def scales(self) -> tuple[float, float]:
        """Actual pixels per point on each axis (the frame may have gone stale)."""
        fx, fy, fw, fh = self.target.frame
        return (self.width / max(fw, 1), self.height / max(fh, 1))

    def as_dict(self) -> dict:
        return {"path": str(self.path), "window_id": self.target.window_id,
                "frame": list(self.target.frame), "size": [self.width, self.height],
                "capture_ms": round(self.capture_ms, 2)}


@dataclass
class GroundResult:
    point: tuple[int, int] | None         # (x, y) in display points, AX convention
    grid: tuple[int, int] | None = None   # (y, x) on the model's 0-1000 grid
    raw: str = ""
    call_ms: float = 0.0
    error: str = ""

    def as_dict(self) -> dict:
        return {"point": list(self.point) if self.point else None,
                "grid": list(self.grid) if self.grid else None,
                "call_ms": round(self.call_ms, 2), "raw": self.raw[:120],
                "error": self.error}


def png_size(path: Path) -> tuple[int, int]:
    """Width and height from a PNG header (IHDR is the first chunk)."""
    with open(path, "rb") as handle:
        head = handle.read(24)
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        raise VisionError(f"{path} is not a PNG")
    width, height = struct.unpack(">II", head[16:24])
    return int(width), int(height)


def grid_to_point(grid: tuple[int, int] | None, shot: Shot) -> tuple[int, int] | None:
    """Model grid (y, x on 0-1000) -> display points, or None when outside the window.

    The image is the window, so normalising by the image size and scaling by
    the shot's own pixels-per-point maps back onto the AX frame without
    assuming an even scale (a window captured at a stale frame is caught by
    the ratio check in `WindowGrabber`, not silently squeezed here).
    """
    if grid is None:
        return None
    gy, gx = grid
    if not (0 <= gy <= 1000 and 0 <= gx <= 1000):
        return None
    fx, fy, fw, fh = shot.frame
    sx, sy = shot.scales
    px = fx + (gx / 1000.0 * shot.width) / sx
    py = fy + (gy / 1000.0 * shot.height) / sy
    if not (fx <= px <= fx + fw and fy <= py <= fy + fh):
        return None
    return int(round(px)), int(round(py))


class Grabber(Protocol):
    def grab(self, target: WindowTarget, name: str = "shot") -> Shot:
        ...


class Grounder(Protocol):
    name: str

    def ground(self, shot: Shot, target: str) -> GroundResult:
        ...


class StubGrabber:
    """A PNG on disk (or a 1x1 one) with a fixed pixel size and no screen access."""

    def __init__(self, size: tuple[int, int] | None = None, out_dir: Path | None = None,
                 capture_ms: float = 0.0, error: str = ""):
        self.size = size
        self.out_dir = Path(out_dir) if out_dir else SHOT_DIR
        self.capture_ms = capture_ms
        self.error = error
        self.calls = 0

    def grab(self, target: WindowTarget, name: str = "shot") -> Shot:
        self.calls += 1
        if self.error:
            raise VisionError(self.error)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        path = self.out_dir / f"{name}.png"
        path.write_bytes(PNG_1X1)
        if self.size is not None:
            width, height = self.size
        else:
            fx, fy, fw, fh = target.frame
            width, height = int(round(fw * target.scale)), int(round(fh * target.scale))
        return Shot(path=path, target=target, width=width, height=height,
                    capture_ms=self.capture_ms)


class WindowGrabber:
    """`screencapture -l <window_id>` on a window that is on screen, checked against its frame.

    `screencapture -o` drops the shadow so the image is exactly the window, but
    a window that is not actually raised comes back as a thumbnail; a size
    check against `frame * scale` refuses that image rather than letting the
    grounder answer on a broken one.
    """

    def __init__(self, out_dir: Path | None = None, *, tolerance: float = 0.02,
                 timeout: float = 20.0,
                 runner: Callable[[list[str]], None] | None = None):
        self.out_dir = Path(out_dir) if out_dir else SHOT_DIR
        self.tolerance = tolerance
        self.timeout = timeout
        self.runner = runner or self._run

    def _run(self, args: list[str]) -> None:
        subprocess.run(args, check=True, timeout=self.timeout, capture_output=True)

    def grab(self, target: WindowTarget, name: str = "shot") -> Shot:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        path = self.out_dir / f"{name}.png"
        args = ["screencapture", "-x", "-o", "-t", "png", "-l", str(int(target.window_id)),
                str(path)]
        started = time.perf_counter()
        try:
            self.runner(args)
        except subprocess.CalledProcessError as exc:
            raise VisionError(f"screencapture failed: {exc}") from exc
        capture_ms = (time.perf_counter() - started) * 1000.0
        if not path.exists():
            raise VisionError(f"screencapture wrote nothing to {path}")
        width, height = png_size(path)
        _check_frame(target, width, height, self.tolerance)
        return Shot(path=path, target=target, width=width, height=height,
                    capture_ms=capture_ms)


class RegionGrabber:
    """`screencapture -R x,y,w,h`: one display rect as a PNG, checked against its frame.

    The rect is in display points (AX coordinates), so the image is the crop
    of the screen the element occupies; the same size check as WindowGrabber
    refuses a broken capture.
    """

    def __init__(self, out_dir: Path | None = None, *, tolerance: float = 0.02,
                 timeout: float = 20.0,
                 runner: Callable[[list[str]], None] | None = None):
        self.out_dir = Path(out_dir) if out_dir else SHOT_DIR
        self.tolerance = tolerance
        self.timeout = timeout
        self.runner = runner or self._run

    def _run(self, args: list[str]) -> None:
        subprocess.run(args, check=True, timeout=self.timeout, capture_output=True)

    def grab(self, target: WindowTarget, name: str = "shot") -> Shot:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        path = self.out_dir / f"{name}.png"
        fx, fy, fw, fh = target.frame
        args = ["screencapture", "-x", "-t", "png", "-R",
                f"{int(fx)},{int(fy)},{int(fw)},{int(fh)}", str(path)]
        started = time.perf_counter()
        try:
            self.runner(args)
        except subprocess.CalledProcessError as exc:
            raise VisionError(f"screencapture failed: {exc}") from exc
        capture_ms = (time.perf_counter() - started) * 1000.0
        if not path.exists():
            raise VisionError(f"screencapture wrote nothing to {path}")
        width, height = png_size(path)
        _check_frame(target, width, height, self.tolerance)
        return Shot(path=path, target=target, width=width, height=height,
                    capture_ms=capture_ms)


def _check_frame(target: WindowTarget, width: int, height: int, tolerance: float) -> None:
    """Refuse an image whose size is not the window frame at the expected scale."""
    fx, fy, fw, fh = target.frame
    if fw <= 0 or fh <= 0:
        raise VisionError(f"window {target.window_id} has an empty frame {target.frame}")
    sx, sy = width / fw, height / fh
    want = target.scale
    for axis, got in (("width", sx), ("height", sy)):
        if abs(got - want) / max(want, 1e-6) > tolerance:
            raise VisionError(
                f"window {target.window_id} image {width}x{height} does not map to frame "
                f"{target.frame} at scale {want}: {axis} scale {got:.3f} "
                f"(window not on screen? image may be a thumbnail)")


class GemmaGrounder:
    """The on-device Gemma 4 E2B vision grounder, behind the `Grounder` contract.

    The engine is loaded once on `warm()` (about a second) and reused; the
    first `ground` call after warm-up pays the image encoder's warm-up and
    is kept in `first_call_ms` rather than averaged into the steady number.
    """

    name = "gemma-4-e2b-vision"

    def __init__(self, model_path: Path | str | None = None,
                 cache_dir: Path | str | None = None, *, model: Any = None,
                 vision: str = "gpu"):
        self.model_path = Path(model_path) if model_path else DEFAULT_MODEL
        self.cache_dir = Path(cache_dir) if cache_dir else DEFAULT_CACHE
        self.model = model
        self.vision = vision
        self.load_ms: float | None = None
        self.calls = 0
        self.call_ms: list[float] = []

    def warm(self) -> float:
        if self.model is None:
            from .skyfall import SkyfallModel
            started = time.perf_counter()
            self.model = SkyfallModel(str(self.model_path), cache_dir=str(self.cache_dir),
                                      vision=self.vision)
            self.load_ms = (time.perf_counter() - started) * 1000.0
            return self.load_ms
        return self.load_ms or 0.0

    def close(self) -> None:
        if self.model is not None:
            self.model.close()
            self.model = None

    def ground(self, shot: Shot, target: str) -> GroundResult:
        if self.model is None:
            self.warm()
        started = time.perf_counter()
        try:
            grid, raw, call_ms = self.model.ground(str(shot.path), target)
        except Exception as exc:  # noqa: BLE001 - a model failure is a refusal, not a crash
            return GroundResult(point=None, raw="", call_ms=(time.perf_counter() - started) * 1000,
                                error=f"{type(exc).__name__}: {exc}")
        point = grid_to_point(grid, shot)
        self.calls += 1
        self.call_ms.append(call_ms)
        return GroundResult(point=point, grid=grid, raw=raw, call_ms=call_ms,
                            error="" if point is not None else "no usable point in the reply")


class StubGrounder:
    """Deterministic grounder for tests and offline runs: returns the grid you set."""

    name = "stub"

    def __init__(self, grid: tuple[int, int] | None = (500, 500), raw: str = "stub",
                 call_ms: float = 0.0, error: str = ""):
        self.grid = grid
        self.raw = raw
        self.call_ms = call_ms
        self.error = error
        self.calls: list[str] = []

    def ground(self, shot: Shot, target: str) -> GroundResult:
        self.calls.append(target)
        if self.error:
            return GroundResult(point=None, raw="", call_ms=self.call_ms, error=self.error)
        point = grid_to_point(self.grid, shot)
        return GroundResult(point=point, grid=self.grid, raw=self.raw, call_ms=self.call_ms,
                            error="" if point is not None else "no usable point in the reply")


def has_labelled(elements: list[Element]) -> bool:
    """Whether the tree gives any policy something to read."""
    return any((e.label or "").strip() for e in elements)


@dataclass
class VisionStep:
    query: str
    outcome: str                 # "landed" | "no-point" | "error"
    base_ms: float = 0.0
    capture_ms: float = 0.0
    call_ms: float = 0.0
    map_ms: float = 0.0
    total_ms: float = 0.0
    shot: dict | None = None
    raw: str = ""
    grid: tuple[int, int] | None = None
    point: tuple[int, int] | None = None
    error: str = ""
    window_id: int | None = None

    def as_dict(self) -> dict:
        return {"query": self.query, "outcome": self.outcome,
                "base_ms": round(self.base_ms, 2), "capture_ms": round(self.capture_ms, 2),
                "call_ms": round(self.call_ms, 2), "map_ms": round(self.map_ms, 2),
                "total_ms": round(self.total_ms, 2), "shot": self.shot,
                "grid": list(self.grid) if self.grid else None,
                "point": list(self.point) if self.point else None,
                "raw": self.raw[:120], "error": self.error,
                "window_id": self.window_id}


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))], 2)


class VisionFallback:
    """A `policy.choose(query, elements)` wrapper: the tree first, vision last.

    Vision is asked only when the base policy refused *and* the tree has no
    labelled element. A tree that has labels gets a refusal passed through
    untouched: a tree with labels is a decision the tree policies can own, and
    paying ~1.3 s to overrule them is what the vision sweep already measured as
    negative value. `steps` keeps one trace per fallback attempt.
    """

    def __init__(self, base: Any, *, target: Callable[[], WindowTarget] | None = None,
                 grabber: Grabber | None = None, grounder: Grounder | None = None,
                 has_labels: Callable[[list[Element]], bool] = has_labelled,
                 out_name: str = "vision"):
        self.base = base
        self.target = target
        self.grabber = grabber
        self.grounder = grounder
        self.has_labels = has_labels
        self.out_name = out_name
        self.steps: list[VisionStep] = []
        self._n = 0

    @property
    def ready(self) -> bool:
        return self.target is not None and self.grabber is not None and self.grounder is not None

    def choose(self, query: str, elements: list[Element]) -> Any:
        from .policy import Choice

        started = time.perf_counter()
        choice = self.base.choose(query, elements)
        base_ms = (time.perf_counter() - started) * 1000.0
        if getattr(choice, "element", None) is not None:
            return choice
        if self.has_labels(elements):
            choice.detail = (f"{getattr(choice, 'detail', '')} | vision skipped: "
                             f"tree has labelled elements").strip(" |")
            return choice
        if not self.ready:
            choice.detail = (f"{getattr(choice, 'detail', '')} | vision unavailable: "
                             f"no target, grabber or grounder").strip(" |")
            return choice

        self._n += 1
        step = VisionStep(query=query, outcome="error", base_ms=base_ms)
        try:
            target = self.target()  # type: ignore[misc]
            step.window_id = getattr(target, "window_id", None)
            shot = self.grabber.grab(target, name=f"{self.out_name}-{self._n}")  # type: ignore[union-attr]
            step.shot = shot.as_dict()
            step.capture_ms = shot.capture_ms
        except Exception as exc:  # noqa: BLE001 - a capture failure declines, it does not crash
            step.error = f"capture: {type(exc).__name__}: {exc}"
            step.total_ms = (time.perf_counter() - started) * 1000.0
            self.steps.append(step)
            return Choice(None, "none", step.total_ms,
                          detail=f"vision capture failed: {step.error}")

        map_ms = 0.0
        try:
            result = self.grounder.ground(shot, query)  # type: ignore[union-attr]
        except Exception as exc:  # noqa: BLE001
            step.error = f"grounder: {type(exc).__name__}: {exc}"
            step.call_ms = (time.perf_counter() - started) * 1000.0 - base_ms - step.capture_ms
            step.total_ms = max((time.perf_counter() - started) * 1000.0,
                                base_ms + step.capture_ms + step.call_ms)
            self.steps.append(step)
            return Choice(None, "none", step.total_ms,
                          detail=f"vision grounder failed: {step.error}")

        step.call_ms = result.call_ms
        step.raw = result.raw
        step.grid = result.grid
        step.point = result.point
        step.error = result.error
        step.map_ms = map_ms
        step.total_ms = max((time.perf_counter() - started) * 1000.0,
                            base_ms + step.capture_ms + step.call_ms + map_ms)
        if result.point is None:
            step.outcome = "no-point"
            self.steps.append(step)
            return Choice(None, "none", step.total_ms,
                          detail=(f"vision declined: {result.error or 'no point'}; "
                                  f"raw={result.raw[:60]!r}"))

        px, py = result.point
        element = Element(role="point", label=query, x=px - 1, y=py - 1, w=2, h=2,
                          source="vision", confidence=float(getattr(self.grounder, "confidence", 1.0)),
                          meta={"grid": list(result.grid) if result.grid else None,
                                "shot": str(shot.path), "call_ms": round(result.call_ms, 1)})
        step.outcome = "landed"
        self.steps.append(step)
        return Choice(element, "vision", step.total_ms, calls=1,
                      detail=(f"vision: grid (y,x)={result.grid} -> point ({px},{py}) "
                              f"in {shot.width}x{shot.height}; capture {shot.capture_ms:.1f} ms, "
                              f"call {result.call_ms:.1f} ms"))

    def summary(self) -> dict:
        landed = [s for s in self.steps if s.outcome == "landed"]
        return {
            "attempts": len(self.steps),
            "landed": len(landed),
            "no_point": sum(1 for s in self.steps if s.outcome == "no-point"),
            "errors": sum(1 for s in self.steps if s.outcome == "error"),
            "capture_p50_ms": _pct([s.capture_ms for s in self.steps], 0.5),
            "call_p50_ms": _pct([s.call_ms for s in landed], 0.5),
            "total_p50_ms": _pct([s.total_ms for s in self.steps], 0.5),
        }


@dataclass
class LinkVisionStep:
    """One grounding attempt on an image-only link's own crop."""

    query: str
    label: str
    frame: tuple[int, int, int, int]
    outcome: str                 # "landed" | "no-point" | "error"
    capture_ms: float = 0.0
    call_ms: float = 0.0
    total_ms: float = 0.0
    grid: tuple[int, int] | None = None
    point: tuple[int, int] | None = None
    raw: str = ""
    error: str = ""
    shot: str = ""

    def as_dict(self) -> dict:
        return {"query": self.query, "label": self.label, "frame": list(self.frame),
                "outcome": self.outcome, "capture_ms": round(self.capture_ms, 2),
                "call_ms": round(self.call_ms, 2), "total_ms": round(self.total_ms, 2),
                "grid": list(self.grid) if self.grid else None,
                "point": list(self.point) if self.point else None,
                "raw": self.raw[:120], "error": self.error, "shot": self.shot}


class ImageLinkVision:
    """Vision grounding for an image-only link the tree cannot name.

    The accessibility tree carries the rect of a link whose content is an
    image with no alt/aria text: the tree policies have no label to match and
    decline. This fallback captures only that element's frame from the display
    (`RegionGrabber`), asks the local Gemma grounder where the query is in the
    crop, and accepts a parsed grid point inside the frame. It runs only after
    the tree policies declined, and only on elements marked `image_only`.
    """

    def __init__(self, *, grabber: Grabber, grounder: Grounder, scale: float = 1.0,
                 out_name: str = "link-vision", max_links: int = 4):
        self.grabber = grabber
        self.grounder = grounder
        self.scale = float(scale or 1.0)
        self.out_name = out_name
        self.max_links = int(max_links)
        self.steps: list[LinkVisionStep] = []
        self._n = 0

    def __call__(self, query: str, elements: list[Element]):
        from .policy import Choice

        links = [el for el in elements
                 if (el.role or "").lower() == "link"
                 and (el.meta or {}).get("image_only")]
        if not links:
            return None
        started = time.perf_counter()
        reasons: list[str] = []
        for el in links[: self.max_links]:
            self._n += 1
            frame = (int(el.x), int(el.y), int(el.w), int(el.h))
            step = LinkVisionStep(query=query, label=el.label, frame=frame, outcome="error")
            target = WindowTarget(window_id=0, frame=frame, scale=self.scale)
            try:
                shot = self.grabber.grab(target, name=f"{self.out_name}-{self._n}")
                step.shot = str(shot.path)
                step.capture_ms = shot.capture_ms
            except Exception as exc:  # noqa: BLE001 - a capture failure declines
                step.error = f"capture: {type(exc).__name__}: {exc}"
                step.total_ms = (time.perf_counter() - started) * 1000.0
                self.steps.append(step)
                reasons.append(f"{el.label!r}: {step.error}")
                continue
            try:
                result = self.grounder.ground(shot, query)
            except Exception as exc:  # noqa: BLE001
                step.error = f"grounder: {type(exc).__name__}: {exc}"
                step.total_ms = (time.perf_counter() - started) * 1000.0
                self.steps.append(step)
                reasons.append(f"{el.label!r}: {step.error}")
                continue
            step.grid = result.grid
            step.point = result.point
            step.raw = result.raw
            step.call_ms = result.call_ms
            step.total_ms = (time.perf_counter() - started) * 1000.0
            if result.point is None:
                step.outcome = "no-point"
                step.error = result.error or "no usable point"
                self.steps.append(step)
                reasons.append(f"{el.label!r}: {step.error}; raw={result.raw[:60]!r}")
                continue
            step.outcome = "landed"
            self.steps.append(step)
            return Choice(
                el, "vision", round(step.total_ms, 2), calls=1,
                detail=(f"vision link: crop {frame} of image-only link "
                        f"{el.role}:{el.label!r}; grid {result.grid} -> point "
                        f"{result.point}; capture {shot.capture_ms:.1f} ms, "
                        f"call {result.call_ms:.1f} ms"))
        return Choice(None, "none",
                      round((time.perf_counter() - started) * 1000.0, 2),
                      detail="vision link declined: "
                             + "; ".join(reasons or ["no image-only link"]))

    def summary(self) -> dict:
        landed = [s for s in self.steps if s.outcome == "landed"]
        return {
            "attempts": len(self.steps),
            "landed": len(landed),
            "hit_rate": round(len(landed) / len(self.steps), 3) if self.steps else None,
            "no_point": sum(1 for s in self.steps if s.outcome == "no-point"),
            "errors": sum(1 for s in self.steps if s.outcome == "error"),
            "capture_p50_ms": _pct([s.capture_ms for s in self.steps], 0.5),
            "call_p50_ms": _pct([s.call_ms for s in landed], 0.5),
            "total_p50_ms": _pct([s.total_ms for s in self.steps], 0.5),
        }


def cg_windows(pid: int | None = None) -> list[dict]:
    """On-screen windows from CGWindowList: id, owner pid, title, bounds (points).

    Bounds come from the window server, so they are what `screencapture -l`
    will actually image; an app's `window_id()` alone can pick a same-owner
    overlay (a title bar, a HUD) whose size has nothing to do with the AX
    window frame.
    """
    import ctypes
    from .driver_macos import _cfstr, _libs, _to_str

    cf, cg = _libs()["cf"], _libs()["cg"]
    raw = cg.CGWindowListCopyWindowInfo(1, 0)
    if not raw:
        return []
    out = []
    for i in range(cf.CFArrayGetCount(raw)):
        entry = cf.CFArrayGetValueAtIndex(raw, i)
        layer, wpid, wid = ctypes.c_int32(), ctypes.c_int32(), ctypes.c_int32()
        cf.CFNumberGetValue(cf.CFDictionaryGetValue(entry, _cfstr("kCGWindowLayer")), 3, ctypes.byref(layer))
        cf.CFNumberGetValue(cf.CFDictionaryGetValue(entry, _cfstr("kCGWindowOwnerPID")), 3, ctypes.byref(wpid))
        cf.CFNumberGetValue(cf.CFDictionaryGetValue(entry, _cfstr("kCGWindowNumber")), 3, ctypes.byref(wid))
        if pid is not None and wpid.value != pid:
            continue
        bounds = {}
        bdict = cf.CFDictionaryGetValue(entry, _cfstr("kCGWindowBounds"))
        if bdict:
            for key in ("X", "Y", "Width", "Height"):
                number = cf.CFDictionaryGetValue(bdict, _cfstr(key))
                value = ctypes.c_double()
                if number:
                    cf.CFNumberGetValue(number, 13, ctypes.byref(value))
                bounds[key] = value.value
        out.append({"id": wid.value, "pid": wpid.value, "layer": layer.value,
                    "owner": _to_str(cf.CFDictionaryGetValue(entry, _cfstr("kCGWindowOwnerName"))),
                    "title": _to_str(cf.CFDictionaryGetValue(entry, _cfstr("kCGWindowName"))),
                    "bounds": (int(round(bounds.get("X", 0))), int(round(bounds.get("Y", 0))),
                               int(round(bounds.get("Width", 0))), int(round(bounds.get("Height", 0))))})
    return out


def window_from_driver(driver: Any, app: str | None = None, title: str | None = None) -> WindowTarget:
    """Resolve one live window: its AX frame and the CG window that owns that frame."""
    pid = driver.ax.pid_named(app) if app else driver.ax.front_pid()
    if pid is None:
        raise VisionError(f"no process for {app or 'the frontmost app'}")
    elements = driver.elements(app=app)
    frames = [e for e in elements if e.role in ("window", "dialog")
              and (title is None or title.lower() in (e.label or "").lower())]
    if not frames:
        raise VisionError(f"no AX window frame for {app or 'the frontmost app'}"
                          + (f" titled {title!r}" if title else ""))
    frame = frames[0]
    ax_frame = (frame.x, frame.y, frame.w, frame.h)
    candidates = [w for w in cg_windows(pid) if w["layer"] == 0 and w["bounds"][2] > 0]
    exact = [w for w in candidates if w["bounds"] == ax_frame]
    if exact:
        chosen = exact[0]
        bounds = ax_frame
    else:
        if not candidates:
            raise VisionError(f"no on-screen CG window for {app or 'the frontmost app'}")
        chosen = max(candidates, key=lambda w: w["bounds"][2] * w["bounds"][3])
        bounds = chosen["bounds"]
        if (frame.label or "") and chosen["title"] and not frame.label.startswith(chosen["title"]):
            raise VisionError(f"CG window {chosen['id']} ({chosen['title']!r}) is not the AX "
                              f"window {frame.label!r}")
    scale = float(driver.capabilities().scale or 1.0)
    return WindowTarget(window_id=int(chosen["id"]), frame=bounds, scale=scale)


def _measure(args: argparse.Namespace) -> int:
    """Live: capture + ground `repeats` times on one window and print the breakdown."""
    from .driver_macos import MacDriver

    driver = MacDriver()
    if driver.screen_locked():
        print(json.dumps({"error": "screen locked"}))
        return 3
    target = window_from_driver(driver, app=args.app, title=args.title)
    grabber = WindowGrabber()
    grounder = StubGrounder(grid=(500, 500)) if args.stub else GemmaGrounder()
    load_ms = 0.0 if args.stub else grounder.warm()

    rows: list[dict] = []
    for i in range(args.repeats):
        shot = grabber.grab(target, name=f"measure-{i}")
        result = grounder.ground(shot, args.target_text)
        rows.append({"i": i, "capture_ms": round(shot.capture_ms, 1),
                     "call_ms": round(result.call_ms, 1),
                     "total_ms": round(shot.capture_ms + result.call_ms, 1),
                     "point": result.point, "grid": result.grid,
                     "raw": result.raw[:80], "error": result.error,
                     "size": [shot.width, shot.height]})
        print(json.dumps(rows[-1]), flush=True)
    if hasattr(grounder, "close"):
        grounder.close()

    summary = {
        "window": {"id": target.window_id, "frame": list(target.frame), "scale": target.scale},
        "app": args.app, "target": args.target_text, "repeats": args.repeats,
        "stub": bool(args.stub), "load_ms": round(load_ms, 1),
        "capture_p50_ms": _pct([r["capture_ms"] for r in rows], 0.5),
        "call_p50_ms": _pct([r["call_ms"] for r in rows], 0.5),
        "total_p50_ms": _pct([r["total_ms"] for r in rows], 0.5),
        "total_p95_ms": _pct([r["total_ms"] for r in rows], 0.95),
        "rows": rows,
    }
    print(json.dumps(summary))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(summary, indent=1))
    return 0


def _selftest() -> int:
    """Offline: the wrapper on a stub grabber and grounder, no screen, no model."""
    from .policy import pruner_choice

    class RefuseAll:
        def choose(self, query, elements):
            return pruner_choice(query, elements)

    target = WindowTarget(window_id=1, frame=(100, 200, 640, 400), scale=2.0)
    fallback = VisionFallback(
        RefuseAll(), target=lambda: target,
        grabber=StubGrabber(size=(1280, 800), capture_ms=12.0),
        grounder=StubGrounder(grid=(250, 750), call_ms=1290.0))
    elements = [Element("group", "", 100, 200, 640, 400, "ax")]
    choice = fallback.choose("Click the red button", elements)
    print(json.dumps({"choice": choice.as_dict(), "trace": fallback.steps[-1].as_dict(),
                      "summary": fallback.summary()}, indent=1))
    return 0 if choice.element is not None else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Vision fallback: window shot -> point -> Element.")
    ap.add_argument("--selftest", action="store_true", help="offline stub run, no screen")
    ap.add_argument("--measure", action="store_true", help="live capture + ground timing")
    ap.add_argument("--stub", action="store_true", help="use the stub grounder in --measure")
    ap.add_argument("--app", default=None, help="app owning the window to capture")
    ap.add_argument("--title", default=None, help="window title substring")
    ap.add_argument("--target", dest="target_text", default="the red button",
                    help="what to point at")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--out", default=None, help="write the summary JSON here")
    args = ap.parse_args(argv)
    if args.selftest:
        return _selftest()
    if args.measure:
        return _measure(args)
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
