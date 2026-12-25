# Live reaction harness — 2026-12-25

Status: **partial / blocked by console lock and display sleep.**

Wiring landed: live arms now run through `harness.skyfall_loop.SkyfallLoop`.
`StreamSource.poll()` pumps the AXObserver run loop (`stream.pump(pump_s)`);
the notify arms use the loop's barge-in gate plus a `confirm` hook (one cheap
tree read: the target is still present at the same rect) instead of the old
inline pre-click re-read. `--synthetic` still passes G1–G5 as before.

## Valid full 36-trial runs (14:33 pass, console awake)

| arm | p50 ms | p95 ms | stale | verified | calls | reads |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| poll-250 | 93.1 | 249.0 | 0 | 1.00 (35/35 clicks) | 0 | 213 |
| notify-pruner | 28.7 | 43.8 | 0 | 1.00 (36/36 clicks) | 0 | 109 |
| notify-model | — | — | — | — | — | — |

Trial split: 24 show / 6 cancel / 6 move; both valid arms clicked every visible
target (0 missed) and had 0 stale clicks on cancel and on move. That pass's
notify-model arm is **invalid**: an AX window-title read failed mid-run and 20
trials went unobserved (instrument fault, not a model result).

## Later passes (invalid for the notify arms)

- Window lookup now survives empty `AXTitle` reads (matches title, then
  `AXMainWindow`, then first window with children).
- Once the display slept, every AX read returned an empty tree (~170 ms), so
  notify arms observed 36 events and decided on nothing. Console locked at
  15:18; the pass was stopped per the brief.

## Pre-registered gates

G1 p50 ≤ 300 ms (both change-driven arms), G2 zero stale, G3 post-click tree
re-read verified: **PASS for poll-250 and notify-pruner in the 14:33 pass**
(G5a pruner p50 ≤ 60: PASS at 28.7). **notify-model: not measured.**
