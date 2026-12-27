# 34-task live pass — run 15 (2026-12-28, 03:53–04:11 +08, clean machine)

`tasks36.json` as shipped, main `59d6329` + the runner's 240 s task budget. Run
`runs36-run15/`, summary `summary36-run15.json`.

| metric | run 15 (with the 240 s budget) | run 14 (60 s CLI default) |
| --- | --- | --- |
| tasks passed | **33 / 34 (97.1 %)** | 32 / 34 |
| steps verified | **128 / 129 (99.2 %)** | 127 / 129 |
| p50 step | 706.1 ms | 687.0 ms |
| p95 | 1696.3 ms | 1629.4 ms |
| p99 | 2427.9 ms | 2463.5 ms |
| max | 58248.5 ms (T32 grounder load) | 5001.2 ms |
| model calls / replans / stale clicks | 0 / 0 / 0 | 0 / 0 / 0 |
| restore failures | 0 | 0 |
| wall, 34 tasks | 195.6 s | 205.3 s |

Every task except E10 is done: T25 6/6, T32 3/3, T26/T27 4/4 and 5/5, E2r 3/3 (no cascade).

## The two things that were not the harness

* **E10** (`skylive E10: … show the green tag`) fails in this task file because the
  `绿色` tag row is below the fold of a new Finder window; the harness refuses to click a
  clipped row rather than guessing. The premise was already changed in
  `tasks36-run3.json`/`tasks36-run6.json` (click the visible `Applications` sidebar row),
  where E10 passes.
* **T32's 58 s step** is the local Gemma grounder loading on a cold page cache (13 s in
  run 13, 58 s here). It is inside the task's verify window, not a retry: the click is
  verified, the whole task took 60.8 s.

## Harness change this pass

`run_live_eval.py` now passes `--budget 240` to the task CLI. Run 14 hit the CLI's 60 s
default foreground budget mid-task on T32 (`ForegroundBusy: foreground budget spent`) and
lost the task; run 15 with the larger budget does not.
