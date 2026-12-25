# Capture layer — change-event stream, measured 2026-12-25T06:01:32Z

`ScreenCaptureKit` `SCStream` grabbing the full 3024×1964 built-in display (Apple M1 Pro, M1 Pro MacBook Pro), 32 px tiles with a sparse 64-sample luma grid per tile, threshold 12, `min_ratio = 0`, `minimumFrameInterval = 1/60` (or 1/4). Swift helper `harness/skyfall_capture.swift` + Python wrapper `harness/skyfall_capture.py`; bench `experiments/capture_bench.py`; raw numbers in `results/capture-bench.json`. The "known change" is the helper's own borderless probe window (480×320 pt, 960×640 px) flipping black↔white; reaction = probe-flip epoch time → the first overlapping change event. Display was asleep before the run and held awake with `caffeinate -u -d`; the whole pass ran under `~/.capy/locks/screen.lock`. Predictions were pre-registered in `docs/benchmarks.md` ("采集与变化检测层——预注册") before the first live frame.

## Pre-registered vs measured

| quantity | predicted | measured | verdict |
| --- | --- | --- | --- |
| capture (callback entry → pixel base address) | p50 ≤ 1.5 ms, p95 ≤ 4 ms | **p50 0.10–0.26 ms, p95 0.32–0.56 ms** | pass (3–10× under) |
| tile diff (5890 tiles, 3024×1964 BGRA) | p50 3–10 ms, p95 ≤ 15 ms | **p50 0.60–1.22 ms, p95 2.56–3.22 ms** | pass (below band) |
| reaction, 60 fps stream | p50 20–45 ms, p95 ≤ 70 ms | **p50 18.8 ms, p95 24.7 ms** (50 ms toggles); **p50 7.4 ms, p95 14.7 ms** (16 ms toggles) | pass |
| events/s, 4 Hz toggles | 4 /s, ≥ 95% hits | **3.9 /s, 31/32 flips detected** | pass |
| events/s, 50 ms toggles | ≥ 50 /s (pre-registered as written) | **19.2 /s** (20 Hz toggle ceiling) | **prediction mis-specified** — see below |
| events/s, saturated (16 ms toggles) | not pre-registered | **48.2 /s** (frame-limited; 54 fps frames delivered) | measured |
| CPU, 60 fps static | ≤ 25% of one core | **7.3%** | pass |
| CPU, 4 fps static | ≤ 5% | **1.5%** | pass |
| CPU, 4 fps + 4 Hz toggles | ≤ 8% | **2.3%** | pass |

The 50 ms-toggle row was a bad pre-registration on my part: a 50 ms toggle can produce at most 20 distinct changes per second, so the ≥ 50/s bound was impossible by construction. The saturated phase (16 ms toggles, every delivered frame different) measures the actual event-rate ceiling: 48.2 events/s at 54 fps delivered.

## Per-phase table (all measured)

| phase | frames | fps delivered | frame interval p50 / p95 | capture p50 / p95 | diff p50 / p95 | reaction p50 / p95 | events/s (probe) | flips detected | CPU |
| --- | ---: | ---: | --- | --- | --- | --- | ---: | ---: | ---: |
| `max60_idle` (5 s, 60 fps, static) | 284 | 51.7 | 17.35 / 30.94 ms | 0.26 / 0.48 ms | 0.60 / 2.96 ms | — | 0 | — | **7.3%** |
| `fps4_idle` (5 s, 4 fps, static) | 21 | 3.8 | 250.9 / 253.2 ms | 0.09 / 0.56 ms | 1.22 / 3.22 ms | — | 0 | — | **1.5%** |
| `fps4_toggle` (8 s, 4 fps, 250 ms flips) | 33 | 4.0 | 250.7 / 253.6 ms | 0.13 / 0.32 ms | 0.90 / 3.22 ms | 204.4 / 217.0 ms | 3.9 | 31/32 | 2.3% |
| `maxrate_toggle` (6 s, 60 fps, 50 ms flips) | 325 | 51.3 | 17.35 / 32.99 ms | 0.19 / 0.53 ms | 0.61 / 3.01 ms | 18.8 / 24.7 ms | 19.2 | 119/120 | 9.5% |
| `saturate_toggle` (5 s, 60 fps, 16 ms flips) | 288 | 54.0 | 17.13 / 20.76 ms | 0.24 / 0.49 ms | 0.61 / 2.56 ms | 7.4 / 14.7 ms | 48.2 | 253/312 | 13.2% |

`capture` is the in-process callback cost (callback entry to locked pixel buffer base address, zero-copy IOSurface), not including display scan-out. The display-level latency is in `reaction`: probe flip → event written, which includes the next frame delivery plus capture + diff + emit. The 4 fps reaction (204 ms) is one frame period (250 ms) minus the constant phase offset between the two 250 ms clocks; it is the right number for a 4 fps consumer, and the 60 fps stream is the one to use when reaction matters.

Effective rate: `minimumFrameInterval = 1/60` delivered **51.3–54.0 fps** on this display state (frame interval p50 17.2–17.4 ms, p95 21–33 ms), not 60. 4 fps delivered 3.8–4.0 fps with a 250.9 ms p50 interval.

## Idle-screen noise (why `min_ratio = 0` is not the right default downstream)

Both idle phases produced 11–15 `min_ratio = 0` events over 5 s on an "idle" screen, all one-tile blips: the menu-bar clock tiles (`[1856–1952, 32–64]`) and a fixed 32×32 tile at `[960, 1664]` (a blinking caret/indicator in another app). The probe rectangle had zero events during idle. This is the change layer reporting true pixel changes; a decision layer should debounce by `min_ratio >= 0.02` (the existing `TileDiffSampler` default) or ignore single-tile events.

## Infrastructure note

When the display had been asleep, the SCStream start occasionally returned `SCStreamErrorDomain Code=-3801` ("The user declined TCCs…") or "no display". One retry after `caffeinate -u -t 2` fixed it every time; the final run had one such retry (`attempts: 2` on `fps4_toggle`) and is recorded in the JSON. The latchless fix is in `experiments/capture_bench.py` (up to 3 attempts); `harness/skyfall_capture.py` surfaces the error as `CaptureError`.

## How to run

```bash
# live pass (awake display, screen lock held for the live part only)
caffeinate -u -d -t 150 lockf -t 600 -k ~/.capy/locks/screen.lock \
    python3 experiments/capture_bench.py

# one stream, events only
python3 -m harness.skyfall_capture --fps 60 --max-seconds 10

# tests (fake helper, no ScreenCaptureKit)
python3 -m unittest harness.tests.test_skyfall_capture -v
```
