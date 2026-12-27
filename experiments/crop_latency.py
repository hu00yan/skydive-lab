"""Latency + payload comparison of scoped screenshot observations.

Arms, interleaved round-robin so drift hits every arm equally:

  screen   `screencapture` of the whole main display
  window   `screencapture -o -l <window_id>` of the app's largest window
  region   `screencapture -R` of the same window's rect (a region, not an id)
  app      `screencapture -R` of the union of the app's on-screen windows
  crop     in-process CoreGraphics crop of a just-taken screen shot
  screen+crop  the screen capture plus that crop (the end-to-end crop path)

One warm-up round is discarded. Raw per-trial milliseconds are printed and
saved so the summary can be recomputed from the samples.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness.skyfall_shot import (Rect, ShotCapturer, crop_observation,
                                  mean_abs_diff, screen_rect, window_rect)
from harness.skyfall_vision import cg_windows

ARMS = ("screen", "window", "region", "app", "crop", "screen+crop")


def pick_window(app: str) -> tuple[int, Rect]:
    wins = [w for w in cg_windows()
            if w["layer"] == 0 and (w["owner"] or "").lower() == app.lower()
            and w["bounds"][2] > 0 and w["bounds"][3] > 0]
    if not wins:
        raise SystemExit(f"no on-screen window for {app!r}")
    best = max(wins, key=lambda w: w["bounds"][2] * w["bounds"][3])
    return int(best["id"]), Rect(*best["bounds"])


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", default="TextEdit")
    parser.add_argument("--window-id", type=int)
    parser.add_argument("--rect", help="x,y,w,h override for the region/crop arms")
    parser.add_argument("--trials", type=int, default=15)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--out", default="results/crop-latency.json")
    parser.add_argument("--work-dir", default="/tmp/skyfall-crop-latency")
    args = parser.parse_args(argv)

    wid = args.window_id or pick_window(args.app)[0]
    area, scale = screen_rect()
    target = Rect(*(int(v) for v in args.rect.split(","))) if args.rect else \
        window_rect(wid).clamp(area)
    cap = ShotCapturer(Path(args.work_dir))
    samples: dict[str, list[dict]] = {arm: [] for arm in ARMS}

    def one(arm: str, index: int) -> dict:
        if arm == "screen":
            obs = cap.capture("screen", name=f"screen-{index}")
            return {"ms": obs.capture_ms, "bytes": obs.bytes, "size": [obs.width, obs.height]}
        if arm == "window":
            obs = cap.capture("window", window_id=wid, name=f"window-{index}")
            return {"ms": obs.capture_ms, "bytes": obs.bytes, "size": [obs.width, obs.height]}
        if arm == "region":
            obs = cap.capture("region", rect=target, name=f"region-{index}")
            return {"ms": obs.capture_ms, "bytes": obs.bytes, "size": [obs.width, obs.height]}
        if arm == "app":
            obs = cap.capture("app", app=args.app, name=f"app-{index}")
            return {"ms": obs.capture_ms, "bytes": obs.bytes, "size": [obs.width, obs.height]}
        if arm == "crop":
            full = cap.capture("screen", name=f"crop-src-{index}")
            crop = crop_observation(full, target, path=Path(args.work_dir) / f"crop-{index}.png")
            return {"ms": crop.capture_ms, "bytes": crop.bytes, "size": [crop.width, crop.height]}
        full = cap.capture("screen", name=f"sc-{index}")
        crop = crop_observation(full, target, path=Path(args.work_dir) / f"sc-crop-{index}.png")
        return {"ms": full.capture_ms + crop.capture_ms, "bytes": crop.bytes,
                "size": [crop.width, crop.height]}

    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    for i in range(args.warmup):
        for arm in ARMS:
            one(arm, -1 - i)
    for i in range(args.trials):
        for arm in ARMS:
            row = one(arm, i)
            row["i"] = i
            samples[arm].append(row)
            print(json.dumps({"arm": arm, **row}), flush=True)

    summary = {}
    for arm in ARMS:
        rows = samples[arm]
        ms = [r["ms"] for r in rows]
        summary[arm] = {
            "trials": len(rows),
            "p50_ms": pct(ms, 0.5), "p95_ms": pct(ms, 0.95), "min_ms": round(min(ms), 2),
            "max_ms": round(max(ms), 2), "mean_ms": round(statistics.mean(ms), 2),
            "bytes_p50": int(statistics.median(r["bytes"] for r in rows)),
            "size": rows[0]["size"],
        }
    screen_bytes = summary["screen"]["bytes_p50"]
    for arm in ARMS:
        summary[arm]["bytes_vs_screen"] = round(summary[arm]["bytes_p50"] / max(screen_bytes, 1), 4)

    # correctness: the cropped screen shot and the direct region capture are
    # the same picture (a fixed scene; mean abs diff should be ~0, not exact
    # because the two paths can encode slightly different colour spaces)
    full = cap.capture("screen", name="verify-screen")
    region = cap.capture("region", rect=target, name="verify-region")
    crop = crop_observation(full, target, path=Path(args.work_dir) / "verify-crop.png")
    verify = {"crop_vs_region_mad": round(mean_abs_diff(crop.path, region.path), 3),
              "crop_size": [crop.width, crop.height], "region_size": [region.width, region.height]}

    report = {
        "verify": verify,
        "app": args.app, "window_id": wid, "target_rect": list(target.as_tuple()),
        "display_points": list(area.as_tuple()), "scale": scale,
        "started": started, "arms": list(ARMS), "warmup": args.warmup,
        "trials": args.trials, "summary": summary, "samples": samples,
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(report, indent=1))
    print(json.dumps({"summary": summary}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
