"""First-class screenshot observations: screen, app, window, or region.

A screenshot used to be a whole-display image taken once per look. That pays
for the full display (3456x2234 PNG on a retina Mac) even when the step only
concerns one window or one region. This module makes the scope part of the
observation: an `ShotObservation` is one PNG plus the display-point rect it
covers, so a point read off the image maps back to screen coordinates the same
way whether the image came from `screencapture` directly (`-R` for region and
app, `-l` for window) or from cropping an existing full-screen shot in-process
(CoreGraphics/ImageIO, no extra process).

    cap = ShotCapturer()
    obs = cap.capture("window", window_id=1234)
    obs = cap.capture("app", app="TextEdit")
    obs = cap.capture("region", rect=Rect(100, 100, 640, 480))
    full = cap.capture("screen")
    crop = crop_observation(full, Rect(100, 100, 640, 480))

Every observation carries `capture_ms` and the PNG `bytes`, so the latency and
payload comparison between the scopes is measured rather than assumed.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .skyfall_vision import VisionError, cg_windows, png_size

SHOT_DIR = Path(os.environ.get("SKYFALL_SHOT_DIR",
                               Path.home() / ".capy" / "work" / "skyfall-shot"))


@dataclass(frozen=True)
class Rect:
    """A rectangle in display points (the coordinate space of CGWindowList)."""

    x: int
    y: int
    w: int
    h: int

    def as_tuple(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.w, self.h)

    def union(self, other: "Rect") -> "Rect":
        x0, y0 = min(self.x, other.x), min(self.y, other.y)
        x1 = max(self.x + self.w, other.x + other.w)
        y1 = max(self.y + self.h, other.y + other.h)
        return Rect(x0, y0, max(x1 - x0, 0), max(y1 - y0, 0))

    def clamp(self, area: "Rect") -> "Rect":
        x0, y0 = max(self.x, area.x), max(self.y, area.y)
        x1 = min(self.x + self.w, area.x + area.w)
        y1 = min(self.y + self.h, area.y + area.h)
        return Rect(x0, y0, max(x1 - x0, 0), max(y1 - y0, 0))

    def to_pixels(self, scale: float) -> tuple[int, int, int, int]:
        return (int(round(self.x * scale)), int(round(self.y * scale)),
                int(round(self.w * scale)), int(round(self.h * scale)))


@dataclass(frozen=True)
class ShotObservation:
    """One screenshot plus the display-point rect it covers."""

    scope: str                      # "screen" | "app" | "window" | "region"
    path: Path
    rect: Rect                      # display points covered by the image
    width: int                      # image pixels
    height: int
    capture_ms: float
    source: str                     # "screencapture" | "crop"
    bytes: int = 0
    window_ids: tuple[int, ...] = ()
    scale: float = 1.0

    def to_points(self, px: float, py: float) -> tuple[int, int]:
        """An image pixel back to display points (the inverse of the crop)."""
        sx = self.width / max(self.rect.w, 1)
        sy = self.height / max(self.rect.h, 1)
        return (int(round(self.rect.x + px / sx)), int(round(self.rect.y + py / sy)))

    def as_dict(self) -> dict:
        return {"scope": self.scope, "path": str(self.path), "source": self.source,
                "rect": list(self.rect.as_tuple()), "width": self.width,
                "height": self.height, "capture_ms": round(self.capture_ms, 2),
                "bytes": self.bytes, "window_ids": list(self.window_ids),
                "scale": self.scale}


def screen_rect() -> tuple[Rect, float]:
    """Main display bounds in points and its pixel scale."""
    from .driver_macos import CtypesDisplay

    display = CtypesDisplay()
    w, h = display.size()
    return Rect(0, 0, w, h), float(display.scale())


def _run_screencapture(args: list[str], path: Path, timeout: float = 20.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["screencapture", "-x", *args, "-t", "png", str(path)],
                   check=True, timeout=timeout, capture_output=True)


def _app_windows(app: str) -> list[dict]:
    """On-screen ordinary (layer 0) windows of one app, front to back."""
    wanted = app.lower()
    return [w for w in cg_windows()
            if w["layer"] == 0 and (w["owner"] or "").lower() == wanted
            and w["bounds"][2] > 0 and w["bounds"][3] > 0]


def app_rect(app: str) -> tuple[Rect, list[int]]:
    """Union of an app's on-screen windows, or the first word match of its name."""
    windows = _app_windows(app)
    if not windows:
        wanted = app.lower()
        windows = [w for w in cg_windows()
                   if w["layer"] == 0 and wanted in (w["owner"] or "").lower()
                   and w["bounds"][2] > 0 and w["bounds"][3] > 0]
    if not windows:
        raise VisionError(f"no on-screen windows for app {app!r}")
    union = Rect(*windows[0]["bounds"])
    for w in windows[1:]:
        union = union.union(Rect(*w["bounds"]))
    return union, [int(w["id"]) for w in windows]


