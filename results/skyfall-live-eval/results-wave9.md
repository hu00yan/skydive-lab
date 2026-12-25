# Live re-run of the 10 tasks after the wave-14 activation fix (measured 2026-12-26 03:08–03:09 CST)

One pass over the frozen `tasks.json` (runner `python3 results/skyfall-live-eval/run_live_eval.py`,
measured at main `973303c`, pre-registration `prereg-wave9.md`). Console unlocked, idle ~35 min
(`HIDIdleTime` 2114 s), frontmost before the pass `river-pilot`; `session readable after wake: True`;
setup verified the starting state first (Finder window on `skyfall-eval` in icon view, empty
`scratch.txt` open, 2 recorded flows removed); display woken before each task; frontmost restored
after every task; no retries, no re-runs.

## Pre-registration verdict

Pre-registered (`prereg-wave9.md`): **10/10 tasks, 36/36 steps**, floor 9/10, 34/36, 0 model calls,
0 replans, 0 stale clicks, 0 restore failures.

**Measured: 8/10 tasks, 33/36 steps.** The pre-registered floor **did not hold** (8/10 < 9/10,
33/36 < 34/36). Every activation now succeeds: all 10 Finder tasks came forward and every step 0
`open Finder` verified (wave 14 failed 9/10 at step 0). The pass is the first in which the frozen
predictions nearly landed. The zero-cost invariants held: 0 model calls, 0 replans, 0 stale clicks,
0 restore failures (10/10 restored via `bundle`), setup verified.

Two tasks failed after step 0: E8 (harness state, see below) and E9 (one window-read mismatch, see
below). Wave 14 recorded 2/10, 6/36 on the same runner at `ed0b89e`.

## Aggregate

| metric | value |
| --- | --- |
| tasks succeeded | **8 / 10 = 80%** (E1, E2, E3, E4, E5, E6, E7, E10) |
| steps verified / planned | 33 / 36 = 91.7% |
| p50 step latency (all steps) | 891.0 ms |
| model calls | 0 |
| replans | 0 |
| stale clicks | 0 |
| restore failures | 0 (10/10 verified) |
| flow library repeat (E2 → E2r) | **exercised, passed 3/3 via memory flow** |

## Per task

| id | task | result | steps | p50 step | calls | replans | stale | source |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E1 | show skyfall-eval Finder window in list view | done | 2/2 | 1682.3 ms | 0 | 0 | 0 | script |
| E2 | column view then icon view | done | 3/3 | 1286.4 ms | 0 | 0 | 0 | script |
| E2r | E2 again (from memory) | done | 3/3 | 1233.2 ms | 0 | 0 | 0 | memory (reused) |
| E3 | create folder `wave4-scratch` | done | 4/4 | 1308.8 ms | 0 | 0 | 0 | script |
| E4 | toggle Show item info ×2, close panel | done | 5/5 | 1127.5 ms | 0 | 0 | 0 | script |
| E5 | type `wave4 line one` into scratch.txt | done | 3/3 | 564.6 ms | 0 | 0 | 0 | script |
| E6 | type Chinese text into scratch.txt | done | 3/3 | 558.2 ms | 0 | 0 | 0 | script |
| E7 | rename alpha.txt to gamma | done | 5/5 | 1217.0 ms | 0 | 0 | 0 | script |
| E8 | move gamma.txt to Trash | failed | 1/3 | 697.0 ms | 0 | 0 | 0 | script |
| E9 | close the Finder window | failed | 1/2 | 707.2 ms | 0 | 0 | 0 | script |
| E10 | open new Finder window, show green tag | done | 3/3 | 1199.7 ms | 0 | 0 | 0 | script |

`successes / tasks` counts the 10 first-pass tasks; E2r is the repeat.

## Failure surface (measured)

1. **E8 — harness inter-task reset deleted the task's target.** After E7, the runner's between-task
   document reset (`restore_document` in `harness/skyfall_setup.py`) calls `ensure_files`, which
   re-applies the setup spec's `remove_stale: ["gamma.txt", "gamma", "wave4-scratch"]`. The reset
   logged `"removed": ["gamma.txt"]`, so E8 (`move gamma.txt to the Trash`) started with no
   `gamma.txt` in the folder. Step 0 `open Finder` verified; step 1 `click gamma.txt` was refused
   honestly by the deterministic pruner (`no element matches 'gamma txt'; the pool has ['Recents',
   'Shared', 'Favorites', 'AirDrop', 'Recents', 'Applications']`). This is a runner-side state bug
   introduced with the wave-8 document reset, not a capability limit: the reset only intends to
   empty `scratch.txt` and should not remove files a prior task legitimately produced mid-pass.
2. **E9 — one window-read mismatch.**
   Step 0 `open Finder` verified the bound `skyfall-eval` window was frontmost; step 1 `key cmd+w`
   failed the bound-window precondition with `WindowMismatch: bound window 'skyfall-eval' is not open
   in 'Finder'; open windows are ['']` — Finder reported one window root whose AXTitle read empty.
   One occurrence, no retry; plausibly a knock-on/transient after E8's failed state and cleanup
   escape. Not reproduced in this pass.

## Branches exercised this pass

- **E10 windowless branch: exercised and passed.** E9 left Finder with no standard window, so E10's
  step 0 receipt carries `"window_opened": true` (the `open -a` path), `cmd+n` then passed with
  `tree changed after key`, and the `绿色` click verified via the pruner tie-break (confidence 0.50,
  `tree changed, text:'绿色' still present`). 3/3, flow recorded.
- **E2 → E2r flow repeat: exercised and passed.** E2r ran with `plan_source: memory`, `reused: true`,
  3/3 steps verified in 4.22 s, p50 1233.2 ms.
