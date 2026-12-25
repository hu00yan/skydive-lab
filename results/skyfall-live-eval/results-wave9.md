# Live re-run of the 10 tasks after the wave-13 activation fixes (measured 2026-12-26 02:31–02:34 CST)

One pass over the frozen `tasks.json` (runner `python3 results/skyfall-live-eval/run_live_eval.py`,
measured at main `ed0b89e`, pre-registration `prereg-wave9.md`). Console unlocked, idle ~27 min
(`HIDIdleTime` 1608 s), frontmost before the pass `river-pilot`; `session readable after wake: True`;
setup verified the starting state first (Finder window on `skyfall-eval` in icon view, empty
`scratch.txt` open, 2 recorded flows removed); display woken before each task; frontmost restored
after every task; no retries, no re-runs.

## Pre-registration verdict

Pre-registered (`prereg-wave9.md`): **10/10 tasks, 36/36 steps**, floor 9/10, 34/36, 0 model calls,
0 replans, 0 stale clicks, 0 restore failures.

**Measured: 2/10 tasks, 6/36 steps.** The pre-registered floor **did not hold** — the pass failed
the same way as wave 12. Every Finder task (E1, E2, E2r, E3, E4, E7, E8, E9, E10) failed at step 0
(`open Finder`); the two TextEdit tasks (E5, E6) passed 3/3. The zero-cost invariants held: 0 model
calls, 0 replans, 0 stale clicks, 0 restore failures, setup verified.

## Aggregate

| metric | value |
| --- | --- |
| tasks succeeded | **2 / 10 = 20%** (E5, E6) |
| steps verified / planned | 6 / 36 = 16.7% |
| p50 step latency (all steps) | 498.9 ms |
| model calls | 0 |
| replans | 0 |
| stale clicks | 0 |
| restore failures | 0 (10/10 verified via System Events) |
| flow library repeat (E2 → E2r) | not reached (both fail at step 0) |

`successes / tasks` counts the 10 first-pass tasks; E2r is the repeat.

## Per task

| id | task | result | steps | p50 step | calls | replans | stale | source |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E1 | show skyfall-eval Finder window in list view | failed | 0/2 | — | 0 | 0 | 0 | script |
| E2 | column view then icon view | failed | 0/3 | — | 0 | 0 | 0 | script |
| E2r | E2 again (from memory) | failed | 0/3 | — | 0 | 0 | 0 | script |
| E3 | create folder `wave4-scratch` | failed | 0/4 | — | 0 | 0 | 0 | script |
| E4 | toggle Show item info ×2, close panel | failed | 0/5 | — | 0 | 0 | 0 | script |
| E5 | type `wave4 line one` into scratch.txt | done | 3/3 | 490.2 ms | 0 | 0 | 0 | script |
| E6 | type Chinese text into scratch.txt | done | 3/3 | 498.9 ms | 0 | 0 | 0 | script |
| E7 | rename alpha.txt to gamma | failed | 0/5 | — | 0 | 0 | 0 | script |
| E8 | move gamma.txt to Trash | failed | 0/3 | — | 0 | 0 | 0 | script |
| E9 | close the Finder window | failed | 0/2 | — | 0 | 0 | 0 | script |
| E10 | open new Finder window, show green tag | failed | 0/3 | — | 0 | 0 | 0 | script |

## Failure surface (measured, read-only diagnostic after the pass)

Every bound-window Finder task failed in `MacDriver.activate` with
`ActivationFailed: 'Finder' is not frontmost after activation (frontmost is 'TextEdit'); via=None`;
E10 failed with `'Finder' is not frontmost after activate (frontmost 'TextEdit')`.

The root cause is in the **verification**, not in the activation:

1. **`CtypesAX.front_pid()` read a stale frontmost app.** It preferred
   `NSWorkspace.frontmostApplication` through ctypes. In a ctypes-only process that answer is frozen
   at launch: with `river-pilot` (pid 98618) front at launch it kept returning pid 98618 while
   System Events reported `Finder` frontmost (pid 788) for 2.4 s after
   `osascript ... activate`. Each task's harness subprocess launched while TextEdit was front, so
   every attempt's confirmation read `TextEdit` — hence `via=None` on all five activation steps
   even though the bundle-id AppleScript had returned 0. The wave-13 `ActivationFailed` message
   was honest about the reading it had; the reading itself was wrong.
2. **The name comparison failed on real spellings.** `confirmed()` used raw substring matching, so
   `river-pilot` (System Events process name) never matched its own AXTitle `River Pilot`; the
   runner's post-task restore printed `restored 'river-pilot' via None` for the same reason even
   though System Events confirmed the app was back in front.

Why E5/E6 passed: their first step targets TextEdit, which was the frozen NSWorkspace reading.

## Fix landed offline in this commit (not part of the measured pass)

- `harness/driver_macos.py`: new `ls_frontmost_pid()` reads `lsappinfo front` (fresh on every call;
  verified live to track Finder ↔ River Pilot), and `front_pid()` asks it before the NSWorkspace
  probe and the window-list fallback. New `same_app()` normalises names (`river-pilot` ==
  `River Pilot`) and is used by `activate_app`'s confirmation and `MacDriver._is_activated`.
- `harness/skyfall_agent.py`: the `open` step's post-activation check uses `same_app`.
- Offline suites: `harness` 362/362, root `tests` 17/17, `cua_policy` 38/38 (3 new tests).
- One live read-only diagnostic after the pass (no task re-run, single activate + restore):
  `activate_app('Finder')` → `via: bundle`, confirmed, front now `Finder`;
  `activate_app('river-pilot')` → `via: bundle`, confirmed, front now `River Pilot`. Screen left
  on `River Pilot`.

## What remains

- A fresh one-pass live run on the fixed build is needed to test the pre-registration for real;
  the 10/10 / 36/36 / floor 9/10 prediction stands unverified and this wave's measured result is
  2/10, 6/36.
- E10's windowless-`open -a` + mirrored-`绿色` tie-break, and the flow-library repeat (E2 → E2r),
  remain unexercised live.
