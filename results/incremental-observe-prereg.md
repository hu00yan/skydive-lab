# Pre-registration: incremental observation (`harness/skyfall_observe.py`)

Written 2026-12-26 08:50 CST, before the module and the bench existed, at main
`0bf4207` (wave-15 run at `973303c`, the committed `summary.json`: 8/10 tasks,
33/36 steps, p50 step 891.0 ms; 10 targeted steps report `observe_ms` 377–1150 ms and
`verify_ms` 58–923 ms, while `decide_ms` is 0.9–5.5 ms and `act_ms` 153–220 ms).

## Claim under test

A step's latency is dominated by full accessibility-tree reads: every observation
reads every node of the bound window (6 attributes + children + actions + focused
≈ 7–9 IPC round-trips per node). An incremental observation that is told which
element or window changed re-reads only that branch and reuses cached nodes for
the rest, so the p50 step on the frozen 10-task suite falls below 500 ms.

## Protocol

1. Build `harness/skyfall_observe.py` (`IncrementalObserver`, `ChangeHint`,
   `ObserveStats`) + `harness/tests/test_skyfall_observe.py`. No call to it is
   added to the live runner in this lane (the module is a drop-in observation
   path; wiring it into `DriverDevice` is a separate change).
2. Snapshot measurement first (`experiments/observe_bench.py`): replay the frozen
   `results/policy-trees.json` trees (Hybrid Folder, 77 nodes; rich.rtf, 22 nodes)
   through an in-memory AX backend whose per-call latency is the per-IPC cost
   measured read-only on this Mac in the same run. Same call counts as
   `driver_macos.flatten` for a full read (parity asserted).
3. Live measurement later, by the Captain's live pass, one pass, no re-runs.

## Predictions (frozen before the bench is run)

- **P1 parity**: for a cold cache the incremental observer returns the same
  Elements (role, label, rect, actions, window, path, value, focused) as
  `driver_macos.flatten` on the same tree.
- **P2 call cut (snapshot)**: on the 77-node Finder window a full read costs
  ≥ 600 attribute calls; a leaf change (`AXValueChanged` on one element) costs
  ≤ 20 calls (≤ 3% of full); a changed branch of ≤ 12 nodes costs ≤ 110 calls
  (≤ 18% of full); a window-only hint on the 22-node TextEdit window re-reads
  that window only (≤ 250 calls) and reuses every node of the other window.
- **P3 modelled snapshot time**: with the measured per-IPC cost (≈ 0.5–0.8 ms/call;
  the read-only Finder read on this Mac was 462 ms for 78 elements) an incremental
  leaf/branch observation models at ≤ 10 ms / ≤ 90 ms against ≥ 400 ms for the
  full window read.
- **P4 10-task suite p50**: replaying the committed wave-15 step table, applying
  the snapshot incremental/full observation ratio to every full-tree read inside
  a step (targeted steps: recorded `observe_ms` + `verify_ms`; `key`/`type`
  steps: two tree reads), the predicted new p50 step is **250–450 ms**, and
  **22 of the 33 steps land below 500 ms**. The 11 `open` steps (544–710 ms,
  activation only, no tree read) stay above 500 ms; therefore p50 < 500 ms holds
  only if at least 17 of the 33 steps are below 500 ms.
- **P5 fail-safe**: an unknown change hint (element not in the cached tree and no
  cached ancestor) must fall back to a full read (mode `fallback`), never return
  a stale tree; `observe(None)` on a warm cache re-reads everything.

## Kill / negative lines

- If P2 fails (a leaf hint reads more than 20 calls), the incremental path does
  not cut the measured bottleneck and is reported as a negative.
- If the snapshot replay predicts p50 ≥ 500 ms, the 500 ms goal is reported as
  not met by this path and the step decomposition (activation `open` steps at
  540–710 ms) is reported as the new floor.
- No number is re-run to improve it; a single bench run and a single live pass.

## Offline guards that must stay green

`harness` suite (all modules), `cua_policy` 38/38 with the frozen 36-step
snapshot still 34/36 landed, 0 wrong, 2 refused. No edits to existing tests.
