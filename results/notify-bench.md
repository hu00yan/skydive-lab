# AX notification stream — measured 2026-12-25 (Asia/Shanghai)

Target: Finder window `Hybrid Folder`, change = AXPress on the view radio. 26 notification names registered; coalescing quiet 6.0 ms; timeout 1.0 s. Run started 2026-12-25T06:18:49Z.

## Latency (measured)

| arm | trials | verified | excluded | missed | latency p50 | p95 | min | max | burst end p50 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| main (app+window, cap 256) | 24 | 24 | 0 | 0 | 0.139 ms | 0.845 ms | 0.073 ms | 1.072 ms | 0.351 ms |
| capped (cap 16) | 6 | 6 | 0 | 0 | 0.088 ms | 0.287 ms | 0.078 ms | 0.287 ms | 0.299 ms |
| app-only | 4 | 4 | 0 | 0 | 0.141 ms | 0.206 ms | 0.073 ms | 0.206 ms | 0.429 ms |

## Coalescing and the capped buffer (measured)

| arm | raw callbacks p50 | p95 | min | max | burst span p50 | stored p50 | dropped | one burst per change |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| main | 9 | 9 | 5 | 15 | 0.217 ms | 9 | 0 | False |
| capped | 5 | 15 | 5 | 15 | 0.221 ms | 5 | 101 | False |
| app-only | 9 | 15 | 5 | 15 | 0.288 ms | 9 | 0 | False |

AXPress call duration p50: 104.471 ms (the app-side work happens inside this call; the latency above is measured from its return).

Stray bursts between trials in the main arm: [54, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1] (the first is activity before the timed window; the 1s are a trailing callback that arrives after the 6 ms quiet window and is therefore a second burst — see P3). Extra bursts beyond one per change: 13.

Registration: 156 accepted, 26 refused (window5:AXApplicationActivated, window5:AXApplicationDeactivated, window5:AXApplicationHidden, window5:AXApplicationShown, window5:AXFocusedUIElementChanged, window5:AXFocusedWindowChanged, window5:AXLayoutChanged, window5:AXMenuClosed…).

## Poll baseline

Full tree read (`driver.elements`, depth 12, limit 3000): [1664.0, 1288.9, 1310.5] ms → p50 1310.5 ms. At a 0.4 s poll interval the derived detection latency is 1510.5 ms mean (1710.5 ms at an unlucky phase) — **derived** from the measured read cost, not a live poll run.

## Prediction check

| check | result |
| --- | --- |
| `P1_p50_in_range` | PASS |
| `P1_p50_below_prior_13ms` | PASS |
| `P1_p95_le_25ms` | PASS |
| `P2_zero_missed` | PASS |
| `P3_one_burst_per_change` | FAIL |
| `P3_burst_events_median_in_range` | FAIL |
| `P3_burst_span_p50_le_10ms` | PASS |
| `P4_cap_drops_but_detects` | PASS |
| `P5_app_only_receives` | PASS |
| `P5_some_refused` | PASS |
| `P6_read_p50_in_range` | PASS |

Per-trial raw rows are in `results/notify-bench.json`.
