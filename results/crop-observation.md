# Scoped screenshot observations (crop as a first-class observation)

Thread jam_01MATH8Z1XE9PAQDG8MQH1S3GE · 2026-12-27 · module `harness/skyfall_clip.py`
(+ `skyfall_clip.swift`), `harness/skyfall_shot.py`, experiments `crop_latency.py`,
`crop_live.py`, prereg `results/crop-latency-prereg.md`.

## What shipped

- `harness/skyfall_clip.swift` — long-lived helper wrapping
  `SCScreenshotManager.captureImage(contentFilter:configuration:)`; JSON lines
  over stdin/stdout; scopes `screen`, `window` (`desktopIndependentWindow`),
  `app` (largest window), `region` (`sourceRect`); writes PNG; returns pixel
  size, display-point rect, `capture_ms` (the SCK call), `encode_ms` (PNG write).
- `harness/skyfall_clip.py` — `ClipCapturer` (one process, one round trip per
  shot, retries SCK's transient `-3811` up to 3x), `ClipShot` (a
  `ShotObservation` + helper timings), `clip_to_shot` adapter, and the wired
  crop observation path `CropVisionPolicy`:
  - tree policy first; if it picks an element, no crop, no model;
  - on refusal: crop the frontmost app's window (or the smaller AX rect of a
    label that partially matches the query) and ground with Gemma 4 E2B
    (`skyfall_vision.GemmaGrounder`); the grid answer maps back to display
    points through the crop rect and becomes a `role="point"` Element for the
    loop's act gate;
  - opt-in via `--crop-vision` (or `SKYFALL_CROP=1`), `--crop-threshold` default 200.
- `harness/skyfall_shot.py` — the same four scopes through the `screencapture`
  CLI plus an in-process CoreGraphics crop (`crop_observation`, `crop_png`,
  `rgba_pixels`, `mean_abs_diff`) used to compare "capture the region" against
  "capture full screen and crop".
- Tests: 16 new unit tests (`harness/tests/test_skyfall_clip.py`,
  `test_skyfall_shot.py`), all passing, no screen needed.

## Measured: on-demand capture latency + payload (live, phase A)

Safari window at (16, 538, 140, 155) points (a small window — see caveat),
15 trials per arm after 1 warm-up round, interleaved round-robin. Times are the
caller-visible round trip for the SCK helper (in-helper `capture_ms` + PNG
`encode_ms` + JSON) or the `screencapture` process wall time for the CLI arms.

| arm | p50 ms | p99 ms | PNG bytes p50 | image px |
| --- | ---: | ---: | ---: | ---: |
| SCK screen | 237.3 | 281.8 | 2,370,170 | 3024×1964 |
| SCK window | **100.9** | 106.3 | **21,331** | 282×312 |
| SCK app | 99.4 | 108.9 | 21,331 | 282×310 |
| SCK region | 103.6 | 114.7 | 40,595 | 280×310 |
| crop-from-screen (in-process) | 310.9 | 347.9 | 37,790 | 280×310 |
| CLI screen (`screencapture`) | 290.6 | 322.5 | 2,783,132 | 3024×1964 |
| CLI window (`-l`) | 152.1 | 189.8 | 54,353 | 280×310 |
| CLI region (`-R`) | 139.9 | 164.5 | 75,243 | 280×310 |

Reading:

- An **on-demand** ScreenCaptureKit window capture costs **~100 ms p50** (p99
  ~106–109 ms), not the 0.1–0.26 ms of a streamed frame — that earlier number
  was the per-frame cost of an already-running stream, not a capture you ask
  for. On-demand window capture is **2.3× faster than a full-screen capture**
  (237 ms p50) and the screen payload is **2.4 MB vs 21 KB** at this window size.
- Cropping out of a fresh full-screen shot is the *slowest* option (311 ms):
  the full-screen capture dominates and the CoreGraphics decode+crop+encode adds
  ~70 ms on top. Capture the narrower scope directly.
- The `screencapture` CLI costs ~50 ms more per window/region shot than the SCK
  helper (139–152 ms vs 99–104 ms) and produces larger PNGs (54–75 KB vs 21–40
  KB at the same pixel size).
- G4 (window bytes ≤ 0.5 × screen bytes) passed by a wide margin; G1/G2 held:
  window/region p50 ≈ 0.42–0.44× screen p50 (gate was ≤ 1.25×).

Caveat on the payload ratio: the target window in this pass was 140×155 points.
A 1291×877-point Safari window body from an earlier probe was 164 KB as a
window capture vs 2.4 MB region capture; the size ratio scales with the window,
the latency ratio does not (window capture was ~101–145 ms there too).

## Incidents found during the live pass (kept in the record)

- `SCScreenshotManager` returned `SCStreamErrorDomain -3811 "Failed to start
  stream due to audio/video capture failure"` for the Safari window in one
  15-trial run (14/15 window + app shots; screen/region were fine in the same
  loop). It did not reproduce in two probes on the same window once the app was
  frontmost (8/8 and 16/16 shots). `ClipCapturer.capture` now retries up to 3×,
  and failed rows are recorded per arm instead of aborting the run.
- A window that sits off-screen (`x < 0`) is in `CGWindowList` but not in
  `SCShareableContent`, so SCK returns "window not found". `crop_live.ensure_safari`
  now moves the Safari window to (80, 60) 1200×820 via System Events before
  capturing.
- The helper's own window-frame math can differ from the window server by the
  menu-bar offset. `ClipCapturer.capture` now prefers `CGWindowList` bounds as
  the display-point rect for window/app scopes — this is the rect every point
  mapping depends on.

## Live phase B and C (second pass, `results/crop-live-bc.json`)

Run 09:58:36-09:58:55 CST, Safari window moved to 1200x820 at (221, 60).

**B — T32 image-only link, two steps, agent + ScriptPlanner, status done,
7.5 s wall (3.3 s Gemma load).**

| step | by | ms | note |
| --- | --- | ---: | --- |
| click "Vision lab" | pruner (tree) | 485 | navigated to vision.html |
| click "arrow link" | vision-crop | 3214 | window crop rect (221,60,1200,820), image 2400x1640, 144,616 B, capture 137.6 ms, grounder 2425.1 ms, total 2800.6 ms |

The crop path engaged on the refusal (23 nodes, trigger `no-match`), and the
grounder answered `{"point": [22, 174]}` → display point **[430, 78]**.
**Outcome: landed, but wrong — the Details page did not appear.** The point is
18 px below the window top, i.e. in the Safari toolbar/title strip, not the
arrow image lower in the page. (The loop's own re-read said only that the
synthetic `point:'arrow link'` element is no longer in the tree, which is not
a window-navigation check.) The first attempt of this phase, on a page a
sibling left at notify.html, also cropped the wrong link with the old
single-word matcher ("lab" in "Notify Lab"); fixed — element-region match now
needs the whole query or every word — and Safari is navigated back to the lab
index in `ensure_safari`.

**C — big Finder window (scroll-lab, 41 files, 247 nodes > 200 threshold).**
The tree policy answered: pruner picked `zulu-target.txt` in **1.62 ms**
("the only candidate that matches"). By design the crop path was **not**
triggered when the tree sufficed, so this case measures the tree, not the crop.
To exercise the crop path on a big window the query has to be one the tree
cannot answer.

The Gemma grounder needs `~/.capy/work/skyfall-eval/venv-litert/bin/python`
(system python3 has no `litert_lm`). Re-run: `experiments/crop_live.py --phase bc`.
