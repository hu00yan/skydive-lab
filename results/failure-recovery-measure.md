# Failure recovery — first measurement (2026-12-29, 00:30–01:05 +08)

Code: `harness/skyfall_recover.py` + `SkyfallAgent._recover` (`harness/skyfall_agent.py`).
Design: `docs/failure-recovery.md`. Unit tests: 82 agent tests green (3 new).

## 10-task slice (no regression)

`results/skyfall-live-eval/tasks.json` → `runs-slice10-recover/`: **11/11 done**, every
step verified (E1–E10 + E2r), step p50 541–2465 ms, 0 model calls, 0 replans, 0 stale.
E10 is the `绿色` tag row below the fold as originally written: done 3/3, recovered by the
`scroll` alternative (`tree changed, text:'绿色' still present (0.50) (scrolled into view)`).

## macbench known-failing classes (2 replayed)

`results/macbench-recover-check.json` (`--only 054,031`, free planner).

| task | result | what happened |
| --- | --- | --- |
| 031-finder-tag-file | FAIL (25.0 s) | the planner's plan ended with `focus command input` (a Terminal element that is not in the Finder pool); recovery ran (`recovery: alternative axpress failed; alternative retype failed`) and gave up honestly — nothing to undo, the target does not exist in this app |
| 054-finder-toggle-pathbar | FAIL (10.9 s, status done) | never reached recovery: the plan said `click View; click Show Path Bar`, the menu resolution picked **Hide Path Bar**, and that click was accepted at confidence 0.50 (`tree re-read: tree changed, menuitem:'Hide Path Bar' still present`). A false-positive verification upstream of recovery, not a failed step |

So of the two leftovers replayed, neither is a step that recovery could flip: one is a
planner target that does not exist, the other an over-confident acceptance of the wrong
menu item. The class it does recover is the clipped/no-op style failure (E10 tag row,
`axpress` on a dead pointer click — unit-tested).
