# Vision fallback (`harness/skyfall_vision.py`)

When the policy refuses and the tree has no labelled element (a canvas app, an
image preview, a game), `VisionFallback` captures the window and asks a vision
grounder for the point, then returns that point as an `Element` so
`SkyfallLoop` still gates, acts and verifies. Vision is never asked when the
tree has labels: a labelled refusal passes through untouched.

Free route: the on-device **Gemma 4 E2B** (LiteRT-LM Core AI, litert venv,
vision backend GPU + NPU text) via `harness.skyfall.SkyfallModel.ground`,
the same engine our text policy uses. No API key, no tokens, no spend.

```python
fallback = VisionFallback(policy, target=lambda: my_window,
                          grabber=WindowGrabber(), grounder=GemmaGrounder())
loop = SkyfallLoop(query, source=..., observe=..., policy=fallback,
                   act=..., verify=...)
fallback.steps[-1].as_dict()   # capture_ms / call_ms / total_ms per step
```

`GemmaGrounder` returns the model's 0-1000 grid point mapped onto the window's
AX frame by `grid_to_point` (image pixels / shot scales, no fixed /2).
`WindowGrabber` asserts the PNG is the frame at the expected scale and refuses
a thumbnail; a real capture of a non-matching window was caught this way
(Tabbit window, frame 1512x907 pts, `screencapture -l` gave 3024x1898 px — the
window server kept a same-owner overlay attached; refused, not grounded on a
broken image).

## Extra latency per fallback step

Measured live, M1 Pro 3024x1968 display, scale 2.0, TextEdit plain-text
scratch window (673x439 pts → 1346x878 px), `screencapture -x -o -t png -l`,
on-device Gemma 4 E2B, target "the word Save", 5 repeats, screen lock held
(`results/vision-fallback.json`):

| phase | value |
| --- | --- |
| engine load (`warm`, one-off per process) | 9549 ms |
| capture (`screencapture -l`, incl. process spawn) | p50 193.2 ms (steady 174–196) |
| ground call (image encode + prefill + decode) | steady p50 1302.6 ms (1249.9–1386.5) |
| first ground call (encoder cold) | 2679.2 ms |
| **extra per step (capture + call, steady)** | **p50 ≈ 1.50 s** (1424–1574 ms) |

The runtime encodes the image inside `ground()` (`Resize image from 1346x878
to 960x624 … 2340 patches`), so encode is measured inside `call_ms` and not
split out. `VisionFallback.steps` records the same three numbers for the loop.

## Grounding on the live window

All 5 repeats returned the same grid `(y=226, x=44)` → screen point
(182, 172), window-relative (30, 99) pts = image px (60, 198) on the
"Save" line of the scratch document (checked by reading the shot:
`~/.capy/work/skyfall-vision/textedit-scratch-0.png`). Stable 5/5 and on the
word; n=1 window, so this is a sanity check, not an accuracy rate.

Prior on-device grounding numbers on the synthetic scenes (`results/skyfall-policy.json`,
phase 3, 1280x800): 3/5 within 40 px, 6.5–48 px error, 1.28–1.29 s per call.

## Tests (offline, no screen, no model)

`python3 -m unittest harness.tests.test_skyfall_vision -v` — 22 tests:
grid→point mapping (centre, corners, per-axis scale, out-of-frame refusal),
PNG header size, frame/scale check (accepts exact, refuses a 156 px thumbnail
and a half-scale image), `screencapture -l` argv, wrapper logic (choice
passthrough, labelled-tree skip, unlabelled fallback, grounder refusal and
exception, capture failure, not-ready, latency summary), `SkyfallLoop`
integration (acts at the grounded point and verifies), and `GemmaGrounder`
against a fake model.