def window_rect(window_id: int) -> Rect:
    for w in cg_windows():
        if int(w["id"]) == int(window_id):
            return Rect(*w["bounds"])
    raise VisionError(f"window {window_id} is not on screen")


class ShotCapturer:
    """Capture one observation in a chosen scope, with its latency recorded."""

    def __init__(self, out_dir: Path | None = None, *,
                 runner: Callable[[list[str], Path], None] | None = None,
                 timeout: float = 20.0):
        self.out_dir = Path(out_dir) if out_dir else SHOT_DIR
        self.runner = runner or (lambda args, path: _run_screencapture(args, path, timeout))

    def capture(self, scope: str, *, rect: Rect | None = None, window_id: int | None = None,
                app: str | None = None, name: str | None = None) -> ShotObservation:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        path = self.out_dir / f"{name or scope}.png"
        window_ids: tuple[int, ...] = ()
        area, scale = screen_rect()
        if scope == "screen":
            covered = area
            args: list[str] = []
        elif scope == "window":
            if window_id is None:
                raise VisionError("window scope needs a window_id")
            covered = window_rect(int(window_id)).clamp(area)
            window_ids = (int(window_id),)
            args = ["-o", "-l", str(int(window_id))]
        elif scope == "app":
            if not app:
                raise VisionError("app scope needs an app name")
            covered, ids = app_rect(app)
            covered = covered.clamp(area)
            window_ids = tuple(ids)
            args = ["-R", ",".join(str(v) for v in covered.as_tuple())]
        elif scope == "region":
            if rect is None:
                raise VisionError("region scope needs a rect")
            covered = rect.clamp(area)
            args = ["-R", ",".join(str(v) for v in covered.as_tuple())]
        else:
            raise VisionError(f"unknown scope {scope!r}")

        started = time.perf_counter()
        self.runner(args, path)
        elapsed = (time.perf_counter() - started) * 1000.0
        if not path.exists() or path.stat().st_size == 0:
            raise VisionError(f"screencapture wrote nothing to {path}")
        width, height = png_size(path)
        return ShotObservation(scope=scope, path=path, rect=covered, width=width,
                               height=height, capture_ms=elapsed, source="screencapture",
                               bytes=path.stat().st_size, window_ids=window_ids,
                               scale=scale)


