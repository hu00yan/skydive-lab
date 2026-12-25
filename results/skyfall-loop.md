# The event-driven loop: barge-in and re-read verification

`harness/skyfall_loop.py` is the orchestrator the local Skydive runs on: a
change event (capture diff or AX notification) triggers one tree read, the
deterministic pruner decides first with the on-device model only where it
declines, a newer event cancels any pending action, and the action is verified
by re-reading the tree. Everything is injected (`source`, `observe`, `policy`,
`act`, `verify`, `clock`), so the loop is exercised on a fake event stream
before any live run.

## Pre-registration (written before the simulated run)

2026-12-25, before `experiments/skyfall_loop_sim.py` was executed. Baseline is
lane 3's frozen Test 4 protocol (36 trials: 24 show, 6 cancel, 6 move; holds
60–300 ms; move delta (+140, +40) px). Virtual time; notification delivery 13 ms,
tree read 8 ms, click delivery 6 ms, pruner 0.2 ms, on-device model latency
N(210, 90) ms clipped to [120, 420], seed 20261225.

Predictions (simulated; NOT the Mac measurement):

| arm | p50 reaction (show trials) | p95 | stale clicks | verified | cancellations |
| --- | ---: | ---: | ---: | ---: | ---: |
| `loop-pruner` | 25–45 ms | ≤ 60 ms | 0 | 24/24 | 0–2 |
| `loop-model` | 210–270 ms | 350–600 ms | 0 | 24/24 | 4–9 |

Reasoning: the pruner arm reads + decides in ~8 ms after the 13 ms notification;
the model arm's p50 is one model decision plus the reads, so it sits near the
209 ms measured on-device latency. Cancel/move trials whose hold lands inside a
model decision are cancelled at the gate and re-decided from the newer tree;
that re-decision doubles their latency, which is what pushes the p95 up while
keeping the stale count at zero. The pruner arm usually clicks before the hold
can land, so nearly every hold becomes a no-op after the click.

## Result

Run: `PYTHONPATH=. python3 experiments/skyfall_loop_sim.py --out results/skyfall-loop-sim.json`
(seed 20261225). **Basis: simulated (virtual time), not a Mac measurement.**

| arm | show hits | stale | verified | cancelled | p50 | p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `loop-pruner` | 24/24 | 0 | 36/36 | 0 | 27.2 ms | 27.2 ms |
| `loop-model` | 24/24 | 0 | 32/32 | 8 | 239.6 ms | 386.5 ms |

Every prediction held: the pruner arm sits in 25–45 ms with zero cancellations
(it clicks before any hold lands), and the model arm's p50 is one on-device
decision plus the reads (239.6 ms) with p95 above the 300 ms bar because the 8
barge-in trials pay for a second decision. Zero stale clicks in both arms; every
action was confirmed by the post-act tree re-read (`unverified = 0`).

What this does and does not show:

- It shows the loop's gates behave as specified on an event stream: the 8
  cancellations are decisions that were aborted after the tree they were based
  on had already been superseded, and none of them reached `act`.
- It does not replace the live pass. The 13/8/6 ms constants and the model
  latency curve are the previously measured numbers, not fresh readings; the
  tree read here is a list copy, not an AX walk. The Mac number comes from the
  reaction harness once the console is available.

## Interface (for the live harness)

- Source: anything with `poll() -> list[Change]`; `Change.at` on the loop clock.
  Ready-made: `ListSource`, `QueueSource` (push from a listener thread),
  `CompositeSource` (capture + AX), `StreamSource` (cursor over
  `NotificationStream.changes` or `CaptureStream.events`; the stream must still be
  pumped by its own run loop between polls).
- `observe() -> list[Element]`, `act(Action)` (the driver verb), `policy` with
  `.choose(query, elements) -> Choice` (`harness.policy.Policy`), and
  `verify(before, after, choice) -> Verdict` (default: tree digest + target gone).
- `confirm(choice) -> bool` is the optional fast pre-commit sanity check (e.g.
  the capture diff says nothing moved since the snapshot).
- `run_once()` processes what is due now; `run(seconds)` is the sleep-poll loop.
  `stats()` reports p50/p95 reaction, cancellations, verification and errors.

Tests: `python3 -m unittest harness.tests.test_skyfall_loop` (19 cases, fake
stream + fake clock, no GUI, no model bundle).
