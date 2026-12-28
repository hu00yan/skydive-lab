# Wave-21 live pass on `tasks36.json` — 34-task hard suite + failure analysis (skydive-lab, 2026-12-26)

> Historical pass. Both failures it records were fixed and re-measured the
> next day (T25 5/5 consecutive in `a549269`; T32 3/3 in `4f04679`; the
> 2026-12-28 run-15 pass reached 33/34 with E10 the only miss, `0136d4c`).
> See `docs/skydive-results.md` for the current numbers. Exact sources for
> the numbers below are in "Provenance".

One clean pass over the pre-registered 34-task suite `tasks36.json` (35 runs
including the E2r memory repeat; 129 steps). Code measured: `failures-suite`
branch — main **5b89954** plus the suite, the new `prepare_state` helpers and
`prereg-tasks36.md` (commit `c142717`). Runner
`python3 results/skyfall-live-eval/run_live_eval.py --tasks tasks36.json`
(one call, no retries, no re-runs). Pre-pass spot checks (not counted): the
four new prep-state helpers ran once; T25's permission flow ran once against
loopback origin **8792** (not the pass origin 8791) and failed at its last
step.

Setup verified before E1: scratch folder + all new fixtures, one Finder
window `skyfall-eval` in icon view, empty `scratch.txt`, Preview, Safari lab,
Notes scratch, System Settings Appearance; a loopback HTTP origin
`127.0.0.1:8791` served `safari-lab`. `session readable after wake: True`;
frontmost before pass `Safari`. Each task's frontmost app was restored
(0 restore failures); cleanup closed Preview/Safari and stopped the server.

## Pre-registration outcome

- Pre-registered: **32/34 tasks (94.1%), 127/129 steps (98.4%)**, with two
  expected failures: T32 (target not in AX, 2/3) and T25 (permission-card
  timing, 5/6). Floor: 29/34, 122/129.
- Measured: **32/34 tasks (94.1%), 127/129 steps (98.4%)** — exactly the
  pre-registered aggregate and both expected failures. The 20-task base
  remained saturated (**20/20 first-pass, 69/69 steps** incl. E2r); the
  earlier 20-task suite is unchanged in behaviour.
- Zero-cost invariants held: 0 model calls, 0 replans, 0 stale clicks, 0
  restore failures, 0 stopped tasks.

## Aggregate

| metric | value |
| --- | --- |
| tasks succeeded | **32 / 34 = 94.1%** (base 20/20 + E2r; new T-suite 12/14; hard 12 10/12) |
| steps verified / planned | **127 / 129 = 98.4%** |
| step latency p50 / p95 / p99 / max | **667.5 / 1949.9 / 4828.4 / 5549.0 ms** |
| model calls / replans / stale clicks | 0 / 0 / 0 |
| restore failures / stopped | 0 / none |

## Per-task results (new tasks; E1–E20 + E2r all done, 69/69)

| id | mode | result | steps | p50 ms | max ms | wall s |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| T21 | thin AX (Calculator 7+8) | done | 5/5 | 375.5 | 1451.3 | 3.96 |
| T22 | thin AX (Calculator 9×6) | done | 6/6 | 336.8 | 728.6 | 3.35 |
| T23 | webview (Solo Arcanum log ×2) | done | 3/3 | 740.7 | 814.5 | 2.65 |
| T24 | dialog (Safari JS alert) | done | 4/4 | 587.9 | 659.0 | 2.63 |
| T25 | permission card (notifications) | **failed** | 5/6 | 577.5 | 685.9 | 4.42 |
| T26 | sheet (Go to Folder) | done | 4/4 | 1328.3 | 1945.9 | 5.54 |
| T27 | rename field, list view | done | 5/5 | 1457.8 | 1949.9 | 6.96 |
| T28 | rename + Chinese | done | 5/5 | 1431.0 | 1953.5 | 6.86 |
| T29 | Chinese input (Notes) | done | 4/4 | 523.2 | 859.2 | 2.92 |
| T30 | scroll + resized window | done | 4/4 | 4828.4 | 5549.0 | 16.08 |
| T31 | slow UI (System Settings chain) | done | 5/5 | 1074.9 | 1562.2 | 5.83 |
| T32 | vision-needed target | **failed** | 2/3 | 656.5 | 656.5 | 2.49 |
| T33 | Safari navigation (control) | done | 3/3 | 536.4 | 649.9 | 2.11 |
| T34 | mixed CJK + ASCII input | done | 3/3 | 657.4 | 659.1 | 2.39 |

## Failures (both recorded as measured)

| class | failures | task / step | what happened | evidence |
| --- | ---: | --- | --- | --- |
| **timing** | 1 | **T25 step 5** (`click "Don’t Allow"`) | After the prompt appeared, the pointer click produced no tree change; the verify read still showed the button (confidence 0.80). The loop then sent **Escape** to close the "stray panel", i.e. it closed a permission card instead of the task accepting it. | `runs36/T25.json`: log line `step 5 click failed: Don’t Allow: tree re-read unchanged; button:'Don’t Allow' still present (confidence 0.80)`, followed by `closed a stray panel left open by the failed step (escape)`. Prompt tree taken pre-pass: `text 'This website would like to send you notifications in Notification Center.'`, `button 'Don’t Allow'`, `button 'Allow'`. |
| **target not in AX** | 1 | **T32 step 2** (`click "arrow link"`) | On `vision.html`, the arrow link is `<a><img src=go.svg></a>` with no alt/aria label; the AX tree only exposes `Plain details link` and `Back to home`, so the deterministic policy declined with no model/vision fallback. | `runs36/T32.json`: `deterministic declined: no link matches 'arrow'; the pool has ['Plain details link', 'Back to home']`. Pre-pass read of the same page had the same pool and no image-link element. |
| observation miss | 0 | — | — | — |
| stale | 0 | — | — | — |
| planning | 0 | — | — | — |
| verification | 0 | — | — | — (but 18/127 verified steps rest on 0.50 confidence tree-changed checks) |

