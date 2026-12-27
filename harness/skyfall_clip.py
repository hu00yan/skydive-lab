"""On-demand ScreenCaptureKit screenshots at four scopes.

`skyfall_clip.swift` is a long-lived helper speaking JSON lines on stdin/stdout.
It wraps `SCScreenshotManager.captureImage(contentFilter:configuration:)`, so a
capture is an on-demand ScreenCaptureKit image rather than a fresh process per
shot (`screencapture` CLI) or a streamed frame. Scopes:

    screen   the main display
    window   one window by CGWindowID (desktop-independent filter)
    app      the largest on-screen window of a named app
    region   an arbitrary rect in display points

Each `ClipShot` is a `ShotObservation` (same path/rect/pixel mapping as
`skyfall_shot`) plus the helper-side timings: `capture_ms` for the
SCScreenshotManager call, `encode_ms` for the PNG write, `roundtrip_ms` for the
whole request as the caller sees it.
"""

from __future__ import annotations

import atexit
import json
import os
import subprocess
import time
from dataclasses import dataclass, replace
from pathlib import Path

from .skyfall_shot import Rect, ShotObservation, window_rect
from .skyfall_vision import VisionError, cg_windows, png_size

HERE = Path(__file__).resolve().parent
SWIFT_SRC = HERE / "skyfall_clip.swift"
BUILD_DIR = Path(os.environ.get("SKYFALL_CLIP_DIR",
                                Path.home() / ".capy" / "work" / "skyfall-clip"))
BINARY = BUILD_DIR / "bin" / "skyfall-clip"
SHOT_DIR = Path(os.environ.get("SKYFALL_CLIP_SHOTS",
                               Path.home() / ".capy" / "work" / "skyfall-clip" / "shots"))


def ensure_helper(rebuild: bool = False) -> Path:
    if BINARY.exists() and not rebuild and BINARY.stat().st_mtime >= SWIFT_SRC.stat().st_mtime:
        return BINARY
    BINARY.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["swiftc", "-O", "-swift-version", "5", "-o", str(BINARY), str(SWIFT_SRC),
           "-framework", "ScreenCaptureKit", "-framework", "CoreGraphics",
           "-framework", "ImageIO", "-framework", "AppKit",
           "-framework", "UniformTypeIdentifiers"]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise VisionError(f"swiftc failed:\n{res.stderr[-2000:]}")
    return BINARY


@dataclass(frozen=True)
class ClipShot(ShotObservation):
    """A ScreenCaptureKit capture: the shared observation plus helper timings."""

    encode_ms: float = 0.0
    roundtrip_ms: float = 0.0

    def as_dict(self) -> dict:
        base = super().as_dict()
        base.update({"encode_ms": round(self.encode_ms, 2),
                     "roundtrip_ms": round(self.roundtrip_ms, 2)})
        return base


