# 34-task hard suite + failure study — pre-registration (written offline, 2026-12-27)

Frozen before the measured pass for `tasks36.json`. It keeps the 20-task
`tasks20.json` suite byte-identical (E1–E20 plus the E2r repeat, 69 steps) and
appends fourteen tasks (T21–T34, 60 steps) aimed at the failure modes seen in
earlier waves: dialogs/popups, rename fields without text, slow UI, scrolling,
resized windows, permission cards, thin AX trees (Calculator, Solo Arcanum
webview), vision-needed targets and Chinese input.

Total: **34 first-pass tasks, 129 steps** (35 runs incl. E2r). Twelve of the
fourteen new tasks are deliberately hard (T21–T32).

## New fixtures and prepared state

- `setup.files` adds `safari-lab/{alert,notify,vision}.html`, `go.svg`, the
  three new links on `index.html` (`Alert lab`, `Notify lab`, `Vision lab`),
  and `scroll-lab/item-01.txt` … `item-40.txt` + `zulu-target.txt` (41 files).
- `setup` also sets `safari_reset: "reopen"` (close Skyfall-lab Safari windows
  and reopen the index), `lab_server` (a loopback HTTP origin on
  `127.0.0.1:8791` serving `safari-lab`, started in setup and stopped at
  cleanup) and `scroll_lab` (a list-view Finder window resized to 748×300).
- New `prepare_state` handlers in `run_live_eval.py`:
  `finder-eval` (rebuild files, icon view on skyfall-eval),
  `finder-list` (rebuild files, list view on skyfall-eval),
  `finder-scroll` (rebuild files, list view on scroll-lab, resized),
  `safari-index` (close Skyfall-lab Safari windows and reopen index).
- Offline check: all 35 plans parse through `plan_step_from_dict`, and the
  harness suite is green.
- Pre-pass spot checks (not counted in the measured pass): the four new
  prep-state helpers ran once; the T25 permission flow ran once against
  loopback origin **8792** (a different port from the pass's 8791 so the
  8791 notification permission stays fresh). That spot check failed at the
  last step (`Don’t Allow`: tree re-read unchanged after the pointer click),
  so T25 is predicted to fail at its final step for the same timing reason.

## Allowed before the measured pass

Read-only accessibility probes of the new fixtures and the read-only setup
verification. Any mismatch between a probe and a frozen label is reported as a
pre-registered label risk; the steps are not rewritten after freezing.

## Pre-registered expectations (one pass, no retries)

The first 20 tasks carry the per-task expectations of `prereg-tasks20.md`
(measured 20/20, 69/69 steps at wave 20, main 7d4c172).

| id | failure mode | steps | expected | main risk |
| --- | --- | ---: | --- | --- |
| T21 | thin AX tree (Calculator) | 5 | pass | Add may not change the tree; AXPress-vs-pointer |
| T22 | thin AX tree (Calculator) | 6 | pass | Multiply may not change the tree |
| T23 | webview AX (Solo Arcanum) | 3 | pass | webview captures the pointer click; label carries a count |
| T24 | dialog (Safari JS alert) | 4 | pass | alert is an in-window group; button is `Close`, not `OK` |
| T25 | permission card (notifications) | 6 | **fail at step 5** (predicted from the 8792 spot check) | prompt dismissal is slower than the tree verify read; AXPress fallback on the just-dismissed element |
| T26 | sheet (Go to Folder) | 4 | pass | after Return the bound window title becomes `archive`; `key` may verify via the bound-window-closed branch |
| T27 | rename field, list view | 5 | pass | rename sheet exposes no readable editor in list view |
| T28 | rename field + Chinese | 5 | pass | CJK typing through the input source switch |
| T29 | Chinese input (Notes) | 4 | pass | note row label may carry the body text; editor focus |
| T30 | scrolling + resized window | 4 | pass | pruner does not filter clipping; scroll must place the target inside the 748×300 window |
| T31 | slow UI (System Settings) | 5 | pass | pane transitions, depth-10 sidebar, title follows pane |
| T32 | vision-needed target | 3 | **fail at step 2** | the arrow link has no AX label (no alt text) |
| T33 | Safari navigation (control) | 3 | pass | two same-title pages; back link label |
| T34 | mixed CJK + ASCII input | 3 | pass | input-source switch for a mixed string |

Predicted aggregate: **32/34 tasks (94.1%), 127/129 steps (98.4%)** — the two
expected failures are T32 (target not in AX, 2/3 steps) and T25 (permission-
card timing/verification, 5/6 steps). Conservative floor: **29/34 tasks,
122/129 steps** (up to three additional clean refusals among the untested
hard tasks). Zero-cost
invariants expected to hold: 0 model calls, 0 replans, 0 stale clicks, 0
restore failures, setup verified before the pass.

## Stop rules

- Console locked or session unreadable after the bounded wake wait → stop and
  report, no retries.
- One pass only; every failed task is reported as measured with its failure
  surface (step, state, root-cause class, evidence).
- Code measured: `failures-suite` branch (main 5b89954 + this suite and the
  prep-state helpers), runner `run_live_eval.py --tasks tasks36.json`.
