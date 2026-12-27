# Pre-registration: scoped screenshot observation latency + payload (crop comparison)

Thread jam_01MATH8Z1XE9PAQDG8MQH1S3GE · 2026-12-27 · module `harness/skyfall_shot.py`,
experiment `experiments/crop_latency.py`.

## Question

Does taking a screenshot at a narrower scope (window / app / region) beat a
full-screen capture that is then cropped, in latency and PNG payload, for the
first-class observation path?

## Arms (interleaved round-robin, one warm-up round discarded)

| arm | what it measures |
| --- | --- |
| `screen` | `screencapture -x` whole main display |
| `window` | `screencapture -x -o -l <window_id>` of the app's largest window |
| `region` | `screencapture -x -R x,y,w,h` of that same window's rect |
| `app` | `screencapture -x -R` of the union of the app's on-screen windows |
| `crop` | in-process CoreGraphics crop of a freshly taken screen shot (crop only) |
| `screen+crop` | screen capture plus that in-process crop |

Scene: one plain-text scratch document in TextEdit, window on the main display.
Target rect = that window's CG bounds. N = 15 trials per arm after a 3-trial
smoke (`--trials 3`) printing raw samples; scale to 15 only if the smoke shows
no failed sample (every arm returns a PNG with the expected pixel size).

## Pass/fail gates (fixed before the run)

- G1 region direct: `region` p50 <= 1.25 x `screen` p50.
- G2 window direct: `window` p50 <= 1.25 x `screen` p50.
- G3 crop is cheap: `crop` p50 <= 60 ms.
- G4 payload: `window` or `region` bytes p50 <= 0.50 x `screen` bytes p50.

Decision rule:
- G1+G2 pass -> scoped `screencapture` is the default observation for window/app/region.
- G1 or G2 fail -> fall back to `screen+crop` for that scope (and report which).
- G3 fail -> cropping from a screen shot is not cheap even without re-capture.
- G4 is the payload claim; report measured ratio either way.

Everything is measured on a real Mac live screen; the numbers are reported as
measured (no derived cells).


## Live crop-observation pass (ScreenCaptureKit helper, `experiments/crop_live.py`)

Same pre-registration rule applies to the wired path (`harness/skyfall_clip.py`,
`CropVisionPolicy`, opt-in via `--crop-vision` / `SKYFALL_CROP=1`):

- A. Latency + payload on the Safari window, 15 trials per arm after 1 warm-up
  round: SCK `screen`, `window`, `app`, `region`, `crop` (in-process crop of a
  screen shot); plus `screencapture` CLI screen/window/region at 7 trials.
  Gate for the "crop is worth it" claim: window round trip p50 <= 1.25 x screen
  p50 and window bytes p50 <= 0.5 x screen bytes p50.
- B. T32 image-only link (Safari vision-lab page, click Vision lab -> click
  "arrow link"): success iff the Details page heading appears in the Safari AX
  tree afterwards; report per-step capture/ground/total ms and crop vs screen
  bytes. Gate: 1/1 success.
- C. Big Finder window (scroll-lab, 41 files): record tree nodes; the tree-only
  policy's answer for "zulu-target.txt"; the crop+Gemma answer, and whether the
  grounded point lies inside that item's AX rect (when the item is in the tree).
  Gate: crop path returns a point (landed) with total <= 3 s.
