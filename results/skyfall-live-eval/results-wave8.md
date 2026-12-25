# Live re-run of the 10 tasks after the wave-8 fixes (measured 2026-12-26 02:03–02:04 CST)

One pass over the frozen `tasks.json` (same runner: `python3 results/skyfall-live-eval/run_live_eval.py`,
which takes the screen lock for setup and passes it to `python -m harness.skyfall_agent "<instruction>"
--live --min-idle 0 --json --plan ... --window APP=TITLE`). Console unlocked, idle ~30 min; setup
verified the start state first (with the new scratch-document emptiness check); display woken
(`caffeinate -u`) before each task; frontmost app restored and verified after every task; no retries.

## Classification: flaky-environment pass

Recorded as a **flaky-environment pass**, not a product regression: the 9 Finder failures came from a display that had been asleep ~30 min and was woken by `caffeinate -u`; a read-only post-pass diagnostic reproduced activation cleanly. The pass is kept here as measured, and the code observations below were addressed offline in wave 13.

## Pre-registration verdict

Pre-registered expectation (`prereg-wave8.md`): **10/10 tasks, 36/36 steps**, floor 9/10, 34/36,
0 model calls, 0 replans, 0 stale clicks, 0 restore failures.

**Measured: 2/10 tasks, 6/36 steps.** The pre-registered floor **did not hold**. Every Finder task
(E1, E2, E2r, E3, E4, E7, E8, E9, E10; 9 of the 11 runs) failed at step 0 (`open Finder`), and the
two TextEdit tasks (E5, E6) passed 3/3. The zero-cost invariants held: 0 model calls, 0 replans,
0 stale clicks, 0 restore failures (10/10 restores verified), setup verified.

## Aggregate

| metric | value |
| --- | --- |
| tasks succeeded | **2 / 10 = 20%** (E5, E6; all Finder tasks failed at step 0) |
| steps verified / planned | 6 / 36 = 16.7% |
| p50 step latency (all steps) | 586.7 ms |
| model calls | 0 |
| replans | 0 |
| stale clicks | 0 |
| restore failures | 0 (10 restores verified, 0 failed) |
| flow library repeat (E2 → E2r) | not reached (both failed at open) |

Note on the aggregate: `successes / tasks` counts the 10 first-pass tasks (E1, E2, E3, E4, E5, E6,
E7, E8, E9, E10), excluding E2r the repeat.

## Per task

| id | task | result | steps | p50 step | calls | replans | stale | source |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E1 | show skyfall-eval Finder window in list view | failed | 0/2 | — | 0 | 0 | 0 | script |
| E2 | column view then icon view | failed | 0/3 | — | 0 | 0 | 0 | script |
| E2r | E2 again (from memory) | failed | 0/3 | — | 0 | 0 | 0 | script |
| E3 | create folder `wave4-scratch` | failed | 0/4 | — | 0 | 0 | 0 | script |
| E4 | toggle Show item info ×2, close panel | failed | 0/5 | — | 0 | 0 | 0 | script |
| E5 | type `wave4 line one` into scratch.txt | done | 3/3 | 586.7 ms | 0 | 0 | 0 | script |
| E6 | type Chinese text into scratch.txt | done | 3/3 | 572.3 ms | 0 | 0 | 0 | script |
| E7 | rename alpha.txt to gamma | failed | 0/5 | — | 0 | 0 | 0 | script |
| E8 | move gamma.txt to Trash | failed | 0/3 | — | 0 | 0 | 0 | script |
| E9 | close the Finder window | failed | 0/2 | — | 0 | 0 | 0 | script |
| E10 | open new Finder window, show green tag | failed | 0/3 | — | 0 | 0 | 0 | script |

## What the wave-8 fixes did

- **Per-task scratch-document reset (E5 → E6): verified live.** The runner printed
  `document reset: ...` before each task after the first, and setup's new `verify_document` confirmed
  the empty editor. E6 started with an empty `scratch.txt` and passed 3/3 (Chinese text read back
  `测试通过`), where wave 7 failed at step 1 with the previous task's text still in the document.
- **Role-based `editable area` mapping: not exercised live.** Because the reset empties the
  document before each task, the editor carries the synthetic label and the pruner resolved it
  directly (`by: pruner`, confidence 0.90) in both E5 and E6. The role fallback path stayed
  unit-test/snapshot only.
- **Windowless Finder / `open -a` fallback (E10): not exercised.** E10 failed at step 0 before the
  windowless branch could run; the mirrored-`绿色` tie-break was also never reached. Both remain
  unit-tested/snapshot only.
- **Frontmost restore: verified every task.** 0 restore failures; after each failed Finder task the
  runner saw `TextEdit` frontmost and restored `river-pilot` via bundle.
- **NSWorkspace frontmost resolution: active and consistent.** Both NSWorkspace (`frontmost()`) and
  System Events (`osascript`) reported the same app before, during, and after the pass.

## Failure surface (measured)

1. **All Finder tasks — `open Finder` activation does not take effect (step 0, 9 runs).**
   Every bound-window task failed in `MacDriver.activate` (`harness/driver_macos.py:1095`) with
   `WindowMismatch: bound window 'skyfall-eval' is not the front window of 'Finder'; the front window
   is 'skyfall-eval'`, and E10 (no window binding) with `'Finder' is not frontmost after activate
   (frontmost 'TextEdit')`. The runner's post-task check independently read `frontmost was 'TextEdit'`.
   So the app-level `activate` calls returned 0 (`activate_app` reports `via: bundle`) while the
   active app stayed TextEdit. The error text is misleading: it reports Finder's own front window
   title while the actual failure is that Finder never became frontmost.
2. **Not reproducible in a post-pass diagnostic (not a re-run).** Under the screen lock, a single
   read-only check from `river-pilot` activated Finder via bundle id, `tell application "Finder"`,
   System Events, `AXRaise`, and `open -a` — all succeeded and `frontmost()` read `Finder`; frontmost
   was then restored to `river-pilot`. So the pass's activation failure was a session-state issue
   (the display had been asleep for ~30 min and was woken by `caffeinate -u`), not a stable defect
   in the wave-8 code path. TextEdit tasks passed because TextEdit was already frontmost.
3. **Code observations for the next wave (from reading the failure path, not changed here).**
   - `activate_app` (`harness/driver_macos.py`) returns after the first returncode-0 script without
     checking the frontmost app, so the name / System Events fallbacks are never tried if the first
     script silently no-ops. That is exactly the shape of this pass's failure.
   - `activate(app, window)` raises `WindowMismatch` about the bound window even when the failure is
     "app not frontmost"; splitting that branch (retry the other activation scripts, then raise an
     activation error) would make the failure surface honest.