def crop_observation(source: ShotObservation, rect: Rect, *,
                     path: Path | None = None) -> ShotObservation:
    """Crop a region out of an existing screen observation, in-process.

    `rect` is in display points; it is converted to source pixels using the
    source image's actual pixel-per-point ratio, so a retina screen shot is
    cropped at pixel resolution rather than downsampled.
    """
    target = Path(path) if path else source.path.with_name(
        f"{source.path.stem}-crop-{rect.x}-{rect.y}-{rect.w}-{rect.h}.png")
    sx = source.width / max(source.rect.w, 1)
    sy = source.height / max(source.rect.h, 1)
    px, py = int(round((rect.x - source.rect.x) * sx)), int(round((rect.y - source.rect.y) * sy))
    pw, ph = int(round(rect.w * sx)), int(round(rect.h * sy))
    pw, ph = min(pw, source.width - px), min(ph, source.height - py)
    if px < 0 or py < 0 or pw <= 0 or ph <= 0:
        raise VisionError(f"crop {rect.as_tuple()} falls outside {source.rect.as_tuple()}")
    started = time.perf_counter()
    crop_png(source.path, target, px, py, pw, ph)
    elapsed = (time.perf_counter() - started) * 1000.0
    width, height = png_size(target)
    return ShotObservation(scope="region", path=target, rect=rect, width=width,
                           height=height, capture_ms=elapsed, source="crop",
                           bytes=target.stat().st_size, window_ids=source.window_ids,
                           scale=source.scale)


_IMGLIBS: dict | None = None


def _img_libs() -> dict:
    global _IMGLIBS
    if _IMGLIBS is not None:
        return _IMGLIBS
    from .driver_macos import CGRect

    cg = ctypes.cdll.LoadLibrary(
        "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    io = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ImageIO.framework/ImageIO")
    cf = ctypes.cdll.LoadLibrary(
        "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    cg.CGImageCreateWithImageInRect.restype = ctypes.c_void_p
    cg.CGImageCreateWithImageInRect.argtypes = [ctypes.c_void_p, CGRect]
    cg.CGImageGetWidth.restype = ctypes.c_size_t
    cg.CGImageGetWidth.argtypes = [ctypes.c_void_p]
    cg.CGImageGetHeight.restype = ctypes.c_size_t
    cg.CGImageGetHeight.argtypes = [ctypes.c_void_p]
    cg.CGImageRelease.restype = None
    cg.CGImageRelease.argtypes = [ctypes.c_void_p]
    io.CGImageSourceCreateWithURL.restype = ctypes.c_void_p
    io.CGImageSourceCreateWithURL.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    io.CGImageSourceCreateImageAtIndex.restype = ctypes.c_void_p
    io.CGImageSourceCreateImageAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_size_t,
                                                   ctypes.c_void_p]
    io.CGImageDestinationCreateWithURL.restype = ctypes.c_void_p
    io.CGImageDestinationCreateWithURL.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                                   ctypes.c_size_t, ctypes.c_void_p]
    io.CGImageDestinationAddImage.restype = None
    io.CGImageDestinationAddImage.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    io.CGImageDestinationFinalize.restype = ctypes.c_bool
    io.CGImageDestinationFinalize.argtypes = [ctypes.c_void_p]
    cf.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
    cf.CFURLCreateFromFileSystemRepresentation.argtypes = [ctypes.c_void_p, ctypes.c_char_p,
                                                           ctypes.c_long, ctypes.c_bool]
    cf.CFStringCreateWithCString.restype = ctypes.c_void_p
    cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFRelease.restype = None
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    _IMGLIBS = {"cg": cg, "io": io, "cf": cf, "CGRect": CGRect}
    return _IMGLIBS


def _url(path: Path):
    libs = _img_libs()
    raw = str(path).encode("utf-8")
    return libs["cf"].CFURLCreateFromFileSystemRepresentation(None, raw, len(raw), False)


