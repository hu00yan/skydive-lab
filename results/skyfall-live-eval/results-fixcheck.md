# Fix-check pass: T25 + T32 + clip + image-link grounding (skydive-lab, 2026-12-27)

Measured after the three hard-suite fixes landed on main (`541fa11`), each run
under the capyres `screen` lease with the Mac handed over by the owner
(`--owner-away`), one run at a time, lease released between runs. Gates were
pre-registered in `prereg-fixcheck.md` before the first run.

## Outcome vs. gate

| # | gate | measured | verdict |
| --- | --- | --- | --- |
| G1 | T25 `done`, 6/6, 0 Escape | **done, 6/6**, 0 Escape; first click on `Don’t Allow` left the tree unchanged and the **351 ms settle retry** verified the card gone (`click retried after a 351 ms settle wait`), step 1412 ms | **PASS** (after two setup-attributable attempts, below) |
| G2 | T32 `done`, 3/3, by=vision, 1 local call | **done, 3/3**; link named `go.svg` from its image `src`; **by=pruner, 0 calls** — the vision grounder declined (see G4) and the unique-image-only-link rule chose it | **PASS on task**, vision part **not** the path |
| G3 | clipped read <= 1.0 s and <= 120 elements vs 262 / 2.1–2.6 s | **88 elements, 119.9 ms median** (147.1 / 116.3 / 119.9) vs **247 elements, 1629.5 ms** unclipped (1608.5 / 1629.5 / 1699.2) on the same scroll-lab root; `zulu-target.txt` (below the fold) absent from the clipped tree | **PASS** |
| G4 | image-only grounding 5/5 landed, p50 call <= 2 s | **0/5 landed** — the local Gemma grounder answered "I cannot see an arrow link in the image you provided" on all five crops (`link-vision-1..5.png` are the 160x92 crop of the `GO` box); capture p50 157.9 ms, call p50 2118.9 ms, total p50 2273.3 ms | **FAIL** |

## Runs (all under the lease, in order)

1. **`tasks-fixcheck.json`** (T25 on `127.0.0.1:8792`, T32) — `runs-fixcheck/`,
   `summary-fixcheck.json`: T32 **done 3/3** (16.68 s wall, the 14.16 s
   `decide_ms` is the Gemma engine load + the declined vision call); T25
   **failed at step 1** (`key cmd+l failed: tree unchanged after key`, 1/6) —
   a key-verify settle race seen when Safari's window had just been created
   (a 250 ms delay diagnostic read the expected `smart search field focused`
   change). This is the same class as the click settle problem, so `_run_key`
   got the settle re-read too (`239d774`).
2. **`tasks-t25.json`** (T25 on `127.0.0.1:8792`) — `runs-t25/`: 5/6; the
   permission card **did not appear** ("result: denied" immediately) because
   Safari remembers the decision per host — the earlier pass on 8791 had
   already answered `127.0.0.1`. Not a fix failure; the fresh-origin
   precondition was broken.
3. **`tasks-t25b.json`** (T25 on fresh host **`localhost:8794`**) —
   `runs-t25b/`, `summary-t25b.json`: **done 6/6**, 5.12 s wall, p50 719.4 ms,
   0 model calls, 0 replans, 0 stale clicks, `restore_failures: []`. Log line:
   `step 5 click verified: tree re-read: button:'Don’t Allow' is gone after the
   action (confidence 0.90); click retried after a 351 ms settle wait`.
4. **`experiments/clip_probe.py`** (scroll-lab 41-file 748x300 list view,
   screen 1512x982) — `results/clip-measure.json`.
5. **`experiments/link_vision_probe.py`** (vision.html, 5 repeats) —
   `results/link-vision-measure.json`.

## What the numbers say

- The visible clip is a **13.6x** cut on the same tree (1629.5 -> 119.9 ms,
  247 -> 88 elements); the old 2.1–2.6 s T30 observe times should drop to
  ~0.1–0.2 s per read. Below-fold rows are excluded by design.
- The permission-card fix works and was **used**: the click on `Don’t Allow`
  raced the settling card; without the settle retry that was the original
  failure. No Escape was sent.
- The image-only link fix works deterministically: `flatten` names the link
  `go.svg` from its image `src` and marks it `image_only`, and the
  unique-image-only-link rule picks it with 0 model calls.
- The **vision grounding on the element crop does not work for T32**: the
  image is a green `GO` box, not an arrow, so the query "arrow link" has no
  visual anchor. The on-device model correctly refuses (0/5, 2.1 s/call). A
  vision-needed label only works when the task text describes what the image
  actually shows (or the crop is the window with context).

## Residual issues

- T25 must use a fresh **host** (e.g. `localhost:<port>` or `127.0.0.2`), not
  just a fresh port: Safari's notification permission is remembered per host
  for `127.0.0.1`.
- The T32 query "arrow link" does not describe `go.svg` (a `GO` box). Either
  add `alt="arrow"`/`aria-label` to the fixture or rename the task query to
  what the image shows; as written, T32 is only passable by the elimination
  rule.
- `IncrementalObserver` (`SKYFALL_INCREMENTAL=1`) does not clip yet; default
  is off.
