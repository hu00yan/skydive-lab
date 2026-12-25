# Wave 8 pre-registration — offline fixes for the wave-10 failure surface

Written before the next live re-run. The 10 task instructions and their 36
steps are unchanged (`results/skyfall-live-eval/tasks.json`).

## What changed (offline)

1. **`editable area` resolves by role when the document has text
   (`harness/skyfall_agent.py`).** A TextEdit editor with content in it is
   labelled with the document text (`Wave4 line one`), so the label-only
   fallback could not match `editable area`. When the pruner declines and no
   label matches, `unique_label_choice` now maps the synthetic editor query
   (`editable area` / `text area` / `editor` / `文本区域`, and the field
   variants) to the matching role: one editor is taken; several are narrowed
   by keyboard focus, then the frontmost window, then the largest one; a
   remaining tie is refused as ambiguous. The pruner is still consulted first.
2. **Open step for a windowless app (`harness/driver_macos.py`).**
   - `CtypesAX.front_pid()` asks NSWorkspace (`NSWorkspace.sharedWorkspace
     .frontmostApplication`) first and falls back to the CGWindow list, so an
     app with no windows can still be the frontmost process.
   - `MacDriver.activate()` still activates by AppleScript and verifies the
     frontmost app. When the app has no standard window and activation did not
     take, it now opens a window with `open -a <app>` and verifies again
     (`window_opened: true` in the receipt). Live read-only repro on this Mac:
     after closing Finder's last window, `tell application id
     "com.apple.finder" to activate` returned 0 and System Events said
     `Finder`, while `MacDriver.frontmost()` stayed `River Pilot` and Finder
     had no standard windows; `open -a Finder` created a window (`Recents`)
     and made Finder frontmost.
3. **Scratch document reset between tasks (`harness/skyfall_setup.py`,
   `results/skyfall-live-eval/run_live_eval.py`).** New
   `restore_document(spec, driver)` rewrites the declared file state and
   closes/reopens the one plain-text scratch document (discarding unsaved
   edits), then verifies the editor is empty. `verify_document` now flags a
   non-empty scratch document. The runner calls it before every task after
   the first; Finder windows and the flow library are left alone (E10 still
   measures the zero-window Finder state left by E9, and E2r still reuses the
   recorded flow).

Offline suite state: `harness` **352/352**, pipeline `tests` 17/17,
`cua_policy` 38/38, and the frozen 36-step snapshot stays **34/36 landed,
0 wrong, 2 refused** (the two scroll steps).

## Pre-registered expectations for the next re-run

| id | wave 10 | expected next | reason |
| --- | --- | --- | --- |
| E1 | pass | pass (2/2) | unchanged |
| E2 | pass | pass (3/3) | unchanged |
| E2r | pass (memory) | pass (3/3, reused) | flows are not cleared between tasks |
| E3 | pass | pass (4/4) | unchanged |
| E4 | pass | pass (5/5) | unchanged |
| E5 | pass | pass (3/3) | unchanged |
| E6 | fail (1/3, doc left non-empty by E5) | pass (3/3) | document reset before E6 empties scratch.txt; role-based editor focus; Chinese unicode type + read-back |
| E7 | pass | pass (5/5) | unchanged |
| E8 | pass | pass (3/3) | unchanged |
| E9 | pass | pass (2/2) | unchanged |
| E10 | fail (0/3, windowless Finder not frontmost) | pass (3/3) if `open -a Finder` creates its window and `cmd+n` leaves two windows with mirrored `绿色` sidebar rows, else clean refusal | windowless open creates one window; mirrored-row tie-break picks the frontmost window |

Predicted aggregate: **10/10 tasks, 36/36 steps**, 0 model calls, 0 replans,
0 stale clicks, 0 restore failures. Conservative floor: **9/10, 34/36** (E6
or E10 landing on the clean refusal branch). The `绿色` tie inside one window
must still refuse, and a non-empty scratch document must be refused by setup
before the next task starts.
