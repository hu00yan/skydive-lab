# Wave 9 pre-registration — activation hardening and post-sleep start

Written before the next live re-run. The 10 task instructions and their 36
steps are unchanged (`results/skyfall-live-eval/tasks.json`).

## What changed (offline)

1. **`activate_app` verifies frontmost and follows every fallback
   (`harness/driver_macos.py`).** A returncode-0 script is no longer treated as
   success. After each attempt the frontmost app is polled (up to 1.5 s,
   bounded); the chain is bundle id -> application name -> System Events ->
   `open -a` -> AXRaise, and it stops at the first confirmed frontmost. `via`
   is None only when every attempt failed to confirm.
2. **Honest activation error for bound windows (`harness/driver_macos.py`).**
   `MacDriver.activate(app, window)` raises `ActivationFailed` ("<app> is not
   frontmost after activation") when the app itself never came forward, instead
   of blaming the bound window. `WindowMismatch` remains for the real case: the
   app is frontmost but its front standard window is a different one.
3. **Post-sleep start guard (`results/skyfall-live-eval/run_live_eval.py`).**
   After `caffeinate -u` the runner waits (bounded, 10 s) until an accessibility
   tree read of the frontmost app succeeds, before reading the starting state
   and before each task. If the session never becomes readable the pass stops
   with exit 2 and measures nothing. The runner's restore path now uses the
   same verified activation chain as the driver.
4. **Wave-12 classification.** The 2/10 wave-12 pass stays in
   `results-wave8.md`, marked as a flaky-environment pass.

Offline suite state: `harness` **360/360**, pipeline `tests` 17/17,
`cua_policy` 38/38, and the frozen 36-step snapshot stays **34/36 landed,
0 wrong, 2 refused** (the two scroll steps).

## Pre-registered expectations for the next re-run

| id | wave 12 | expected next | reason |
| --- | --- | --- | --- |
| E1 | fail at step 0 | pass (2/2) | activation verified per attempt, full fallback chain |
| E2 | fail at step 0 | pass (3/3) | same |
| E2r | fail at step 0 | pass (3/3, reused) | flows are not cleared between tasks |
| E3 | fail at step 0 | pass (4/4) | same |
| E4 | fail at step 0 | pass (5/5) | same |
| E5 | pass | pass (3/3) | unchanged |
| E6 | pass | pass (3/3) | document reset unchanged |
| E7 | fail at step 0 | pass (5/5) | same |
| E8 | fail at step 0 | pass (3/3) | same |
| E9 | fail at step 0 | pass (2/2) | same |
| E10 | fail (not frontmost) | pass (3/3) if `open -a Finder` creates its window and `cmd+n` leaves two windows with mirrored `绿色` sidebar rows, else clean refusal | windowless open creates one window; mirrored-row tie-break picks the frontmost window |

Predicted aggregate: **10/10 tasks, 36/36 steps**, 0 model calls, 0 replans,
0 stale clicks, 0 restore failures. Conservative floor: **9/10, 34/36** (E6
or E10 landing on the clean refusal branch). The pass must start from a
readable session; if it does not, the runner stops without measuring and the
pass is re-scheduled, not scored.
