# Wave-18 live pass on `tasks20.json` — pre-registration (written before the run)

Frozen before the pass. Code measured: `main` at `a97d425` (the E9 bound-window
read fix), runner `run_live_eval.py --tasks tasks20.json`. One pass, no retries,
no re-runs. The task-level expectations, risks and conservative floor are the
ones already frozen in `prereg-tasks20.md`; this file only records what the
E9 fix changes and the pass-level prediction for this run.

## What changed since `prereg-tasks20.md` was frozen

`harness/driver_macos.py`: `MacDriver._window_roots` now retries up to 1.5 s
(was 0.8 s) whenever the bound window is missing from the read — including a
read that returns no standard windows at all (only Finder's desktop root) or
an empty `AXWindows` list, which the old retry treated as proof the window was
gone. A blank `AXTitle` is also resolved by pairing the standard windows with
the app's window-server (CGWindowList) titles front to back. Full refusal is
kept: if the bound window is readable but a different one is still there, or
the wait expires with no match, the `WindowMismatch` refusal still fires.

Offline checks at `a97d425`: harness 398/398, pipeline 17/17, cua_policy 38/38,
frozen 36-step snapshot still 34/36 landed, 0 wrong, 2 refused.

## Pre-registered pass-level expectation

- **20/20 tasks, 69/69 steps** (21 runs incl. E2r), 0 model calls, 0 replans,
  0 stale clicks, 0 restore failures; setup verified before the pass; session
  readable; frontmost app restored after each task and cleanup closes only
  pass-owned windows.
- E9 is now expected to pass (2/2) on the fix; it failed in waves 15 and 17.
- **Conservative floor: 17/20 tasks, 61/69 steps** — the ten original tasks as
  measured in wave 17 (9/10, 35/36, E9 now expected to pass), plus at most two
  clean refusals among the ten new app-family tasks (Notes E11/E12, Preview
  E13/E14, Safari E15/E16, System Settings E17/E18, Finder multi-file E19/E20).
- Shared state: the ten original tasks keep the pass progression unchanged
  (E10 is unbound, E17/E18 restore the Appearance pane, E19/E20 rebuild
  `batch/` before each task). The flow library is cleared in setup.

## Stop rules

- Console locked (`CGSSessionScreenIsLocked`) or session unreadable after the
  bounded wake wait → stop and report, no retries.
- One pass only; every failed task is reported as measured with its failure
  surface.