### The single worst case — T25 (permission card)

5 of 6 steps verified (`open`, `cmd+l`, URL type read back, Return, `Ask
notifications`), then the final `Don’t Allow` click found the tree unchanged
and the action was reported failed. The post-failure cleanup then sent Escape,
which dismissed the card. This is the pass's only state left behind by a
failure, and it is a permission card — the one dialog the loop must not
silently dismiss. The same pause before clicking is the discriminator: a
post-pass diagnostic (fresh origin 8793) clicked `Don’t Allow` 300 ms after
the prompt appeared and the prompt vanished immediately at the same
coordinates, so the failing path is the click landing while the card is still
presenting (its observed rect is not settled). The failure is not a policy
miss: the element was selected correctly.

### Worst-case latencies

- Global step distribution: p50 667.5 ms, p95 1949.9 ms, **p99 4828.4 ms**,
  **max 5549.0 ms** (n = 127 measured step durations).
- Worst task by far: **T30** (scrolling a resized 748×300 Finder list with 41
  files). Its three targeted steps took 4447.6 ms (`item-03.txt` click),
  4828.4 ms (`scroll -40`) and 5549.0 ms (`zulu-target.txt` click). The AX
  read is the cost: `observe_ms` 2078 / 2602 ms and `verify_ms` 2152 / 2755 ms
  on the two clicks, because the bound window exposes all 41 file rows
  (262 elements) on every read.
- Next: E9 step 1 2896.7 ms, E17 step 1 2038.1 ms, T28 step 1 1953.5 ms,
  T27 step 1 1949.9 ms, T26 step 1 1945.9 ms. Everything else is below
  1.9 s.

## Soft spots (verified, but weakly)

18 of 127 verified steps carry `tree changed, <target> still present
(confidence 0.50)`: E11 1, E13 2, E16 2, E18 2, E8 1, T21 4, T22 5, T25 4,
T31 2. For Calculator (T21/T22) the changed tree is only the display value,
so the verification cannot distinguish "7 + 8 = 15" from any other display
change; it only proves something in the window moved.

## Three fixes with the largest expected gain

1. **Cut the bound-tree read cost for large lists (T30).** Clip AX nodes to
   the bound window's visible rect (the pruner already knows the rect) and do
   not walk children that fall below the fold; or reuse the observe read
   inside one step. 262-element reads cost 2.1–2.6 s each and put three
   T30 steps at 4.4–5.5 s; a visible-only read would cut the suite p99 from
   4.8 s and also stop a below-fold element from being chosen by name.
2. **Make permission cards a settled, first-class state (T25).** After a
   click resolves to a modal/card element, poll the tree for a bounded settle
   (e.g. 120–300 ms) before declaring it unchanged, and keep the AXPress
   fallback for elements that expose AXPress; never send Escape to dismiss a
   permission card — leave the card, report it as blocked, and only use the
   card's own buttons. This addresses both the failed step and the risky
   cleanup that followed it.
3. **Give unlabeled visual targets an accessible name or a fallback label
   (T32).** For an image-only link/button, derive a label from `alt` /
   `aria-label` / `title` / `img src` before the deterministic policy; if
   absent, send the crop to the on-device grounder as an explicit
   `vision-needed` route. The page is otherwise fully in AX; only the arrow
   link is missing.

## Honest limits

- One pass, one machine, warm state; no retries. The two failures are single
  observations (T25 is reproducible only in the two prompt attempts; one
  post-pass diagnostic succeeded), so its timing class is a diagnosis from
  the discriminator, not a repeated measurement.
- The new tasks use the same scripted-plan → deterministic-policy path as the
  20-task suite (0 model calls); no LLM planner was exercised.
- The TCC permission card was seen separately during probing (`Capy` wants to
  control `Safari`, owned by UserNotificationCenter) and was dismissed with
  **Don't Allow** — not part of the measured pass, recorded here because it
  confirms the "permission card" mode is a system-window class outside the
  bound app tree.

## Provenance

Measured at skydive-lab main `5b89954` plus the suite commit `c142717`
(`tasks36.json` + `prereg-tasks36.md`). Numbers are recorded in:

| number | results file | commit |
| --- | --- | --- |
| 32/34 tasks, 127/129 steps; step p50/p95/p99/max 667.5 / 1949.9 / 4828.4 / 5549.0 ms; 18/127 weak-confidence steps | `results/skyfall-live-eval/results-wave13.md`, `summary.json` | `f39c41c`, `370d588` |
| T25 failure evidence (step 5 click unchanged then Escape) | `results/skyfall-live-eval/runs36/T25.json` | `f39c41c` |
| T32 failure evidence (image-only link absent from AX) | `results/skyfall-live-eval/runs36/T32.json` | `f39c41c` |
| 20-task base 20/20, 69/69 steps | `results/skyfall-live-eval/prereg-incremental-live.md` | `55070c1` |
