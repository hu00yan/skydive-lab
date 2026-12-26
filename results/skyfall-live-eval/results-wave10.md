# Live re-run of the 10 tasks after the wave-16 fixes (measured 2026-12-26 08:31–08:53 CST)

One pass over the frozen `tasks.json` (runner `python3 results/skyfall-live-eval/run_live_eval.py`,
measured at main `0bf4207`, pre-registration `prereg-wave9.md`). Console unlocked, `caffeinate -d -i`
running, frontmost before the pass `Capy`; `session readable after wake: True`; setup verified the
starting state first (Finder window on `skyfall-eval` in icon view, empty `scratch.txt` open, 8
recorded flows removed); display woken before each task; frontmost restored after every task
(10/10 via `bundle`); no retries, no re-runs.

## Pre-registration verdict

Pre-registered (`prereg-wave9.md`): **10/10 tasks, 36/36 steps**, floor 9/10, 34/36, 0 model calls,
0 replans, 0 stale clicks, 0 restore failures.

**Measured: 9/10 tasks, 35/36 steps.** The full prediction did **not** hold; the conservative floor
**did** hold (9/10 = 90%, 35/36 = 97.2%). Zero-cost invariants held: 0 model calls, 0 replans,
0 stale clicks, 0 restore failures, setup verified.

Both wave-16 fixes were exercised live: E8 passed 3/3 because the inter-task reset left `gamma.txt`
in place (the reset log shows only `emptied: scratch.txt`, no file removal); E9 failed at the same
step-1 window read despite the 0.8 s AX re-read — the unreadable AXTitle outlasted the wait (or the
window root did not present as a readable standard window), so the honest `WindowMismatch` refusal
still fired.

## Aggregate

| metric | value |
| --- | --- |
| tasks succeeded | **9 / 10 = 90%** (E1–E8, E10) |
| steps verified / planned | 35 / 36 = 97.2% |
| p50 step latency (all steps) | 1274.7 ms |
| model calls | 0 |
| replans | 0 |
| stale clicks | 0 |
| restore failures | 0 (10/10 verified) |
| flow library repeat (E2 → E2r) | exercised, passed 3/3 via memory flow |

## Per task

| id | task | result | steps | p50 step | calls | replans | stale | source |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E1 | show skyfall-eval Finder window in list view | done | 2/2 | 1814.6 ms | 0 | 0 | 0 | script |
| E2 | column view then icon view | done | 3/3 | 1601.8 ms | 0 | 0 | 0 | script |
| E2r | E2 again (from memory) | done | 3/3 | 1801.0 ms | 0 | 0 | 0 | memory (reused) |
| E3 | create folder `wave4-scratch` | done | 4/4 | 1695.1 ms | 0 | 0 | 0 | script |
| E4 | toggle Show item info ×2, close panel | done | 5/5 | 1300.9 ms | 0 | 0 | 0 | script |
| E5 | type `wave4 line one` into scratch.txt | done | 3/3 | 623.6 ms | 0 | 0 | 0 | script |
| E6 | type Chinese text into scratch.txt | done | 3/3 | 1010.1 ms | 0 | 0 | 0 | script |
| E7 | rename alpha.txt to gamma | done | 5/5 | 1353.1 ms | 0 | 0 | 0 | script |
| E8 | move gamma.txt to Trash | done | 3/3 | 1378.0 ms | 0 | 0 | 0 | script |
| E9 | close the Finder window | failed | 1/2 | 781.3 ms | 0 | 0 | 0 | script |
| E10 | open new Finder window, show green tag | done | 3/3 | 1192.4 ms | 0 | 0 | 0 | script |

`successes / tasks` counts the 10 first-pass tasks; E2r is the repeat.

## Failure surface (measured)

**E9 — step 0 verified, step 1 repeated the empty-AXTitle read.** Step 0 `open Finder` verified
(`frontmost is 'Finder'`, `via: bundle`, bound window `skyfall-eval`). Step 1 `key cmd+w` then failed
the bound-window precondition: `WindowMismatch: bound window 'skyfall-eval' is not open in 'Finder';
open windows are ['']`. The wave-16 0.8 s re-read in `_window_roots` did not absorb it: an AXTitle
that stays empty longer than 0.8 s (or a window root that is not classified as a standard window)
returns the empty title list and the refusal fires as designed. One occurrence, no retry. This is the
second consecutive live pass with exactly this failure (wave 15 was the first).

## Branches exercised this pass

- **E8 after scoped reset: exercised and passed 3/3.** E8 started with the `gamma.txt` E7 produced
  and moved it to Trash; the inter-task reset emptied only `scratch.txt`.
- **E10 after E9's refusal: exercised and passed 3/3**, including the `绿色` click.
- **E2 → E2r flow repeat: exercised and passed 3/3** (`plan_source: memory`, `reused: true`).
