# Incremental observation — snapshot measurement (2026-12-26)

Pre-registration: `results/incremental-observe-prereg.md` (written before the module and
the bench existed). Code: `harness/skyfall_observe.py`, tests
`harness/tests/test_skyfall_observe.py` (17 tests), bench `experiments/observe_bench.py`,
raw output `results/observe-bench.json`.

## What was built

`IncrementalObserver` keeps the last read accessibility tree as a cache of nodes keyed by
their AX element handles. Given `ChangeHint`s (notification name + the element it fired
on, or a window title) it re-reads only the smallest cached subtree containing that
element, or only the named window, splices the fresh branch into the cache and returns
`Element`s for everything else from the cache. Untouched Elements keep their cached
`handle`, so a following click addresses the same AX element. A hint that matches no
cached node and no cached ancestor falls back to a full read (`mode="fallback"`);
`observe(None)` on a warm cache is a full read (`mode="full"`); a cold cache reads
everything. Reading rules, emitted nodes and `meta` are the ones `driver_macos.flatten`
uses, so the cold read equals the full read it replaces.

## Measurement: snapshot, not live

The 10-task live suite was **not** re-run from this lane (screen work is serialised and
the live pass belongs to the Captain). Two measured ingredients feed the numbers:

1. **Live read-only calibration** (`calibrate_live_read`, no window raised, nothing
   clicked): one full read of the running Finder's front window — 73 elements,
   1319 attribute IPC calls, 439.3 ms → **0.339 ms per call** on this Mac.
2. **Frozen snapshot replay** (`results/policy-trees.json`: Hybrid Folder 77 elements
   over 148 nodes; rich.rtf 22 elements over 28 nodes) through an in-memory AX backend
   that charges 0.339 ms per call.

| mode | calls | nodes read | nodes kept | modelled ms | (pre-registered) |
| --- | ---: | ---: | ---: | ---: | --- |
| full read, cold (77-el Finder window) | 1193 | 148 | 0 | 698.9 | ≥ 600 calls |
| leaf change (`AXValueChanged`, 1 element) | **12** | 1 | 147 | **10.1** | ≤ 20 calls, ≤ 10 ms |
| branch change (`AXLayoutChanged`, 10-node subtree) | **81** | 10 | 138 | **56.7** | ≤ 110 calls, ≤ 90 ms |
| two windows full read (77 + 22 el) | 1434 | 176 | 0 | 868.2 | — |
| window-only hint on the 22-el window | **245** | 28 | 148 (all of the other window) | **149.7** | ≤ 250 calls, reuse other window |

Parity: the cold read equals `flatten` on both frozen trees element-for-element
(role, label, rect, path, window, actions); `leaf_value_seen` true (a changed value
shows in the returned Elements); 12/12 incremental modes in the tests return trees
equal to a fresh full read. Suite: `harness` 388/388 (incl. 17 new), `cua_policy`
38/38 (frozen 36-step snapshot still 34/36 landed), pipeline `tests` 17/17.

## Pre-registration verdict

- **P1 parity — HIT.** Exact match on the frozen trees and on every incremental test.
- **P2 call cut — HIT.** Leaf 12 calls (1.0% of 1193), branch 81 (6.8%), window-only
  245 on the 22-element window with the 77-element window kept (0 reads).
- **P3 modelled snapshot time — HIT.** 10.1 ms leaf, 56.7 ms branch vs 698.9 ms full.
- **P4 suite p50 — PARTIAL.** Replaying the committed wave-15 step table (main
  `0bf4207`: 8/10 tasks, 33 steps, p50 891.0 ms) with the snapshot ratio (branch/full
  = 0.081 on Finder, 0.172 on TextEdit) and a 150 ms action floor gives a **predicted
  p50 of 338.4 ms** — inside the pre-registered 250–450 ms band and below 500 ms.
  Sub-prediction missed: **20 of 33 steps** land below 500 ms, not 22. The 11 `open`
  steps stay 544–710 ms (activation only, no tree read) and are the new floor; p50
  < 500 ms holds as long as ≥ 17 steps drop below it.
- **P5 fail-safe — HIT.** Unknown hint → `fallback` full read; warm cache with no hint
  → `full` read; both tested.

## Caveats

- The suite p50 is a **model** (measured per-call latency × snapshot call counts applied
  to the recorded wave-15 step table), not a measured live pass. The numbers that are
  measurements are the per-call latency, the call counts, parity, and the test suite.
- The `key`/`type` steps' in-step read split is estimated from the same-task recorded
  `observe_ms` (capped at `step_ms − 150 ms`), because the live run only records the
  observe/verify breakdown for targeted steps.
- Only the changed-branch re-read is implemented; attribute batching
  (`AXUIElementCopyMultipleAttributeValues`) was not tried. It would cut even a full
  read but is a separate change.
- Wiring into the live path (the observer needs a hint source: the existing
  `skyfall_notify.NotificationStream` element/notification pair, or the loop's event
  `Change`) is not done in this lane; `hint_from_change` / `hints_from_notify` map the
  existing event types to `ChangeHint`.

## Next (for the live pass)

1. Wrap `DriverDevice.observe` so that it passes the pending hint(s) and the bound
   window name to `IncrementalObserver.observe(hints, window=...)`, and falls back to
   `None` when no notification is pending.
2. Run the pre-registered 10-task pass under the screen lock with that wiring; measure
   the p50 step (predicted 338 ms) and the step count below 500 ms (predicted 20/33).
