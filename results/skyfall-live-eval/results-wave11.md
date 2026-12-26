# Wave-18 live pass on tasks20.json — measured (skydive-lab, 2026-12-26)

One pass over the frozen 20-task suite `tasks20.json` (20 tasks / 69 steps,
21 runs incl. E2r). Code measured: `main` at `a97d425` for the first segment
(E1–E11) and at `bf2f486` for the resumed segment (E12–E20). No task was run
twice. Pre-registration: `prereg-tasks20.md` (per task) and `prereg-wave11.md`
(pass-level expectation, written before the run).

## Procedure note (honest record)

The pass started at 10:30 CST with setup verified, `session readable after wake:
True`, frontmost before pass `Capy`. The first tool call that owned the runner
was cut off by a 120 s command timeout while E12 was starting: E1–E11 had
finished and E12's plan file had just been written, so E12 had no result (its
only action was activating Notes). The pass was resumed once at E12 with the
same per-task plumbing (document reset, prepare_state, wake, agent CLI, restore
frontmost) and completed E12–E20; nothing already recorded was re-measured.

## Pre-registration outcome

- Pre-registered: **20/20 tasks, 69/69 steps**. Conservative floor: **16/20
  tasks, 59/69 steps**.
- Measured: **15/20 tasks (75%), 60/69 steps (87.0%)**. The step floor held
  (60 >= 59); the task floor did **not** hold (15 < 16). Zero-cost invariants
  held: 0 model calls, 0 replans, 0 stale clicks, 0 restore failures, 0
  stopped passes.

## Per-task results

| id | task | result | steps | p50 ms | calls | replans | stale | src |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E1 | Finder list view | done | 2/2 | 1832.4 | 0 | 0 | 0 | script |
| E2 | column then icon view | done | 3/3 | 1430.1 | 0 | 0 | 0 | script |
| E2r | E2 again (memory) | done | 3/3 | 840.1 | 0 | 0 | 0 | memory, reused |
| E3 | create folder wave4-scratch | done | 4/4 | 1384.2 | 0 | 0 | 0 | script |
| E4 | toggle Show item info, close panel | done | 5/5 | 1302.3 | 0 | 0 | 0 | script |
| E5 | type into scratch.txt | done | 3/3 | 590.4 | 0 | 0 | 0 | script |
| E6 | type Chinese text | done | 3/3 | 566.7 | 0 | 0 | 0 | script |
| E7 | rename alpha.txt to gamma | done | 5/5 | 1363.5 | 0 | 0 | 0 | script |
| E8 | move gamma.txt to Trash | done | 3/3 | 1444.7 | 0 | 0 | 0 | script |
| E9 | close the Finder window | **failed** | 1/2 | 716.1 | 0 | 0 | 0 | script |
| E10 | new Finder window, green tag | done | 3/3 | 1272.2 | 0 | 0 | 0 | script |
| E11 | Notes search `skyfall` | done | 3/3 | 4341.1 | 0 | 0 | 0 | script |
| E12 | Notes scratch note, type a line | done | 4/4 | 4824.7 | 0 | 0 | 0 | script |
| E13 | Preview markup toolbar | **failed** | 1/3 | 1733.5 | 0 | 0 | 0 | script |
| E14 | Preview inspector open/close | done | 3/3 | 685.3 | 0 | 0 | 0 | script |
| E15 | Safari details link + back | **failed** | 1/3 | 841.0 | 0 | 0 | 0 | script |
| E16 | Safari toggle panel x2 | done | 3/3 | 660.0 | 0 | 0 | 0 | script |
| E17 | Settings General -> About | **failed** | 1/3 | 409.3 | 0 | 0 | 0 | script |
| E18 | Settings Displays -> Appearance | **failed** | 1/3 | 418.4 | 0 | 0 | 0 | script |
| E19 | batch: select all, Trash | done | 4/4 | 1532.9 | 0 | 0 | 0 | script |
| E20 | batch: select all, duplicate | done | 4/4 | 1364.8 | 0 | 0 | 0 | script |

Aggregate: **15/20 = 75% tasks, 60/69 = 87.0% steps, p50 step 1096.1 ms,
0 model calls, 0 replans, 0 stale clicks, 0 restore failures**. Flow repeat
E2 → E2r passed from memory (reused). Cleanup closed the pass's Preview and
Safari windows; Notes and System Settings windows were left open (setup's
created flags were lost with the interrupted first call).

## Failure surface (from the run logs, not guessed)

- **E9** — step 1 `key cmd+w`: `WindowMismatch: bound window 'skyfall-eval' is
  not open in 'Finder'; open windows are ['']`. The key **had executed**: the
  post-key observation had no window left to read, and the agent recorded that
  refusal as the step failing. Fixed after the pass in `bf2f486`
  (`_run_key` verifies a close against the app's live window list;
  `MacDriver.bound_window_open`). Live-probed once after the pass on a scratch
  Finder window (`e9-verify`, not an eval task): `done`, 2/2 steps, reason
  `bound window closed after key`. E9's pass result stays failed.
- **E13** — step 1 `click Markup`: Preview's accessible pool has no markup
  control at all: `['View', 'zoom out', 'zoom to actual size', 'zoom in',
  'highlight', 'Remove Background']`. The frozen query `Markup` /
  `Show Markup Toolbar` / `标记` is not an element label on this macOS.
- **E15** — step 1 `click Open details`: Safari's observed pool was only the
  default-browser prompt and chrome: `['Make Safari your default browser? ',
  ..., 'Make Safari Default', 'Close the "make Safari your default browser"
  banner', 'show sidebar', 'Tab Group picker']`; no web-area labels. E16, the
  next task on the same page, found `Toggle panel` and passed 3/3.
- **E17 / E18** — step 1 `click General` / `Displays`: `observe:
  OverflowError('cannot convert float infinity to integer')` while reading
  System Settings at depth 10 / limit 800: an AXPosition/AXSize value is ±inf
  and `CtypesAX.attr` casts to int (`harness/driver_macos.py`, point/size).

## What remains

1. Preview (E13): find the real markup control label or drop the toolbar step.
2. Safari (E15): dismiss/ignore the default-browser banner, or confirm the
   web-area read is stable (E16 shows it can be).
3. System Settings (E17/E18): guard non-finite AX geometry in the driver.
4. E9 is fixed offline and probe-verified; it needs one measured pass to count
   (the frozen 36-step snapshot stays 34/36, 0 wrong, 2 refused).
