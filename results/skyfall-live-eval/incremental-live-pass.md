# Incremental observation in the live loop — 20-task pass (2026-12-27)

Pre-registration: `results/skyfall-live-eval/prereg-incremental-live.md` (written before
the wiring pass). Baseline: wave-20 `results/skyfall-live-eval/summary20.json` at
`09ef43b`. Treatment pass artefacts: `summary20-incremental.json`, `runs20-incremental/`,
observe-mode log at `~/.capy/work/skyfall-inc-live-observe.jsonl` (128 rows).
One pass, no retries. Ran at night with the Mac idle (HID idle ~5900 s at start) under the
`screen` lease (holder `skydive-inc-live`).

## Verdict against the pre-registered gate: FAIL (reverted to opt-in)

| gate | criterion | measured | verdict |
| --- | --- | --- | --- |
| G1 correctness | 20/20 tasks, 69/69 steps | **19/20 tasks, 68/69 steps** (E9 failed, see below) | FAIL |
| G2 safety | 0 stale clicks | 0 | PASS |
| G3 cleanup | 0 restore failures, not stopped | 0, not stopped | PASS |
| G4 latency | p50 ≤ 600 ms | **712.4 ms** | FAIL |
| G5 tail | p95 ≤ 2051, p99 ≤ 2841 | 1927.7, 1990.3 | PASS |
| G6 wiring | incremental+carry > 50% of reads | 68/128 = 53% | PASS |

Per the kill line the incremental path is now **off by default**
(`incremental_default()` is True only with `SKYFALL_INCREMENTAL=1`); the live loop is
byte-for-byte the baseline path when the switch is unset.

## Numbers (69 steps, live, same task file `tasks20.json`)

| metric | baseline (09ef43b) | incremental pass | change |
| --- | ---: | ---: | ---: |
| tasks | 20/20 | 19/20 | −1 |
| steps verified | 69/69 | 68/69 | −1 |
| stale clicks | 0 | 0 | — |
| restore failures | 0 | 0 | — |
| p50 step ms | 831.3 | **712.4** | −14.3% |
| p95 step ms | 2051.4 | 1927.7 | −6.0% |
| p99 step ms | 2841.3 | 1990.3 | −30.0% |
| steps < 500 ms | 12 / 69 | 17 / 68 | +5 |
| model calls | 0 | 0 | — |

Per action type (median ms, baseline → incremental):
`open` 737.0 → 675.3 (21 steps, unchanged floor);
`click` 1397.7 → 1282.8 (24);
`key` 1364.1 → 840.5 (14);
`type` 496.6 → 449.8 (6);
`focus` 705.8 → 687.5 (3).

## Why the latency gain fell short of the 338 ms prediction

Of 128 live observations in the pass:

| mode | count | median ms | what it was |
| --- | ---: | ---: | --- |
| carry (0-read reuse) | 50 | — | warm cache, no notification since the last read |
| incremental | 18 | 37.9 | notification-hinted branch re-read |
| fallback | 30 | 486.5 | hint could not be applied cheaply → full read |
| cold | 30 | 481.8 | first read of a task, or an app switch (`open` step) |

17 of the full reads were `observe(fresh=True)` calls from the exactness gates, and 5
`key` steps recorded `tree changed after key (full re-read)` — i.e. the post-action read
was a `carry` (the retargeted app posted no notification for that key), verification
failed, and the gate re-read the whole tree. Cold + fallback + gate = 77 of 128 reads
were still full reads, so the step table only moved ~14%.

Fallback causes on this suite: Finder's view switch replaces the whole file area, so the
hinted subtree is > 34% of the cached tree (the branch-share cap deliberately chooses a
full read there); destroyed-element hints resolve to large parents; and window list
changes from `AXWindowCreated` on panel/notes windows fall back to a full read.

## E9 failure (and the bug it exposed)

E9 is `open Finder; key cmd+w` (close the bound window). It failed with
`step 1 key failed: tree unchanged after key`. Root cause in the new gate, not in the
observer: after `cmd+w` closed the bound window, `_run_key`'s post-read raised
`WindowMismatch` (correct), which the pre-existing handler turns into a verified
"bound window closed after key". With incremental enabled the first post-read was a
`carry` (tree unchanged), the exactness gate then called `observe(fresh=True)`, and that
raised `WindowMismatch` — but the gate caught it as `full = None` and fell through to
"tree unchanged", overwriting the correct closed-window verdict.

Fixed after the pass: the gate now treats a `WindowMismatch` whose bound window is
confirmed gone (`_bound_window_closed()`) as a verified close, in both `_run_key` and
`_verify_for`. Unit suites green after the fix (harness 608/608, cua_policy 38/38).
The pass is **not** re-run; the pre-registered kill line stands and the feature stays
opt-in.

## Code (all opt-in, default behavior unchanged)

- `harness/skyfall_observe.py`: `selected` parity with `flatten` (Wave-12 added
  `AXSelected`), hint resolution deduped/per-window, branch-share cap (default 0.34) with
  fallback full read, `IncrementalObserver(branch_share=...)`.
- `harness/skyfall_notify.py`: `NotificationStream(retain=True)` retains callback
  elements (CFRetain) for post-callback hint matching, `release_retained()`.
- `harness/skyfall_agent.py`: `DriverDevice(incremental=True)` — notification-hinted
  incremental reads, `carry` on no-event, cold on context/TTL, full-read gate
  (`observe(fresh=True)`), target freshness probe before click/press/focus (`_refresh_target`),
  `SKYFALL_OBSERVE_LOG` per-read JSONL; `SkyfallAgent` verification gates refetch a full
  tree when the last read was not exact; `incremental_default()` is env opt-in.
- `harness/tests/test_skyfall_live_observe.py`: 9 tests (carry, incremental branch,
  unannounced-change gate, dropped-event fallback, app switch, target relocation, gone
  target not clicked, selected parity, kill switch).

## Dated correction

The first smoke (3 trials, before the branch-share cap) measured 7.1–8.5 s post-action
reads because every unmatched hint re-read all roots. `observe` now stops at the first
fallback and the cap keeps a full read ≤ 0.9 s; the smoke was re-run and the pass used the
fixed code. This is recorded here rather than editing the earlier snapshot numbers.
