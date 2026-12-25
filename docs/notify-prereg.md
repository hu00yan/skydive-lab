# Pre-registration: AX notification stream (2026-12-25, written before the live pass)

Scope: `harness/skyfall_notify.py` (AXObserver stream, coalesced changes) and
`experiments/notify_bench.py` (latency + reliability). No paid calls, TextEdit
and Finder only, the screen lock is held only while measuring.

Target: Finder, window "Hybrid Folder", change caused by an `AXPress` on the
view radio (`list view` / `icon view`), alternating, 24 main trials. The radio
handles are resolved before each trial; timing starts immediately before
`AXUIElementPerformAction` and ends at the first callback's `perf_counter`
timestamp. The bench pumps the CFRunLoop the instant the action returns (it does
NOT go through `driver.press`, which sleeps 150 ms after pressing).

Prior measured (2026-12-24, `results/notify-vs-poll.json`): first callback
13.2 ms / 13.0 ms after AXPress on the radio (n=2); ~100 raw callbacks in ~3 ms
per view flip; 72 registrations accepted, 12 refused; full tree read 928.3 ms
p50. **Re-read of that run:** the 13 ms was measured from the end of
`driver.press`'s 150 ms sleep, so the callbacks were queued during the sleep and
13 ms is our own pump-restart overhead — an upper bound, not the kernel
delivery. That is a prediction to falsify, not a fact to reproduce.

## Predictions

| id | prediction | checked as |
| --- | --- | --- |
| P1 | first-callback latency p50 in **[0.1, 5] ms**, p95 <= 25 ms — strictly lower than the 13.2 ms upper bound | `main.latency_ms.p50`, `p95` |
| P2 | **0 missed** notifications over verified view flips (1 s timeout) | `main.missed == 0` |
| P3 | every verified flip arrives as one burst; median raw callbacks per burst 20-150; burst span p50 <= 10 ms | `main.burst` |
| P4 | with `cap=16`: a burst still produces one `Change`, stored events are capped at 16, `dropped > 0`, 0 missed flips | `capped.*` |
| P5 | app-level registration alone (`targets=("app",)`) still receives the view-flip burst; the wider 26-name set has some refused registrations | `app_only.*`, `registration` |
| P6 | full Finder tree read (`depth=12, limit=3000`) p50 800-1500 ms; derived poll detection at 0.4 s interval = 200 ms mean wait + read p50 (derived, not measured) | `poll.*` |

Negatives that would count as a failure of the module: a verified flip with no
callback (missed), a change split over more than one burst, or a cap that
suppresses the change entirely.
