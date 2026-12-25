# Live reaction harness — 2026-12-25

All three arms on the real Swift target app (real AX tree, AXObserver, AXPress),
36 trials each, seed 20261225, 24 show / 6 cancel / 6 move template. The live
arms run through `harness.skyfall_loop.SkyfallLoop`; `StreamSource.poll()`
pumps the AXObserver run loop; notify arms use the barge-in gate + a `confirm`
hook (one cheap tree read: target still present at the same rect) instead of
the old inline pre-click re-read. `--synthetic` still passes G1–G5.

| arm | p50 ms | p95 ms | stale | verified | calls | reads |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| poll-250 | 93.1 | 249.0 | 0 | 1.00 | 0 | 213 |
| notify-pruner | 28.7 | 43.8 | 0 | 1.00 | 0 | 109 |
| notify-model | 220.2 | 284.9 | 0 | 1.00 (30/30 clicks) | 74 | 143 |

`poll-250` and `notify-pruner` are from the 14:33 pass; `notify-model` is from
the 21:05 pass after the console was unlocked (`results/reaction-harness-live-model.json`).
Show/cancel/move: no stale clicks on cancel or on move in any arm; notify-model
clicked 30 visible targets, 1 show trial unobserved, 9 barge-in cancellations
(8 `confirm` rejected after the target hid/moved, 1 event during observe),
36 idle observations (target absent or model said none).

Gates: G1 (change-driven p50 ≤ 300 ms) **PASS** (28.7 / 220.2); G2 (zero stale)
**PASS** (0 / 0); G3 (post-click tree re-read verified) **PASS** (1.00 all arms);
G5a (pruner p50 ≤ 60) **PASS** (28.7). Pre-registered prediction G5b (model
p50 200–300 and p95 > 300) missed on p95: measured 284.9 ms, below the 300 ms
prediction, while p50 220.2 sits in range.
