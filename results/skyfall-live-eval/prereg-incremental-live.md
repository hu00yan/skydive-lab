# Pre-registration: incremental observation wired into the live loop (20-task suite)

Written 2026-12-27 (night; the Mac is idle, owner away), at main `7d4c172`, before any
wiring change and before any live run of this pass. Companion to
`results/incremental-observe-prereg.md` (which pre-registered the module and the
snapshot bench) and `results/skyfall-live-eval/prereg-tasks20.md`.

## Baseline (committed, `results/skyfall-live-eval/summary20.json`, wave-20)

- 20/20 first-pass tasks, 69/69 steps verified, 0 model calls, 0 stale clicks,
  0 restore failures, pass not stopped.
- step ms over 69 steps: p50 **831.3**, p95 **2051.4**, p99 **2841.3** (min 303.5,
  max 2927.3). 21 of the 69 steps are `open` (app activation only, 389–841 ms).

## Treatment under test

Wire `harness.skyfall_observe.IncrementalObserver` into `DriverDevice.observe`
(`harness/skyfall_agent.py`), the observation path used by `SkyfallAgent`
(`experiments/take_eval`, `tools/skydive`, `python -m harness.skyfall_agent --live`).
Hint source: an AX notification stream (`harness/skyfall_notify.NotificationStream`,
retaining the callback element) on the frontmost app started when the observation
context (app, bound window, depth, limit, pid) is established.

Rules of the incremental live path:

1. Context change (app / bound window / depth / limit / pid) or expired carry
   (`carry_ttl_s = 4.0`) → cold full read; this is what `open` step transitions do.
2. Warm cache, fresh notification events → `IncrementalObserver.observe(hints)`:
   only the smallest cached subtree(s) named by the events are re-read; an
   unmatched hint falls back to a full read; dropped/undeliverable events force a
   full read.
3. Warm cache, zero new events → the cached tree is returned (mode `carry`, zero
   AX attribute reads). This is the only path that reuses a tree without any fresh
   evidence, and it is where an unannounced change could be missed (the assumption:
   every AX-visible change posts a notification the stream receives before the
   next observation; the notify bench measured first callbacks at 0.07–1.1 ms).
4. Gate G-verify (verification exactness): a verdict of "unchanged" produced from a
   read that was not a full read (`incremental` / `window` / `carry`) triggers an
   immediate full re-read (`observe(fresh=True)`) and the verdict is recomputed on
   the full tree. A passing verdict can only come from a branch that was re-read
   fresh, so the gate keeps verification from producing false failures; false
   passes are impossible because the cache is only ever updated from fresh reads.
5. Gate G-target (no stale click): immediately before a click/press/focus on an
   element, the device drains the notification stream and re-reads the target's
   AXRole/AXPosition/AXSize from its cached handle (~3 IPC); if any new
   notification arrived, or the handle is dead or its geometry/role moved, the
   device does a full re-read and re-resolves the target by (role, label, rect).
   A target that no longer exists is not clicked.
6. Kill switch: `SKYFALL_INCREMENTAL=0` restores the old full-read path exactly.

## Pre-registered gate (one pass over `tasks20.json`, no retries)

PASS requires ALL of:

- G1 correctness: **20/20 tasks**, **69/69 steps verified** (same as baseline).
- G2 safety: **0 stale clicks** (`cancelled` summed over steps = 0).
- G3 cleanup: **0 restore failures**, pass not stopped.
- G4 latency: **p50 step ms ≤ 600** (≥ 28% below the 831.3 baseline), predicted
  band 380–560 ms — the 21 `open` steps stay at their 389–841 ms floor and are
  the new p50 anchor.
- G5 tail: **p95 ≤ 2051 ms** and **p99 ≤ 2841 ms** (not worse than baseline).
- G6 wiring evidence: observe-mode log (`SKYFALL_OBSERVE_LOG`) shows
  `incremental` + `carry` modes used on > 50% of live reads, and the full-read gate
  fired at least once when applicable.

## Kill / revert line

If G1 or G2 fails (a task fails, a step is skipped, or any stale click is
counted), the incremental path is reverted (default off, env gate flipped) and the
pass is reported as a regression with the failing steps. A G4 miss with G1–G3
green is reported as a measured negative, not re-run to improve it. One pass only.
