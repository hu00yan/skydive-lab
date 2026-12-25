"""Capture-layer bench: latency, event rate, and CPU of the change-event stream.

Four phases, each a fresh helper process:
  max60      - 60 fps, static screen: capture/diff latency, idle CPU
  fps4_idle  - 4 fps, static screen: idle CPU at the low rate
  fps4_toggle- 4 fps, probe window flips every 250 ms: reaction + CPU
  maxrate    - 60 fps, probe window flips every 40 ms: reaction + events/sec

Reaction latency is the probe flip epoch time to the change event epoch time
for the first event whose bbox overlaps the probe rectangle.  Everything is
measured, nothing modelled.  Run on a Mac with Screen Recording permission and
an awake display, inside the screen lock:

    caffeinate -u -d lockf -t 600 -k ~/.capy/locks/screen.lock \
        python3 experiments/capture_bench.py
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.skyfall_capture import CaptureError, CaptureStream, _event_from  # noqa: E402


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    idx = min(len(s) - 1, max(0, round(q * (len(s) - 1))))
    return s[idx]


def summary(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "p50": None, "p95": None, "min": None, "max": None, "mean": None}
    return {"n": len(values), "p50": pct(values, 0.5), "p95": pct(values, 0.95),
            "min": min(values), "max": max(values), "mean": statistics.fmean(values)}


def overlaps(bbox, rect) -> bool:
    if not bbox or not rect:
        return False
    x0, y0, x1, y1 = bbox
    rx, ry, rw, rh = rect
    return not (x1 <= rx or x0 >= rx + rw or y1 <= ry or y0 >= ry + rh)


def _run_once(seconds: float, options: dict):
    frames: list[dict] = []
    events = []
    probes = []
    stream = CaptureStream(max_seconds=seconds, **options)
    with stream:
        for msg in stream.messages():
            kind = msg.get("type")
            if kind == "f":
                frames.append(msg)
            elif kind == "event":
                events.append(_event_from(msg, int(stream.ready.get("total_tiles", 0))))
            elif kind == "probe":
                probes.append(msg)
    return frames, events, probes, dict(stream.ready), dict(stream.stats)


def run_phase(name: str, seconds: float, **options) -> dict:
    attempts = 0
    while True:
        attempts += 1
        try:
            frames, events, probes, ready, stats = _run_once(seconds, options)
            break
        except CaptureError as exc:
            if attempts >= 3:
                raise
            sys.stderr.write(f"helper start failed ({exc}); waking display and retrying\n")
            subprocess.run(["caffeinate", "-u", "-t", "2"])
            time.sleep(1.5)
    probe_rect = ready.get("probe_rect") or None
    if probe_rect and len(probe_rect) != 4:
        probe_rect = None

    probe_events = [e for e in events if overlaps(e.bbox, probe_rect)] if probe_rect else []
    reactions: list[float] = []
    detected = 0
    if probes:
        horizon = (probes[1]["t_wall"] - probes[0]["t_wall"]) if len(probes) > 1 else 0.3
        for i, p in enumerate(probes):
            t0 = p["t_wall"]
            t1 = probes[i + 1]["t_wall"] if i + 1 < len(probes) else t0 + horizon
            cand = [e for e in probe_events if t0 <= e.t_wall < min(t1, t0 + max(horizon, 0.3))]
            if cand:
                detected += 1
                reactions.append((min(c.t_wall for c in cand) - t0) * 1000.0)

    complete = [f for f in frames if not f.get("idle") and "t" in f]
    intervals = [(b["t"] - a["t"]) * 1000.0 for a, b in zip(complete, complete[1:])]

    span = (stats.get("wall_s") or 0.0)
    out = {
        "phase": name,
        "seconds": seconds,
        "attempts": attempts,
        "options": {k: v for k, v in options.items()},
        "ready": {k: ready.get(k) for k in ("display_w", "display_h", "fps", "tile", "threshold",
                                            "min_ratio", "cols", "rows", "total_tiles",
                                            "region", "probe_rect")},
        "frames": stats.get("frames"),
        "frames_complete": len(complete),
        "fps_effective": stats.get("fps_effective"),
        "capture_ms": summary([f["capture_ms"] for f in complete]),
        "diff_ms": summary([f["diff_ms"] for f in complete]),
        "frame_interval_ms": summary(intervals),
        "events_total": len(events),
        "events_probe": len(probe_events),
        "events_per_s": (len(events) / span) if span > 0 else None,
        "events_probe_per_s": (len(probe_events) / span) if span > 0 else None,
        "probes": len(probes),
        "probes_detected": detected,
        "reaction_ms": summary(reactions),
        "event_log": [{"t": round(e.t_wall, 3), "bbox": list(e.bbox) if e.bbox else None,
                       "tiles": e.changed_tiles} for e in events],
        "cpu_pct": stats.get("cpu_pct"),
        "cpu_s": stats.get("cpu_s"),
        "wall_s": span,
    }
    return out


PHASES = [
    ("max60_idle", 5.0, dict(fps=60)),
    ("fps4_idle", 5.0, dict(fps=4)),
    ("fps4_toggle", 8.0, dict(fps=4, probe_ms=250)),
    ("maxrate_toggle", 6.0, dict(fps=60, probe_ms=50)),
    ("saturate_toggle", 5.0, dict(fps=60, probe_ms=16)),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "results" / "capture-bench.json"))
    ap.add_argument("--scale", type=float, default=1.0, help="scale phase durations")
    ap.add_argument("--only", default="", help="comma separated phase names")
    args = ap.parse_args(argv)

    wanted = [n for n in args.only.split(",") if n]
    results = []
    for name, seconds, opts in PHASES:
        if wanted and name not in wanted:
            continue
        secs = seconds * args.scale
        res = run_phase(name, secs, **opts)
        results.append(res)
        print(f"{name:16s} frames={res['frames']:4d} fps={res['fps_effective'] or 0:5.1f} "
              f"capture={res['capture_ms']['p50'] or 0:5.2f}ms diff={res['diff_ms']['p50'] or 0:5.2f}ms "
              f"events={res['events_total']:3d} (probe {res['events_probe']:3d}) "
              f"reaction_p50={res['reaction_ms']['p50'] or 0:5.1f}ms "
              f"cpu={res['cpu_pct'] or 0:5.1f}%", flush=True)

    now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    out = {"measured_at_utc": now.isoformat(timespec="seconds"),
           "machine": "M1 Pro MacBook Pro (Apple M1 Pro, 3024x1964 built-in)",
           "phases": results}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, indent=1))
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
