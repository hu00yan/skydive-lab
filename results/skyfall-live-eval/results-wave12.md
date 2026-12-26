# Wave-20 live pass on tasks20.json — measured (skydive-lab, 2026-12-26)

One clean pass over the frozen 20-task suite `tasks20.json` (20 tasks / 69
steps, 21 runs incl. E2r). Code measured: `main` at `a749b62` for every task;
no segment was interrupted, no task was resumed or run twice. Pre-registration:
`prereg-tasks20.md` (per task) and `prereg-wave12.md` (pass-level expectation,
written before the run).

## Procedure

Runner `python3 results/skyfall-live-eval/run_live_eval.py --tasks tasks20.json`
in one call (background, unbounded). `session readable after wake: True`;
frontmost before pass `desktop`. Setup verified before E1 (scratch folder,
one Finder window `skyfall-eval` in icon view, empty `scratch.txt`, flow
library cleared, Preview/Safari lab windows created, Notes scratch and Settings
Appearance pane present). `caffeinate -d -i` held the display; the runner woke
it with `caffeinate -u` before each task and restored the previous frontmost
app after each task. Total agent wall time 89.5 s.

## Pre-registration outcome

- Pre-registered: **20/20 tasks, 69/69 steps** (21 runs incl. E2r). Conservative
  floor: **18/20 tasks, 64/69 steps**.
- Measured: **20/20 tasks (100%), 69/69 steps (100%)**. Both floors held.
  Zero-cost invariants held: 0 model calls, 0 replans, 0 stale clicks,
  0 restore failures, 0 stopped passes. p50 step 831.3 ms.

## Per-task results

| id | task | result | steps | p50 ms | calls | replans | stale | src |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E1 | Finder list view | done | 2/2 | 1875.3 | 0 | 0 | 0 | script |
| E2 | column then icon view | done | 3/3 | 1397.7 | 0 | 0 | 0 | script |
| E2r | E2 again (memory) | done | 3/3 | 831.3 | 0 | 0 | 0 | memory, reused |
| E3 | create folder wave4-scratch | done | 4/4 | 1460.9 | 0 | 0 | 0 | script |
| E4 | toggle Show item info, close panel | done | 5/5 | 1364.1 | 0 | 0 | 0 | script |
| E5 | type into scratch.txt | done | 3/3 | 599.9 | 0 | 0 | 0 | script |
| E6 | type Chinese text | done | 3/3 | 581.1 | 0 | 0 | 0 | script |
| E7 | rename alpha.txt to gamma | done | 5/5 | 1431.1 | 0 | 0 | 0 | script |
| E8 | move gamma.txt to Trash | done | 3/3 | 1464.4 | 0 | 0 | 0 | script |
| E9 | close the Finder window | done | 2/2 | 2927.3 | 0 | 0 | 0 | script |
| E10 | new Finder window, green tag | done | 3/3 | 1265.2 | 0 | 0 | 0 | script |
| E11 | Notes search `skyfall` | done | 3/3 | 840.9 | 0 | 0 | 0 | script |
| E12 | Notes scratch note, type a line | done | 4/4 | 497.0 | 0 | 0 | 0 | script |
| E13 | Preview markup toolbar show/hide | done | 3/3 | 640.3 | 0 | 0 | 0 | script |
| E14 | Preview inspector open/close | done | 3/3 | 741.3 | 0 | 0 | 0 | script |
| E15 | Safari details link + back | done | 3/3 | 661.5 | 0 | 0 | 0 | script |
| E16 | Safari toggle panel x2 | done | 3/3 | 681.5 | 0 | 0 | 0 | script |
| E17 | Settings General -> About | done | 3/3 | 1096.5 | 0 | 0 | 0 | script |
| E18 | Settings Displays -> Appearance | done | 3/3 | 1187.0 | 0 | 0 | 0 | script |
| E19 | batch: select all, Trash | done | 4/4 | 1331.5 | 0 | 0 | 0 | script |
| E20 | batch: select all, duplicate | done | 4/4 | 1346.2 | 0 | 0 | 0 | script |

Aggregate: **20/20 = 100% tasks, 69/69 = 100% steps, p50 step 831.3 ms,
0 model calls, 0 replans, 0 stale clicks, 0 restore failures**. Flow repeat
E2 -> E2r passed from memory (reused). Cleanup closed the pass's Preview and
Safari windows; no restore failures.

## How the four wave-18 failures were cleared (from the run logs)

- **E9** — step 1 `key cmd+w` verified via the live window list (bound window
  closed after key); 2/2.
- **E13** — step 1 `click Markup` resolved to the View menu item
  `Show Markup Toolbar` and was pressed with `AXPress`; step 2 hid it again.
  Both steps verified as "tree changed, menuitem:'Show Markup Toolbar' still
  present (confidence 0.50)" — the weakest verification in the pass (the
  menu item label stays in the AXMenuBar pool either way).
- **E15** — depth-10 Safari read; step 1 `link:'Open details'` gone after the
  action, step 2 `link:'Back to home'` gone after the action (0.90 each).
- **E17** — step 1 `click General`: "pointer click unchanged; AXPress verified:
  button:'General' is gone after the action (0.90)"; step 2 `About` 0.90.
- **E18** — step 1 `Displays` 0.90; step 2 `Appearance` verified as "tree
  changed, button:'Appearance' still present (confidence 0.50)".

## What remains

- No task failed in this pass. The only soft spots are the two 0.50-confidence
  verifications (E13 both steps, E18 step 2), where the verification rests on
  the tree having changed rather than on the item disappearing; a stronger
  check would confirm the toolbar/pane state rather than presence of the menu
  item or button label.
- Single run, warm machine state; this pass does not measure cold-start or
  a different foreground app at pass start (frontmost was `desktop`).
