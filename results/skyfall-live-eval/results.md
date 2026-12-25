# Local Skydive wave 4 — live end-to-end evaluation (measured 2026-12-25 23:20–23:21 CST)

> Wave 5 re-run (2026-12-26 00:15 CST): see `results-wave5.md` — 4/10 tasks, 25/36 steps.

One pass over the tasks frozen in `tasks.json` / `prereg.md`, run through
`python -m harness.skyfall_agent "<instruction>" --live --min-idle 0 --json --plan ...`.
The CLI took `~/.capy/locks/screen.lock` itself (no outer flock) for every task;
the display was woken before each task (`caffeinate -u`) because it sleeps
while the console stays unlocked; the console was never locked (`returncode
!= 3` for all 11 runs); the pre-pass frontmost app (Tabbit) was verified
restored after every task.

An earlier first attempt crashed on all 11 invocations before any action:
`screen_lock(args.lock_timeout)` passed a float as the lock *path*
(`TypeError`) — a live-path bug that had never run before. Fixed to
`screen_lock(timeout=args.lock_timeout)` and the pass was run once.

## Aggregate

| metric | value |
| --- | --- |
| tasks succeeded (goal bar >= 80%) | **3 / 10 = 30%** (E1, E2, E9) |
| steps verified / planned (incl. repeat) | 21 / 36 = 58.3% |
| p50 step latency | 634.7 ms (21 verified steps) |
| model calls | 0 |
| replans | 0 |
| stale clicks (barge-in cancels) | 0 |
| flow library repeat (E2 -> E2r) | memory hit, `plan_source: memory`, `reused: true`; not cheaper |

## Per task

| id | task | result | steps | p50 step | calls | replans | stale | verify | source |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E1 | Finder window -> list view | done | 2/2 | 1356.0 ms | 0 | 0 | 0 | 2/2 | script |
| E2 | column view then icon view | done | 3/3 | 576.2 ms | 0 | 0 | 0 | 3/3 | script |
| E2r | E2 again (from memory) | done | 3/3 | 679.3 ms | 0 | 0 | 0 | 3/3 | memory, reused |
| E3 | cmd+shift+n, type `wave4-scratch`, Return | failed | 2/4 | 1306.2 ms | 0 | 0 | 0 | 2/4 | script |
| E4 | cmd+j, toggle Show item info x2, cmd+j | failed | 2/5 | 927.9 ms | 0 | 0 | 0 | 2/5 | script |
| E5 | TextEdit focus editor, type ASCII | failed | 2/3 | 744.7 ms | 0 | 0 | 0 | 2/3 | script |
| E6 | TextEdit focus editor, type 测试通过 | failed | 1/3 | 462.1 ms | 0 | 0 | 0 | 1/3 | script |
| E7 | select alpha.txt, Return, type gamma, Return | failed | 1/5 | 613.2 ms | 0 | 0 | 0 | 1/5 | script |
| E8 | select gamma.txt, cmd+delete | failed | 1/3 | 592.9 ms | 0 | 0 | 0 | 1/3 | script |
| E9 | cmd+w closes the Finder window | done | 2/2 | 1100.7 ms | 0 | 0 | 0 | 2/2 | script |
| E10 | cmd+n, click 绿色 | failed | 2/3 | 1383.3 ms | 0 | 0 | 0 | 2/3 | script |

## Failure surface (from the step logs, no guessing)

1. **E4 -> E7/E8/E10 cascade.** E4's click on the `Show item info` checkbox was
   refused as unverified: `tree re-read unchanged; checkbox:'Show item info'
   still present`. The View Options panel stayed open and was attached to the
   following Finder windows. Every later Finder click ran against that panel's
   elements: E7 `alpha.txt` -> `no element matches 'alpha txt'; the pool has
   ['Always open in icon view', 'Browse in icon view', ...]`, E8 same for
   `gamma.txt`, E10 `绿色` -> same panel pool. One unverified step left the
   screen in a state the next task did not recover from (no per-task reset).
2. **Finder file icons are not in the pruner's `ACTIONABLE` pool.**
   `cua_policy._pruner.ACTIONABLE` does not include `image`; Finder file icons
   are `image` elements with `AXOpen`. So even with the panel closed, a label
   query for `alpha.txt` / `gamma.txt` filtered them out of the pool (the
   `_role_ok` special case for `role=file` shows the intent exists, but a plain
   label query never reaches it).
3. **TextEdit type read-back (E5).** The focus step verified (`editable area`
   has keyboard focus), then `verify_typed` raised `Unsupported: 'editable area'
   exposes no readable AXValue` — `read_text` found no plain-string `AXValue`
   on the text area handle. The type receipt was posted; verification failed,
   and the content that landed in TextEdit went to an `Untitled` document, not
   the scratch file (see contamination below).
4. **E6:** `focus editable area` hit `2 exact matches for 'editable area' ...
   ambiguous` — the deterministic label fallback refused a tie across two
   TextEdit windows (`Untitled`, `Untitled 2`). Refusal is the intended
   behaviour for an ambiguous target; the ambiguity came from the extra docs.
5. **E3:** `type wave4-scratch` after cmd+shift+n verified the key (tree
   changed) but the text was not in the tree, and no `wave4-scratch` folder
   existed afterwards. Same second as the contamination below.

## Contamination observed

At 23:20:56 CST (during E3/E4) a `Pasted 2026-12-25 at 11.20.56 PM.textClipping`
containing `scotch game` HTML appeared in `~/Documents/skyfall-eval` — a paste
of web text into the folder, not something any step script sends. By E6,
TextEdit had documents `Untitled` and `Untitled 2` instead of `scratch.txt`.
Reported as measured; played into E3, E5, E6 and the cascade above.

## Flow library repeat

E2 recorded `skyfall:skylive e2: switch the finder window to column view and
back to icon view`; the immediate re-run E2r planned from the memory layer
(`plan_source: memory`, `reused: true`, flow `uses` 1) and re-verified 3/3
without recording a duplicate. It was **not cheaper**: wall 2.72 s vs 2.66 s
and p50 679 ms vs 576 ms — the plan was a zero-cost script both times, so the
memory hit saved only the record write.

## Defect fixed on the way

`cua_policy._pruner._norm` stripped everything outside `[a-z0-9# ]`, so CJK
queries parsed to an empty token list and the pruner refused. `_norm` now keeps
CJK (`\u3400-\u4dbf`, `\u4e00-\u9fff`). Added
`DeterministicTests.test_cjk_label_is_kept_and_resolves` and updated the
harness test that previously asserted the fallback decided. `cua_policy`
tests 32/32 (36-step snapshot still 34/36, 0 wrong, 2 refused); harness
304/304.