class ClipCapturer:
    """One long-lived skyfall-clip helper; each `capture` is one round trip."""

    def __init__(self, out_dir: Path | None = None, *, helper: Path | None = None,
                 timeout: float = 20.0):
        self.out_dir = Path(out_dir) if out_dir else SHOT_DIR
        self.helper = Path(helper) if helper else ensure_helper()
        self.timeout = timeout
        self._proc: subprocess.Popen | None = None
        atexit.register(self.close)

    def _start(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._proc = subprocess.Popen(
            [str(self.helper)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, bufsize=1)

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                proc.stdin.flush()
                proc.wait(timeout=3)
        except Exception:  # noqa: BLE001 - best effort teardown
            proc.kill()
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            try:
                pipe.close()
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self) -> "ClipCapturer":
        self._start()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _request(self, req: dict) -> dict:
        self._start()
        assert self._proc is not None and self._proc.stdin and self._proc.stdout
        self._proc.stdin.write(json.dumps(req) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        if not line:
            err = self._proc.stderr.read() if self._proc.stderr else ""
            raise VisionError(f"skyfall-clip exited: {err[-400:]}")
        reply = json.loads(line)
        if not reply.get("ok"):
            raise VisionError(f"skyfall-clip: {reply.get('error', 'failed')}")
        return reply

    def capture(self, scope: str, *, rect: Rect | None = None, window_id: int | None = None,
                app: str | None = None, name: str | None = None) -> ClipShot:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        path = self.out_dir / f"{name or scope}.png"
        req: dict = {"cmd": "capture", "scope": scope, "out": str(path)}
        expected_rect: Rect | None = None
        window_ids: tuple[int, ...] = ()
        if scope == "window":
            if window_id is None:
                raise VisionError("window scope needs a window_id")
            try:
                expected_rect = window_rect(int(window_id))
            except VisionError:
                expected_rect = None
            window_ids = (int(window_id),)
            req["window_id"] = int(window_id)
        elif scope == "app":
            if not app:
                raise VisionError("app scope needs an app name")
            wins = [w for w in cg_windows()
                    if w["layer"] == 0 and (w["owner"] or "").lower() == app.lower()
                    and w["bounds"][2] > 0 and w["bounds"][3] > 0]
            if wins:
                best = max(wins, key=lambda w: w["bounds"][2] * w["bounds"][3])
                window_ids = (int(best["id"]),)
                expected_rect = Rect(*best["bounds"])
            req["app"] = app
        elif scope == "region":
            if rect is None:
                raise VisionError("region scope needs a rect")
            expected_rect = rect
            req["rect"] = list(rect.as_tuple())
        elif scope != "screen":
            raise VisionError(f"unknown scope {scope!r}")

        started = time.perf_counter()
        last: Exception | None = None
        for attempt in range(3):
            try:
                reply = self._request(req)
                break
            except VisionError as exc:
                last = exc
                time.sleep(0.15 * (attempt + 1))
        else:
            raise last  # type: ignore[misc]
        roundtrip_ms = (time.perf_counter() - started) * 1000.0
        width, height = png_size(path)
        x, y, w, h = (int(v) for v in reply.get("rect", [0, 0, width, height]))
        covered = Rect(x, y, w, h)
        # The window server's bounds are the display-point truth for a window:
        # the helper's own frame math can differ by the menu bar offset, and
        # every point mapping (grounder grid -> click) rides on this rect.
        if expected_rect is not None and expected_rect.w > 0 and expected_rect.h > 0:
            covered = expected_rect
        return ClipShot(scope=scope, path=path, rect=covered, width=width, height=height,
                        capture_ms=float(reply.get("capture_ms", 0.0)), source="screencapturekit",
                        bytes=path.stat().st_size, window_ids=window_ids,
                        scale=float(reply.get("scale", 1.0)),
                        encode_ms=float(reply.get("encode_ms", 0.0)),
                        roundtrip_ms=roundtrip_ms)

    def crop(self, source: ClipShot, rect: Rect, *, name: str | None = None) -> ClipShot:
        """A sub-region of a captured screen shot, cropped in-process."""
        from .skyfall_shot import crop_observation

        path = self.out_dir / f"{name or 'crop'}.png"
        obs = crop_observation(source, rect, path=path)
        return ClipShot(scope="region", path=obs.path, rect=obs.rect, width=obs.width,
                        height=obs.height, capture_ms=obs.capture_ms, source="crop",
                        bytes=obs.bytes, window_ids=source.window_ids, scale=obs.scale)


class CropVisionPolicy:
    """Tree first; when the tree cannot own the decision, crop + ground on-device.

    Wraps any `policy.choose(query, elements)` policy. When the base policy
    picks an element, that is the answer (the tree sufficed: no crop, no model).
    When it refuses, the observation narrows to a crop: the frontmost app's
    window, or the AX region of a label that partly matches the query when one
    is smaller than the window. The crop goes to the local vision grounder
    (Gemma 4 E2B), whose grid answer maps back to display points through the
    crop's own rect, and the point becomes an `Element` for the loop's act gate.

    `bar.py` records `steps` with every trigger, scope, size and timing so the
    crop path's cost is measured, not assumed.
    """

    def __init__(self, base, *, device=None, capturer: "ClipCapturer | None" = None,
                 grounder=None, max_nodes: int = 200, target=None):
        self.base = base
        self.device = device
        self.capturer = capturer
        self.grounder = grounder
        self.max_nodes = int(max_nodes)
        self.target = target
        self.steps: list[dict] = []
        self._n = 0

    @property
    def last(self):
        return getattr(self.base, "last", None)

    @property
    def model_calls(self) -> int:
        return int(getattr(self.base, "model_calls", 0) or 0)

    def _window_for_query(self, query: str, elements: list) -> tuple[int | None, Rect | None, str]:
        """The window to crop and, if a partial label match gives a smaller box, its rect."""
        pid = None
        if self.device is not None:
            driver = getattr(self.device, "driver", None)
            if driver is not None:
                try:
                    pid = driver.ax.pid_named(self.device.frontmost())
                except Exception:  # noqa: BLE001
                    pid = None
        if pid is not None:
            pool = cg_windows(pid)
        elif self.device is None:
            pool = cg_windows()
        else:
            pool = []
        wins = [w for w in pool if w["layer"] == 0 and w["bounds"][2] > 0
                and w["bounds"][3] > 0]
        if not wins:
            return None, None, "no-window"
        win = max(wins, key=lambda w: w["bounds"][2] * w["bounds"][3])
        window_rect = Rect(*win["bounds"])
        words = {w for w in query.lower().split() if len(w) > 2}
        best: Rect | None = None
        for el in elements:
            area = getattr(el, "w", 0) * getattr(el, "h", 0)
            if area <= 0 or area >= window_rect.w * window_rect.h:
                continue
            label = (getattr(el, "label", "") or "").lower().strip()
            if not label:
                continue
            # A single shared word ("lab" in "Notify lab" for "Vision lab") is
            # not the target: accept only the whole query or every word.
            matched = (query.lower().strip() in label
                       or (words and all(word in label for word in words)))
            if matched:
                rect = Rect(int(el.x), int(el.y), int(el.w), int(el.h))
                if best is None or area < best.w * best.h:
                    best = rect
        return int(win["id"]), best or window_rect, "window"

    def choose(self, query: str, elements: list):
        from .skyfall_agent import AgentChoice
        from .skyfall_vision import has_labelled

        started = time.perf_counter()
        choice = self.base.choose(query, elements)
        if getattr(choice, "element", None) is not None:
            return choice
        if self.capturer is None or self.grounder is None:
            return choice
        big = len(elements) > self.max_nodes
        trigger = "big-tree" if big else ("no-labels" if not has_labelled(elements) else "no-match")

        self._n += 1
        step: dict = {"query": query, "trigger": trigger, "nodes": len(elements),
                      "outcome": "error"}
        try:
            if self.target is not None:
                target = self.target()
                if isinstance(target, ClipShot):
                    clip = target
                else:
                    clip = self.capturer.capture("window", window_id=target.window_id,
                                                 name=f"crop-{self._n}")
            else:
                wid, rect, why = self._window_for_query(query, elements)
                if wid is None:
                    raise VisionError(f"no crop window ({why})")
                clip = self.capturer.capture("window", window_id=wid, name=f"crop-{self._n}")
                if rect is not None and rect != clip.rect:
                    try:
                        clip = self.capturer.crop(clip, rect, name=f"crop-{self._n}-r")
                    except VisionError:
                        pass  # the element rect did not sit inside the window crop; keep the window
            step.update({"scope": clip.scope, "rect": list(clip.rect.as_tuple()),
                         "image_px": [clip.width, clip.height], "bytes": clip.bytes,
                         "capture_ms": round(clip.capture_ms, 2),
                         "encode_ms": round(clip.encode_ms, 2),
                         "roundtrip_ms": round(clip.roundtrip_ms, 2),
                         "window_ids": list(clip.window_ids)})
        except Exception as exc:  # noqa: BLE001 - a capture failure declines
            step["error"] = f"capture: {type(exc).__name__}: {exc}"
            step["total_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
            self.steps.append(step)
            return AgentChoice(None, "none", step["total_ms"],
                               calls=0, detail=f"crop capture failed: {step['error']}")

        shot = clip_to_shot(clip, frame=clip.rect.as_tuple())
        try:
            result = self.grounder.ground(shot, query)
        except Exception as exc:  # noqa: BLE001
            step["error"] = f"grounder: {type(exc).__name__}: {exc}"
            step["total_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
            self.steps.append(step)
            return AgentChoice(None, "none", step["total_ms"], calls=0,
                               detail=f"crop grounder failed: {step['error']}")

        step["call_ms"] = round(result.call_ms, 2)
        step["grid"] = list(result.grid) if result.grid else None
        step["raw"] = result.raw[:120]
        step["error"] = result.error
        step["total_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
        if result.point is None:
            step["outcome"] = "no-point"
            self.steps.append(step)
            return AgentChoice(None, "none", step["total_ms"], calls=1,
                               detail=f"crop vision declined: {result.error or 'no point'}")

        px, py = result.point
        step["outcome"] = "landed"
        step["point"] = [px, py]
        self.steps.append(step)
        element = _point_element(query, px, py, clip, result)
        return AgentChoice(element, "vision-crop", step["total_ms"], calls=1,
                           detail=(f"crop {clip.scope} {clip.rect.as_tuple()} "
                                   f"{clip.width}x{clip.height} ({clip.bytes} B): grid "
                                   f"(y,x)={result.grid} -> ({px},{py}) "
                                   f"capture {clip.capture_ms:.0f} ms, "
                                   f"call {result.call_ms:.0f} ms"))


def _point_element(query: str, px: int, py: int, clip: ClipShot, result) -> object:
    from .elements import Element

    return Element(role="point", label=query, x=px - 1, y=py - 1, w=2, h=2,
                   source="vision", confidence=1.0,
                   meta={"grid": list(result.grid) if result.grid else None,
                         "shot": str(clip.path), "scope": clip.scope,
                         "rect": list(clip.rect.as_tuple()),
                         "call_ms": round(result.call_ms, 1)})


def clip_to_shot(clip: ClipShot, *, frame: tuple[int, int, int, int] | None = None):
    """Adapt a window ClipShot to the `Shot` the vision fallback grounds on."""
    from .skyfall_vision import Shot, WindowTarget

    wid = clip.window_ids[0] if clip.window_ids else 0
    rect = frame if frame is not None else clip.rect.as_tuple()
    target = WindowTarget(window_id=int(wid), frame=rect, scale=clip.scale or 1.0)
    return Shot(path=clip.path, target=target, width=clip.width, height=clip.height,
                capture_ms=clip.capture_ms)
