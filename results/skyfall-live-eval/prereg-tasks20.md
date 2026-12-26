# 20-task Skyfall live evaluation — pre-registration (written offline, 2026-12-26)

Frozen before any live probe or live pass for `tasks20.json`. The 10-task
`tasks.json` suite is unchanged and remains the default for
`run_live_eval.py`. `tasks20.json` keeps those ten tasks (plus the E2 repeat)
byte-identical and appends ten tasks across five new families: Notes, Preview,
Safari (local file only), System Settings (read-only navigation), and two
Finder multi-file operations. Total: **20 first-pass tasks, 69 steps**
(21 runs including E2r).

## What changed (offline, verified)

- `harness/skyfall_setup.py`: nested/binary fixture files (`batch/`,
  `safari-lab/`, `skyfall-preview-lab.png`), plus window-state helpers for
  Preview (`reset_preview`), Safari (`reset_safari`), Notes scratch note
  (`reset_notes`), System Settings pane (`reset_settings`), the multi-file
  batch folder (`reset_batch`), read-only verification of all of them
  (`verify_extra_apps`), and cleanup that closes only windows this pass owns
  (`cleanup_extra_windows`: title-unique Preview/Safari windows always;
  Notes/Settings only when setup found no window and opened one).
- `harness/driver_macos.py` + `harness/skyfall_agent.py` +
  `harness/skyfall_loop.py`: `AXSelected` now rides in the element meta and in
  the tree key/digest, so a multi-file selection (`cmd+a`) is verifiable.
- `results/skyfall-live-eval/run_live_eval.py`: `--tasks` (default
  `tasks.json`), per-task `windows` override / `bind`, per-task
  `prepare_state` (`settings-appearance` → Settings open on Appearance;
  `finder-batch` → `batch/` rebuilt and one icon-view Finder window on it),
  and end-of-pass cleanup. `tasks20.json` writes to `runs20/` and
  `summary20.json` so the 10-task results are untouched.
- Offline dry run: all 10 new tasks run through the real `SkyfallAgent`,
  `cua_policy` pruner and `SkyfallLoop` against `Tasks20Device`
  (`harness/tests/test_tasks20.py`); each returns `done` with
  `expected_steps` verified steps, 0 model calls. Suites green: harness
  395/395, pipeline tests 17/17, cua_policy 38/38.
- Read-only probe (no actions, under the screen lock) found System Settings
  exposes its sidebar items (`General`, `Appearance`, `Displays`, …) as
  `button` elements only at AX depth 9; the default depth 8 truncated them.
  `DriverDevice.observe` now reads System Settings at depth 10 / limit 800
  (only that app; every other app keeps the default depth). The same probe
  showed the System Settings window title follows the pane (e.g. `Lock
  Screen`), which is why E17/E18 run unbound (`bind: false`).

## Starting state (setup, outside measurement)

- `~/Documents/skyfall-eval/`: `alpha.txt`, `beta.txt`, empty `scratch.txt`,
  `archive/`, `batch/{one,two,three}.txt`,
  `safari-lab/{index,details}.html`, generated `skyfall-preview-lab.png`.
- One Finder window on `skyfall-eval` (icon view); one empty TextEdit
  `scratch.txt`; Preview window on `skyfall-preview-lab.png`; Safari window on
  `safari-lab/index.html` titled `Skyfall Safari Lab` (both pages share the
  title so the binding survives navigation); a Notes window containing the
  shared scratch note `skyfall-eval-scratch` (created by setup if missing);
  System Settings open on Appearance via its URL scheme; empty flow library.
- Notes/System Settings windows are never closed unless setup created them;
  Safari/Preview eval windows have unique titles. The previously frontmost
  app is verified restored after every task and again after cleanup.

## Allowed before the measured pass

Read-only accessibility probes of Notes, Preview, Safari and System Settings
(label names, window titles, palette), plus read-only setup verification. Any
mismatch between a probe and a frozen label is reported as a pre-registered
label risk; the steps themselves are not rewritten to chase a number.

## Pre-registered expectations (one pass, no retries, no re-runs)

| id | family | task | steps | expected | main risk |
| --- | --- | --- | --- | --- | --- |
| E1–E8, E10 | Finder/TextEdit | unchanged from tasks.json | 29 | pass (all) | measured 9/10 (35/36) in wave 17: E1–E8, E10 all pass; E8 fixed by scoped reset, E10 after E9 refusal |
| E9 | Finder | close the Finder window | 2 | pass (uncertain: refused with empty AXTitle twice, waves 15 and 17) | bound-window title read after `cmd+w`; the honest `WindowMismatch` refusal is the known alternative |
| E2r | Finder (memory) | E2 replay | 3 | pass, reused | flow library survives |
| E11 | Notes | open Notes, click Search, type `skyfall` | 3 | pass | search field AX label (`Search` / `Search field` / `搜索`) |
| E12 | Notes | open scratch note, focus editor, type a line | 4 | pass (medium) | title mirrored in list/editor must stay unique or refuse |
| E13 | Preview | Markup toolbar toggle on then off | 3 | pass (medium) | Markup button label/state (`Show/Hide Markup Toolbar`, `标记`) |
| E14 | Preview | cmd+i inspector open then close | 3 | pass | inspector panel counts as tree change |
| E15 | Safari | click local `Open details` link, then `Back to home` | 3 | pass | AXLink coordinate click on local file page |
| E16 | Safari | click `Toggle panel` twice | 3 | pass | button label + web area tree change |
| E17 | System Settings | General → About (read-only) | 3 | pass (medium) | sidebar labels; deep/slow AX tree |
| E18 | System Settings | Displays → Appearance (read-only) | 3 | pass (medium) | same; ends on Appearance |
| E19 | Finder multi-file | click `one.txt`, cmd+a, cmd+delete | 4 | pass (medium) | AXSelected must surface for all three cells |
| E20 | Finder multi-file | click `one.txt`, cmd+a, cmd+d | 4 | pass (medium) | same, plus duplicate labels appearing |

Predicted aggregate: **20/20 tasks, 69/69 steps**, 0 model calls, 0 replans,
0 stale clicks, 0 restore failures. Conservative floor: **16/20 tasks,
59/69 steps** (the known E9 window-read refusal plus at most one clean refusal
per new app family; the frozen labels are not adjusted after the fact). E19/E20
restore `batch/` before each task; System Settings restores Appearance before
E17/E18; the ten original tasks keep their shared-state progression untouched.

## Stop rules

- Console locked (`CGSSessionScreenIsLocked`) or session unreadable after the
  bounded wake wait → stop and report, no retries.
- One pass only; a failed task is reported as measured, with its failure
  surface.