def crop_png(src: Path, dst: Path, x: int, y: int, w: int, h: int) -> None:
    """Decode `src`, crop the pixel rect, and re-encode the crop as PNG."""
    libs = _img_libs()
    cg, io, cf = libs["cg"], libs["io"], libs["cf"]
    src_url = _url(Path(src))
    image_source = io.CGImageSourceCreateWithURL(src_url, None)
    if not image_source:
        raise VisionError(f"could not open {src}")
    image = io.CGImageSourceCreateImageAtIndex(image_source, 0, None)
    cf.CFRelease(image_source)
    if not image:
        raise VisionError(f"could not decode {src}")
    rect = libs["CGRect"]()
    rect.origin.x, rect.origin.y = float(x), float(y)
    rect.size.width, rect.size.height = float(w), float(h)
    cropped = cg.CGImageCreateWithImageInRect(image, rect)
    if not cropped:
        raise VisionError(f"could not crop {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst_url = _url(Path(dst))
    uti = cf.CFStringCreateWithCString(None, b"public.png", 0x08000100)
    dest = io.CGImageDestinationCreateWithURL(dst_url, uti, 1, None)
    if not dest:
        raise VisionError(f"could not create {dst}")
    io.CGImageDestinationAddImage(dest, cropped, None)
    ok = io.CGImageDestinationFinalize(dest)
    cf.CFRelease(dest)
    cf.CFRelease(uti)
    cf.CFRelease(dst_url)
    cg.CGImageRelease(cropped)
    cg.CGImageRelease(image)
    cf.CFRelease(src_url)
    if not ok:
        raise VisionError(f"could not write {dst}")


def rgba_pixels(path: Path) -> tuple[int, int, bytes]:
    """Decode a PNG to (width, height, RGBA8 bytes) for pixel comparisons."""
    libs = _img_libs()
    cg, io, cf = libs["cg"], libs["io"], libs["cf"]
    cg.CGColorSpaceCreateDeviceRGB.restype = ctypes.c_void_p
    cg.CGBitmapContextCreate.restype = ctypes.c_void_p
    cg.CGBitmapContextCreate.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t,
                                         ctypes.c_size_t, ctypes.c_size_t, ctypes.c_void_p,
                                         ctypes.c_uint32]
    cg.CGContextDrawImage.restype = None
    cg.CGContextDrawImage.argtypes = [ctypes.c_void_p, libs["CGRect"], ctypes.c_void_p]
    src_url = _url(Path(path))
    image_source = io.CGImageSourceCreateWithURL(src_url, None)
    image = io.CGImageSourceCreateImageAtIndex(image_source, 0, None) if image_source else None
    if not image:
        raise VisionError(f"could not decode {path}")
    width, height = int(cg.CGImageGetWidth(image)), int(cg.CGImageGetHeight(image))
    buf = ctypes.create_string_buffer(width * height * 4)
    space = cg.CGColorSpaceCreateDeviceRGB()
    ctx = cg.CGBitmapContextCreate(buf, width, height, 8, width * 4, space,
                                   (4 << 12) | 1)  # RGBA8, premultiplied last, big-endian
    rect = libs["CGRect"]()
    rect.size.width, rect.size.height = float(width), float(height)
    cg.CGContextDrawImage(ctx, rect, image)
    data = bytes(buf.raw)
    cf.CFRelease(ctx)
    cf.CFRelease(space)
    cg.CGImageRelease(image)
    cf.CFRelease(image_source)
    cf.CFRelease(src_url)
    return width, height, data


def mean_abs_diff(a: Path, b: Path) -> float:
    """Mean absolute per-channel difference (0-255) between two same-size images."""
    wa, ha, pa = rgba_pixels(a)
    wb, hb, pb = rgba_pixels(b)
    if (wa, ha) != (wb, hb):
        raise VisionError(f"size mismatch: {wa}x{ha} vs {wb}x{hb}")
    if not pa:
        return 0.0
    return sum(abs(x - y) for x, y in zip(pa, pb)) / len(pa)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Capture one scoped screenshot observation")
    parser.add_argument("--scope", choices=["screen", "window", "app", "region"], default="screen")
    parser.add_argument("--window-id", type=int)
    parser.add_argument("--app")
    parser.add_argument("--rect", help="x,y,w,h in display points")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    rect = Rect(*(int(v) for v in args.rect.split(","))) if args.rect else None
    cap = ShotCapturer()
    obs = cap.capture(args.scope, rect=rect, window_id=args.window_id, app=args.app,
                      name=Path(args.out).stem if args.out else None)
    if args.out:
        Path(obs.path).replace(args.out)
        obs = ShotObservation(**{**obs.__dict__, "path": Path(args.out)})
    print(json.dumps(obs.as_dict()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
