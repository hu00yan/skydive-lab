#!/usr/bin/env python3
"""Measure the bound-window visible clip on the real T30 scroll-lab window.

Opens the 41-file, 748x300 list-view Finder window (the same fixture T30
uses) and reads its bound AX tree twice: the shipped clipped read
(`driver.elements`, screen-clipped) and the pre-fix unclipped walk
(`flatten(..., screen=None)`) over the very same root. Prints counts and
timings; writes results/clip-measure.json.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HERE = ROOT / "results" / "skyfall-live-eval"


def main() -> int:
    sys.path.insert(0, str(HERE))
    import run_live_eval as runner
    from harness.driver_macos import MacDriver, flatten

    spec = json.loads((HERE / "tasks36.json").read_text(encoding="utf-8"))["setup"]
    runner.prepare_task_state(spec, "finder-scroll")

    driver = MacDriver(allow_foreground=False, probe_capture=False)
    window = "scroll-lab"
    screen = driver.display.size()
    clipped_ms, full_ms = [], []
    clipped_n = full_n = None
    for attempt in range(3):
        t0 = time.perf_counter()
        clipped = driver.elements(app="Finder", window=window)
        clipped_ms.append(round((time.perf_counter() - t0) * 1000.0, 1))
        clipped_n = len(clipped)
        el, pid = driver._app_element("Finder")
        roots = driver._window_roots(el, window, pid) or [el]
        roots = driver._bound_roots(roots, window, "Finder", pid)
        t1 = time.perf_counter()
        full = flatten(driver.ax, roots, app_name="Finder", depth=8, limit=400,
                       screen=None)
        full_ms.append(round((time.perf_counter() - t1) * 1000.0, 1))
        full_n = len(full)
    report = {
        "window": window,
        "screen": list(screen),
        "clipped_elements": clipped_n,
        "unclipped_elements": full_n,
        "clipped_ms": clipped_ms,
        "unclipped_ms": full_ms,
        "clipped_median_ms": round(statistics.median(clipped_ms), 1),
        "unclipped_median_ms": round(statistics.median(full_ms), 1),
        "clipped_labels": [e.label for e in clipped],
        "unclipped_has_zulu": any(e.label == "zulu-target.txt" for e in full),
        "clipped_has_zulu": any(e.label == "zulu-target.txt" for e in clipped),
    }
    out = ROOT / "results" / "clip-measure.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "clipped_labels"},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
