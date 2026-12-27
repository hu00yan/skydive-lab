# Three clean 34-task runs after the robustness pass (2026-12-27 11:06–11:24 CST)

Code: main at `afb0528` (robustness pass + TextEdit alert revert) on
`tasks36-run2.json` (T25 on `localhost:8791`), each run under the capyres
`screen` lease with the owner's hand-over, lease released between runs.
Run directories `runs36-run4/`, `runs36-run5/`, `runs36-run6/`; summaries
`summary36-run4.json`, `summary36-run5.json`, `summary36-run6.json`.

## Per-run numbers

| run | tasks | steps | p50 | p95 | p99 | max (T32) | calls / replans / stale / restore |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| run4 | 31/34 = 91.2% | 122/129 = 94.6% | 690.6 ms | 1767.4 ms | 2424.7 ms | 18132.6 ms | 0 / 0 / 0 / 0 |
| run5 | 33/34 = 97.1% | 128/129 = 99.2% | 688.2 ms | 1819.5 ms | 2361.7 ms | 15390.3 ms | 0 / 0 / 0 / 0 |
| run6 | 31/34 = 91.2% | 123/129 = 95.3% | 721.7 ms | 1808.7 ms | 2379.2 ms | 18731.4 ms | 0 / 0 / 0 / 0 |

The max is T32's Gemma engine load + declined grounding call every run
(15.4–18.7 s); the next slowest step is E9 at ~2.4 s in every run. p99
without T32 is ~2.36–2.42 s.

## Flake list over the three runs

| task | runs | why |
| --- | --- | --- |
| **E10** | fail 3/3 | not a flake: the green tag rows sit at y≈806–835 while both Finder windows end at y≈603 (sidebar not scrolled) — the visible clip hides them; the pre-clip pass clicked a phantom coordinate outside the window and the tree happened to change |
| **T25** | fail run4, run6 (pass run5) | run4: after `Return` the page had not loaded yet (tree still index.html, `Ask notifications` missing) — a load-latency race; run6: Safari remembered the `localhost:8791` decision from run5 (`result: denied`, no card) — the fresh-origin precondition is consumed by the first successful pass on that host |
| **T27** | fail run4, run6 (pass run5) | Finder was not in list view in the failing runs (target role `image`, not `field`); the icon click leaves the tree unchanged — the `prepare_state: finder-list` view switch is flaky |
| all other 31 tasks | pass 3/3 | — |

Failures that the robustness pass fixed (were in run2/run3, gone 3/3 here):
E8 (selected no-op), E11 (IME-spaced read-back), E12/T29 (Notes scratch
reset), `cmd+l` settle race (T25 got through step 1 in all three runs).
