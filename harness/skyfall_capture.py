"""Change-event capture: ScreenCaptureKit frames -> timestamped region events.

The Swift helper (`skyfall_capture.swift`) owns the SCStream, the 32 px tile
luma diff and the timestamps; this module compiles it once, spawns it, and
turns its JSONL into `ChangeEvent` records.  Consumers get one event per real
screen change instead of polling a tree.

    with CaptureStream(fps=60) as stream:
        for event in stream.events():
            print(event.t_wall, event.bbox, event.changed_tiles)

Every helper run emits:
  * `ready`  - display size, tile grid, probe rect (if any)
  * `f`      - one per frame, with capture_ms / diff_ms / PTS latency
  * `event`  - one per screen change, timestamped in epoch seconds
  * `probe`  - only with probe_ms > 0: the helper's own toggle window flips
  * `stats`  - frames, events, wall, user/sys CPU seconds
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

HERE = Path(__file__).resolve().parent
SWIFT_SRC = HERE / "skyfall_capture.swift"
BUILD_DIR = Path(os.environ.get("SKYFALL_CAPTURE_DIR", Path.home() / ".capy" / "work" / "skyfall-capture"))
BINARY = BUILD_DIR / "bin" / "skyfall-capture"


class CaptureError(RuntimeError):
    """The helper could not start or reported an error."""


def ensure_helper(rebuild: bool = False) -> Path:
    """Compile the Swift helper if it is missing or older than its source."""
    if BINARY.exists() and not rebuild and BINARY.stat().st_mtime >= SWIFT_SRC.stat().st_mtime:
        return BINARY
    BINARY.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "swiftc", "-O", "-swift-version", "5", "-o", str(BINARY), str(SWIFT_SRC),
        "-framework", "ScreenCaptureKit", "-framework", "CoreMedia",
        "-framework", "CoreGraphics", "-framework", "AppKit",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise CaptureError(f"swiftc failed:\n{res.stderr[-2000:]}")
    return BINARY


@dataclass
class ChangeEvent:
    seq: int
    event: int
    t_wall: float
    changed_tiles: int
    total_tiles: int
    ratio: float
    bbox: tuple[int, int, int, int] | None
    capture_ms: float
    diff_ms: float
    since_pts_ms: float
    raw: dict = field(default_factory=dict, repr=False)


@dataclass
class ProbeFlip:
    flip: int
    on: bool
    t_wall: float


def _event_from(msg: dict, total_tiles: int) -> ChangeEvent:
    bbox = msg.get("bbox")
    return ChangeEvent(
        seq=int(msg.get("seq", 0)),
        event=int(msg.get("event", 0)),
        t_wall=float(msg.get("t_wall", 0.0)),
        changed_tiles=int(msg.get("changed_tiles", 0)),
        total_tiles=int(msg.get("total_tiles", total_tiles)),
        ratio=float(msg.get("ratio", 0.0)),
        bbox=tuple(bbox) if bbox else None,
        capture_ms=float(msg.get("capture_ms", 0.0)),
        diff_ms=float(msg.get("diff_ms", 0.0)),
        since_pts_ms=float(msg.get("since_pts_ms", 0.0)),
        raw=msg,
    )


class CaptureStream:
    """A running helper process exposed as a stream of messages."""

    def __init__(self, *, fps: float = 60.0, tile: int = 32, threshold: int = 12,
                 min_ratio: float = 0.0, probe_ms: int = 0, probe_size: tuple[int, int] = (480, 320),
                 max_seconds: float = 0.0, window: str | None = None,
                 region: tuple[int, int, int, int] | None = None,
                 frames_log: bool = True, command: list[str] | None = None,
                 rebuild: bool = False):
        self.options = dict(fps=fps, tile=tile, threshold=threshold, min_ratio=min_ratio,
                            probe_ms=probe_ms, probe_size=probe_size, max_seconds=max_seconds,
                            window=window, region=region, frames_log=frames_log)
        self.command = command or self._command(rebuild)
        self.proc: subprocess.Popen | None = None
        self.ready: dict = {}
        self.stats: dict = {}
        self.error: str | None = None
        self._messages = 0

    def _command(self, rebuild: bool) -> list[str]:
        cmd = [str(ensure_helper(rebuild)), "--fps", str(self.options["fps"]),
               "--tile", str(self.options["tile"]), "--threshold", str(self.options["threshold"]),
               "--min-ratio", str(self.options["min_ratio"])]
        if self.options["probe_ms"]:
            cmd += ["--probe-ms", str(int(self.options["probe_ms"])),
                    "--probe-w", str(int(self.options["probe_size"][0])),
                    "--probe-h", str(int(self.options["probe_size"][1]))]
        if self.options["max_seconds"]:
            cmd += ["--max-seconds", str(self.options["max_seconds"])]
        if self.options["window"]:
            cmd += ["--window", self.options["window"]]
        if self.options["region"]:
            cmd += ["--region", ",".join(str(int(v)) for v in self.options["region"])]
        if not self.options["frames_log"]:
            cmd += ["--no-frames"]
        return cmd

    def start(self) -> "CaptureStream":
        self.proc = subprocess.Popen(self.command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, bufsize=1)
        return self

    def messages(self) -> Iterator[dict]:
        if self.proc is None:
            self.start()
        assert self.proc is not None and self.proc.stdout is not None
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            self._messages += 1
            kind = msg.get("type")
            if kind == "ready":
                self.ready = msg
            elif kind == "stats":
                self.stats = msg
            elif kind == "error":
                self.error = str(msg.get("message", "unknown error"))
                raise CaptureError(self.error)
            yield msg

    def events(self) -> Iterator[ChangeEvent]:
        for msg in self.messages():
            if msg.get("type") == "event":
                yield _event_from(msg, int(self.ready.get("total_tiles", 0)))

    def probes(self) -> Iterator[ProbeFlip]:
        for msg in self.messages():
            if msg.get("type") == "probe":
                yield ProbeFlip(int(msg["flip"]), bool(msg["on"]), float(msg["t_wall"]))

    def close(self, timeout: float = 5.0) -> None:
        proc = self.proc
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=timeout)
            except (subprocess.TimeoutExpired, ProcessLookupError):
                proc.kill()
                proc.wait(timeout=timeout)
        if proc.stderr is not None and proc.returncode not in (0, None):
            err = proc.stderr.read().strip()
            if err:
                sys.stderr.write(err[-1000:] + "\n")
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
        self.proc = None

    def __enter__(self) -> "CaptureStream":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def capture_events(*, seconds: float = 5.0, **options) -> tuple[dict, list[ChangeEvent], dict]:
    """Run the stream for `seconds` and return (ready, events, stats)."""
    options.setdefault("max_seconds", seconds)
    events: list[ChangeEvent] = []
    with CaptureStream(**options) as stream:
        for msg in stream.messages():
            if msg.get("type") == "event":
                events.append(_event_from(msg, int(stream.ready.get("total_tiles", 0))))
        stats = dict(stream.stats)
        if not stats and stream.proc is not None:
            stream.close()
        return dict(stream.ready), events, stats


def _parse_region(text: str) -> tuple[int, int, int, int]:
    parts = [int(v) for v in text.split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("region must be x,y,w,h")
    return parts[0], parts[1], parts[2], parts[3]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Emit a timestamped event for each screen change.")
    ap.add_argument("--fps", type=float, default=60.0)
    ap.add_argument("--tile", type=int, default=32)
    ap.add_argument("--threshold", type=int, default=12)
    ap.add_argument("--min-ratio", type=float, default=0.0)
    ap.add_argument("--region", type=_parse_region, default=None, help="x,y,w,h in display pixels")
    ap.add_argument("--window", default=None, help="capture one window by title substring")
    ap.add_argument("--probe-ms", type=int, default=0, help="toggle a probe window every N ms")
    ap.add_argument("--max-seconds", type=float, default=0.0)
    ap.add_argument("--no-frames", action="store_true")
    args = ap.parse_args(argv)

    try:
        with CaptureStream(fps=args.fps, tile=args.tile, threshold=args.threshold,
                           min_ratio=args.min_ratio, probe_ms=args.probe_ms,
                           max_seconds=args.max_seconds, window=args.window,
                           region=args.region, frames_log=not args.no_frames) as stream:
            for msg in stream.messages():
                kind = msg.get("type")
                if kind == "event":
                    print(json.dumps(msg), flush=True)
                elif kind == "ready":
                    sys.stderr.write(f"ready {msg['display_w']}x{msg['display_h']} "
                                     f"{msg['cols']}x{msg['rows']} tiles\n")
            if stream.stats:
                sys.stderr.write(f"stats {json.dumps(stream.stats)}\n")
        return 0
    except CaptureError as exc:
        sys.stderr.write(f"capture error: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
