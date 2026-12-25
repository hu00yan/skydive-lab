# Live re-run of the 10 tasks after the wave-7 fixes (measured 2026-12-26 01:31–01:32 CST)

One pass over the frozen `tasks.json` (same runner: `python3 results/skyfall-live-eval/run_live_eval.py`,
which takes the screen lock for setup and passes it to `python -m harness.skyfall_agent "<instruction>"
--live --min-idle 0 --json --plan ... --window APP=TITLE`). Console unlocked, idle ~36 min; setup
verified the start state first; display woken (`caffeinate -u`) before each task; frontmost app
restored and verified after every task; no retries.

## Pre-registration verdict

Pre-registered expectation (`prereg-wave7.md`): **10/10 tasks, 36/36 steps**, floor 9/10, 34/36,
0 model calls, 0 replans, 0 stale clicks, 0 restore failures.

**Measured: 8/10 tasks, 31/36 steps.** The pre-registered floor (9/10) **did not hold**. E3 and E5
passed on the predicted branch (the two main wave-7 fixes worked live); E6 and E10 failed, both at
their first non-open step / open step. The zero-cost invariants held: 0 model calls, 0 replans,
0 stale clicks, 0 restore failures, setup verified.

## Aggregate

| metric | value |
| --- | --- |
| tasks succeeded | **8 / 10 = 80%** (E1, E2, E3, E4, E5, E7, E8, E9; E6 and E10 failed) |
| steps verified / planned | 31 / 36 = 86.1% |
| p50 step latency (all steps) | 1093.5 ms |
| model calls | 0 |
| replans | 0 |
| stale clicks | 0 |
| restore failures | 0 (10 restores verified, 0 failed) |
| flow library repeat (E2 → E2r) | memory hit, `plan_source: memory`, `reused: true`, 3/3 verified |

Note on the aggregate: the runner's `successes / tasks` counts the 10 first-pass tasks (E1, E2, E3,
E4, E5, E6, E7, E8, E9, E10), excluding E2r the repeat. Per-task first-pass result is E1, E2, E3,
E4, E5, E7, E8, E9 done (8), E6, E10 failed (2).

## Per task

| id | task | result | steps | p50 step | calls | replans | stale | source |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E1 | show skyfall-eval Finder window in list view | done | 2/2 | 1695.0 ms | 0 | 0 | 0 | script |
| E2 | column view then icon view | done | 3/3 | 1217.9 ms | 0 | 0 | 0 | script |
| E2r | E2 again (from memory) | done | 3/3 | 1167.8 ms | 0 | 0 | 0 | memory, reused |
| E3 | create folder `wave4-scratch` | done | 4/4 | 1257.4 ms | 0 | 0 | 0 | script |
| E4 | toggle Show item info ×2, close panel | done | 5/5 | 1093.5 ms | 0 | 0 | 0 | script |
| E5 | type `wave4 line one` into scratch.txt | done | 3/3 | 566.4 ms | 0 | 0 | 0 | script |
| E6 | type Chinese text into scratch.txt | failed | 1/3 | 679.5 ms | 0 | 0 | 0 | script |
| E7 | rename alpha.txt to gamma | done | 5/5 | 1204.5 ms | 0 | 0 | 0 | script |
| E8 | move gamma.txt to Trash | done | 3/3 | 1142.2 ms | 0 | 0 | 0 | script |
| E9 | close the Finder window | done | 2/2 | 1147.8 ms | 0 | 0 | 0 | script |
| E10 | open new Finder window, show green tag | failed | 0/3 | — | 0 | 0 | 0 | script |

## What the wave-7 fixes did

- **IME-proof ASCII typing (E5): verified live.** The receipt shows
  `input_source: previous com.bytedance.inputmethod.doubaoime.pinyin → selected
  com.apple.keylayout.ABC (switched: true)`, then `input_source_restored: ok: true` back to Doubao
  Pinyin. The typed text landed as `wave4 line one` (read back `Wave4 line one`, see note below),
  3/3 steps verified.
- **Rename-sheet tree verification (E3): verified live.** Step 2 type verified `read back
  'wave4-scratch'`; step 3 Return verified `tree changed after key`; the folder `wave4-scratch`
  was created in `~/Documents/skyfall-eval`. 4/4 steps verified, no refusal.
- **Frontmost restore: verified every task.** 0 restore failures across the pass (restore by
  bundle id verified with `frontmost()`; e.g. after E1 `TextEdit → river-pilot via bundle`).
- **Mirrored-row `绿色` tie-break (E10): not exercised.** E10 stopped at step 0 (`open`), so the
  duplicate-tag disambiguation was never reached; that fix stays unit-tested/snapshot only.

## Failure surface (measured, no guessing)

1. **E6 — `focus editable area` unavailable once the document has text (1/3).**
   `step 1 focus failed: editable area: deterministic declined: no element matches 'editable
   area'; the pool has ['Wave4 line one', 'Edited', '—', 'scratch.txt', 'line number', 'Select']`.
   This is a direct knock-on of E5: the pass keeps one TextEdit document, E5 leaves `Wave4 line one`
   in `scratch.txt`, and with a non-empty document the synthetic `editable area` label is no longer
   produced (the AXTextArea's label is now its content). The prereg predicted E6 pass assuming
   `scratch.txt` would be empty again; setup only runs once at pass start, not between tasks. The
   Chinese unicode-fallback itself was never reached.
2. **E10 — `open Finder` fails after E9 closed the last Finder window (0/3).**
   `step 0 open failed: 'Finder' is not frontmost after activate (frontmost 'River Pilot')`.
   Root cause verified in a read-only repro after the pass: with Finder holding 0 windows,
   `tell application id "com.apple.finder" to activate` returns 0 and System Events reports
   `Finder`, but `MacDriver.frontmost()` (NSWorkspace/AX `front_pid`) still reports `River Pilot`,
   so the activation verification fails and times out (3.6 s). Reproduced with
   `MacDriver(allow_foreground=True, min_idle=0).activate('Finder')` → `{'frontmost': False}`,
   `frontmost() == 'River Pilot'`. This is a sequencing interaction with E9, not the `绿色` tie.
3. **Observation (not a failed step): E5 read back `Wave4 line one` with a capital W.**
   TextEdit auto-capitalises the first sentence; the verification is case-insensitive so the step
   passed and the text is present. The receipt also shows `unicode_fallback: 2` (the two spaces,
   which have no keycode mapping) — routed correctly. If exact-case typing matters later,
   auto-capitalisation is a TextEdit behavior, not an input-source leak (the earlier IME garbage
   `蛙哥 lin'eo'ne` is gone).

## Deviations / side effects

- E3 left the `wave4-scratch` folder, E5 left `Wave4 line one` in `scratch.txt`, and E9/E10 left
  Finder without its window. Post-pass cleanup (same as the wave-6 pass): `skyfall_setup.prepare`
  under the screen lock reset the folder (alpha.txt, beta.txt, empty scratch.txt, archive/;
  `wave4-scratch` removed), cleared the flow library (backup
  `~/.capy/work/skyfall-eval/memory.sqlite3.20261226-014336.bak`), reopened the icon-view Finder
  window and empty scratch.txt; `river-pilot` was brought frontmost and verified. No task re-run.
