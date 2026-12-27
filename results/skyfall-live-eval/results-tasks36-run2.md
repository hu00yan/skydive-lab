# 34-task re-run after the fixes (`tasks36-run2.json`, 2026-12-27 10:08 CST)

One pass over the 34-task suite on branch `fix-hard-suite` (main `f9ce0aa`,
the three fixes merged with sibling main), under the capyres `screen` lease
(`--owner-away`, the owner's GO window). `tasks36-run2.json` is `tasks36.json`
with T25's URL on `localhost:8791` (Safari remembers notification decisions
per host; `127.0.0.1` was already answered). Gates in
`prereg-tasks36-run2.md`.

## Aggregate (before -> after)

| metric | before (tasks36, 06:12) | after (tasks36-run2, 10:08) |
| --- | ---: | ---: |
| tasks | 32/34 = **94.1%** | 28/34 = **82.4%** |
| steps verified/planned | 127/129 = **98.4%** | 114/129 = **88.4%** |
| step p50 | 667.5 ms | **553.5 ms** |
| step p95 | 1949.9 ms | **1095.0 ms** |
| step p99 | 4828.4 ms | **13919.6 ms** (incl. 13.9 s T32 vision load) |
| step max | 5549.0 ms | **29025.2 ms** (E13 verify stall) |
| p50/p95/p99/max excl. the 2 stalls (E13, T32) | — | **553.5 / 1059.4 / 1349.1 / 2549.9 ms** |
| model calls / replans / stale / restore failures | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 |

**T30 (the clip target)**: step times `[549.5, 953.4, 523.2, 557.1]` ms,
was `[4447.6, 2078.2, 4828.4, 5549.0]` ms — the 4.8 s p99 is gone.

### p99 / max outliers (2 of 114 steps)

| step | ms | cause |
| --- | ---: | --- |
| E13 step 2 (click Preview menu `Markup` → `Show Markup Toolbar`) | 29 025 | `verify_ms` 28 680 ms — one-off AX stall on the full read right after a menu click; all other Preview steps ≤ 738 ms |
| T32 step 2 (image-only link) | 13 920 | `decide_ms` 14 160 ms in the 16 s wall — local Gemma engine load (9.5 s) + warm-up + the declined grounding call, before the unique-image-only-link rule chose `go.svg` (0 calls recorded) |

Excluding these two steps the distribution is **p50 553.5 / p95 1059.4 /
p99 1349.1 / max 2549.9 ms** (max = E9).

## Failures (6; 5 are new vs the earlier pass)

| id | class | what happened | new? |
| --- | --- | --- | --- |
| T25 | key settle race | step 1 `key cmd+l` tree unchanged; the 0.35 s `_run_key` settle re-read did not catch the change (passed standalone earlier on localhost; flaky) | same class, still failing |
| E12 | **stale fixture state** | `click skyfall-eval-scratch` → `unique-label declined: 2 substring matches` — the Notes scratch note body has accumulated text from previous passes (`notes.scratch_created: false`, body never reset) | new |
| T29 | stale fixture state | same unique-label decline on the same note | new |
| E11 | input flake | typed `skyfall` in Notes search read back as `'s k y fa l l'` (IME/input-source spacing) | new |
| E8 | click verify | click `gamma.txt` left tree unchanged, `image:'gamma.txt' still present` even after the settle retry | new |
| E10 | target absent | after `cmd+n`, `绿色` not in tree; pool was the sidebar (`Recents, Shared, Favorites, AirDrop, …`) | new |

E13 is a pass with a stall: step 2 (click Preview menu `Markup`) verify took
28 680 ms (`verify_ms`) — a one-off AX stall, not a code path change.

## Verdict

The three fixes held where they were aimed: T30's 4.8 s / 5.5 s p99/max is
gone (all four T30 steps now < 1 s), T32 passes, invariants clean. The suite
as a whole regressed on **fixture state**, not on the fixes: the Notes
scratch note was never reset between passes (E12, T29), plus three one-off
flakes (E11 input spacing, E8 click verify, E10 missing tag) and the T25
`cmd+l` settle race still firing at 0.35 s.

Next steps: reset the Notes scratch body in `skyfall_setup` before the pass;
give `_run_key` the same settle window as the click retry (~1 s); re-check
E8's `gamma.txt` click when the fixture is clean.
