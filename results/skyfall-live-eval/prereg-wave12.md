# Wave-12 live pass on `tasks20.json` — pre-registration (written before the run)

Frozen before the pass. Code measured: `main` at the wave-19 offline-fix commit
(this file plus the harness changes below), runner
`run_live_eval.py --tasks tasks20.json`. One pass, no retries, no re-runs. The
task-level expectations, risks and floor are the ones frozen in
`prereg-tasks20.md`; this file records what changed since the wave-18 pass and
the pass-level prediction for this run.

## What changed since the wave-18 pass

Four failure causes from the wave-18 run (`15/20` tasks, `60/69` steps) were
fixed offline, plus E9's already-fixed verification path is measured for the
first time in a pass:

- **System Settings `OverflowError` (E17/E18)** —
  `harness/driver_macos.py`: `CtypesAX.attr` now converts AXPosition/AXSize
  through `_geometry`, which returns `None` when either number is non-finite
  (+/-inf or NaN), so the node is skipped like an unlabelled one instead of
  crashing the tree read. `flatten` and `skyfall_observe._emittable` also
  refuse non-finite geometry as a second guard. The depth-10 / limit-800
  read for System Settings is unchanged.
- **Preview markup (E13)** — `MacDriver.menu_elements` reads the app's
  `AXMenuBar` items (role `menuitem`, marked `menu: true`); they are zero-size
  when the menu is closed and are read only as a fallback. `SkyfallAgent`
  retries a query that resolved to nothing against the menu items, and
  `DriverDevice.act` routes a click on a menu element to `AXPress` instead of
  pointer coordinates. A read-only probe showed Preview's only markup control
  on this macOS is the View-menu item `Show Markup Toolbar` (no window-tree
  label exists at any depth); `AXPress` toggles the markup toolbar and changes
  the window tree.
- **Safari web area (E15)** — a read-only probe showed the `AXLink`
  `Open details` sits at AX depth 9 under Safari's window root (heading and
  button at depth 8), so the default depth 8 truncated it while the banner and
  chrome were in the pool. `DriverDevice.DEEP_APPS` now reads Safari at depth
  10 / limit 800, like System Settings. Window classification was not the
  cause: Safari's window list had one standard window and the bound window
  matched.
- **System Settings clipped sidebar row (found in the wave-19 spot check)** —
  with the inf guard in place, E17's pointer click at the `General` row centre
  (y=206) landed on window chrome (the row reports y=194, overlapping the
  toolbar) and left the tree unchanged. `SkyfallLoop` now falls back to
  `AXPress` when a click produced no tree change and the chosen element
  exposes `AXPress`; the verification still requires the tree to change.
- **E9** — the bound-window close verification fix (`a97d425`, `bf2f486`) was
  probe-verified in wave 18 but has not been measured in a pass yet.

Offline suites at this commit: harness 408/408, pipeline 17/17, cua_policy
38/38; the frozen 36-step snapshot is still 34/36 landed, 0 wrong, 2 refused.

Pre-pass spot check (not the measured pass, not counted): each of E13, E15,
E17, E18 was run once with its frozen plan and bindings on the fixed tree and
returned `done` with 3/3 verified steps (E13 via the View-menu item with
`AXPress`, E15 via depth-10 Safari reads, E17 via the click→`AXPress` fallback
on `General`, E18 via the depth-10 read). The Preview and Safari windows opened
for the spot check were closed again; no `runs20/` file was touched.

## Pre-registered pass-level expectation

- **20/20 tasks, 69/69 steps** (21 runs incl. E2r), 0 model calls, 0 replans,
  0 stale clicks, 0 restore failures; setup verified before the pass; session
  readable after wake; frontmost app restored after each task and cleanup
  closes only pass-owned windows.
- E9 is expected to pass (2/2); E13, E15, E17, E18 are expected to pass 3/3.
- **Conservative floor: 18/20 tasks, 64/69 steps** — at most two clean
  refusals among the fifteen app-family tasks (ten original plus Notes,
  Preview, Safari, Settings, Finder multi-file), with the other 49 steps of
  the original ten plus E11–E20 held.
- Shared state: unchanged from `prereg-tasks20.md` (E10 unbound, E17/E18
  restore the Appearance pane, E19/E20 rebuild `batch/` before each task, the
  flow library is cleared in setup); the Preview markup toolbar starts hidden.

## Runner invocation

Give the runner call an explicit long timeout (at least 600 s): the tool's
120 s default cut the wave-18 run mid-task and forced a resumed segment.

## Stop rules

- Console locked (`CGSSessionScreenIsLocked`) or session unreadable after the
  bounded wake wait → stop and report, no retries.
- One pass only; every failed task is reported as measured with its failure
  surface.
