"""Ground the saved T32 crops with an HTTP vision grounder (Magpie gateway).

Two sets, no screen needed:

  1. the five saved image-link crops (~/.capy/work/skyfall-vision/link-vision-*.png,
     160x92 px each = the 80x46 pt link at 2x; one is a 1x1 error shot)
  2. the T32 window crop from the live pass (/tmp/skyfall-crop-live/clip/crop-1.png,
     2400x1640 px covering (221, 60, 1200, 820)); the GO link's AX rect on that
     page is (229, 190, 80, 46), so the hit test is the display point landing
     inside that rect.

    python3 experiments/vision_grounder_probe.py --model <model-id> --repeats 3
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.skyfall_grounder_http import DeepSeekGrounder, parse_point
from harness.skyfall_vision import Shot, WindowTarget, png_size

LINK_DIR = Path.home() / ".capy" / "work" / "skyfall-vision"
T32_CROP = Path("/tmp/skyfall-crop-live/clip/crop-1.png")
GO_RECT = (229, 190, 80, 46)                 # AX rect of the image-only link (display points)
T32_RECT = (221, 60, 1200, 820)              # window rect the crop covers


def shot_for(path: Path, rect: tuple[int, int, int, int]) -> Shot:
    width, height = png_size(path)
    return Shot(path=path, target=WindowTarget(window_id=0, frame=rect, scale=width / max(rect[2], 1)),
                width=width, height=height, capture_ms=0.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", default="opencode-zen-free/deepseek-v4.1-flash-free")
    parser.add_argument("--query", default="arrow link")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--out", default=str(ROOT / "results" / "vision-grounder-probe.json"))
    parser.add_argument("--skip-links", action="store_true")
    args = parser.parse_args(argv)

    grounder = DeepSeekGrounder(model=args.model)
    report: dict = {"model": args.model, "query": args.query, "sets": {}}

    if not args.skip_links:
        rows = []
        for i in range(1, 6):
            path = LINK_DIR / f"link-vision-{i}.png"
            if not path.exists():
                continue
            shot = shot_for(path, GO_RECT)
            row = {"file": path.name, "size": [shot.width, shot.height]}
            if shot.width < 10:
                row["skipped"] = "1x1 placeholder"
                rows.append(row)
                continue
            for attempt in range(args.repeats):
                r = grounder.ground(shot, args.query)
                row.setdefault("calls", []).append(
                    {"grid": list(r.grid) if r.grid else None,
                     "point": list(r.point) if r.point else None,
                     "call_ms": round(r.call_ms, 1), "error": r.error, "raw": r.raw[:160]})
            ok = any(c["point"] for c in row["calls"])
            row["hit"] = ok
            rows.append(row)
            print(json.dumps({"set": "links", **row}), flush=True)
        report["sets"]["links"] = rows

    if T32_CROP.exists():
        shot = shot_for(T32_CROP, T32_RECT)
        row = {"file": str(T32_CROP), "size": [shot.width, shot.height], "calls": []}
        for _ in range(args.repeats):
            r = grounder.ground(shot, args.query)
            point = r.point
            inside = bool(point and GO_RECT[0] <= point[0] <= GO_RECT[0] + GO_RECT[2]
                          and GO_RECT[1] <= point[1] <= GO_RECT[1] + GO_RECT[3])
            row["calls"].append({"grid": list(r.grid) if r.grid else None,
                                 "point": list(point) if point else None,
                                 "call_ms": round(r.call_ms, 1), "error": r.error,
                                 "raw": r.raw[:160], "inside_go_rect": inside})
            print(json.dumps({"set": "t32", **row["calls"][-1]}), flush=True)
        row["hit"] = any(c["inside_go_rect"] for c in row["calls"])
        report["sets"]["t32"] = row

    calls = [c for s in report["sets"].values() for row in (s if isinstance(s, list) else [s])
             for c in row.get("calls", [])]
    if calls:
        report["latency_ms"] = {"median": round(statistics.median(c["call_ms"] for c in calls), 1),
                                "min": min(c["call_ms"] for c in calls),
                                "max": max(c["call_ms"] for c in calls)}
    report["at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    Path(args.out).write_text(json.dumps(report, indent=1))
    print(json.dumps({"out": args.out, "latency_ms": report.get("latency_ms")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
