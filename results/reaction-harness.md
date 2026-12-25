# Reaction harness — synthetic run (2026-12-25, pre-registered)

Protocol and gates: `docs/benchmarks.md`, "Test 4" (committed at `a02c2d3`, before
this harness existed). Code: `experiments/reaction_harness.py`; target app:
`experiments/reaction_target.swift` (compiles, not yet launched on the desktop).

**Basis: synthetic / derived, not measured on the machine.** Virtual-time event
stream seeded `20261225`, 36 trials per arm (24 show / 6 cancel / 6 move), identical
for all arms. The clock model uses measured numbers (notify 13 ms, pruner 0.2 ms,
model p50 210 ms / p95 359 ms) and derived ones (read 8 ms, click 6 ms, poll
250 ms). Only the live mode measures the real screen.

| arm | p50 ms | p95 ms | stale | on cancel | on move | verified | model calls | reads |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `poll-250` | 107.7 | 248.9 | 0 | 0 | 0 | 1.00 | 0 | 223 |
| `notify-pruner` | **34.5** | **38.9** | 0 | 0 | 0 | 1.00 | 0 | 120 |
| `notify-model` | **233.1** | 333.1 | 0 | 0 | 0 | 1.00 | 36 | 110 |
| `notify-model-no-verify` (ablation) | 218.1 | 318.1 | **9** | 4 | 5 | 0.75 | 36 | 76 |

Reactions are over the 24 plain-show trials; stale is over all 36.

## Gates

| gate | result |
| --- | --- |
| G1 change-driven p50 <= 300 ms (both) | PASS: 34.5, 233.1 |
| G2 change-driven 0 stale clicks | PASS: 0, 0 |
| G3 100% of clicks post-verified by re-read | PASS: 1.00 on all three arms |
| G4 ablation without pre-click re-read stales >= 1 | PASS: 9 (4 cancel, 5 move) |
| G5a pruner p50 <= 60 ms | PASS: 34.5 |
| G5b model p50 in (200, 300), p95 > 300 | PASS: 233.1, 333.1 |

## Predictions vs measured

| claim | predicted | measured | verdict |
| --- | --- | --- | --- |
| (b) p50 | ~35 ms | 34.5 ms | hit |
| (c) p50 / p95 | ~245 / ~390 ms | 233.1 / 333.1 ms | hit |
| (c) stale without pre-click re-read | >= 1 | 9 | hit |
| (a) p50 | ~140 ms | 107.7 ms | close (poll phase lands on the 250 ms grid) |
| (a) stale clicks | 1–3, G2 fail | **0** | **missed** |

The missed prediction is the useful one: a 250 ms poll with only a 6 ms
snapshot-to-click window did not stale a single cancel or move in 12 disturbed
trials. The poll arm's exposure to staleness is its *observation-to-action* gap,
not its poll period; at 6 ms that exposure is too small to see in 12 trials. If
the click itself takes longer (pointer move + settle) or the read is slower (a
real 0.9 s Finder read), the same cancel holds fall inside the window and the
poll arm would stale. The fixed 6 ms derived click is the likely reason G2 passed
for (a) too.

Replication on two other seeds (not pre-registered): seed 1 → pruner 32.8,
model 210.0, no-verify 6 stale; seed 2 → pruner 34.1, model 198.1, no-verify 8
stale; poll stale 0 in both. Model p50 moved below the 200 ms edge on seed 2
(198.1), so the per-seed G5b band is a seed artifact, not a structural claim.

## Live mode (built, not yet run)

`experiments/reaction_harness.py --live --all-arms --trials 36` launches the
compiled Swift target app, attaches `harness.notify.Watcher`, reads the window
with `pins`-style AX scan, decides with `harness.prune` / `harness.skyfall`, and
presses via AXPress. The app logs every show/hide/move/click with wall time and
the button's AX rect, so reaction and staleness are scored from the app's own
clock, not from the harness's beliefs.

Not run against the shared desktop yet (per the swarm brief: wait for the other
lanes). Run it under `flock -w 600 ~/.capy/locks/screen.lock`, console unlocked.
