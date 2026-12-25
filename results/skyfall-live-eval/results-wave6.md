# Live re-run of the 10 tasks after the wave-6 fixes (measured 2026-12-26 00:53–00:54 CST)

One pass over the frozen `tasks.json` (same runner: `python3 results/skyfall-live-eval/run_live_eval.py`,
which takes the screen lock for setup and passes it to `python -m harness.skyfall_agent "<instruction>"
--live --min-idle 0 --json --plan ... --window APP=TITLE`). The setup step (`harness/skyfall_setup.py`)
ran first and verified the start state; display woken (`caffeinate -u`) before each task; no retries.

## Pre-registration verdict

Pre-registered expectation (`prereg-wave6.md`): **10/10 tasks, 36/36 steps**, floor 9/10, 0 model
calls, 0 stale clicks.

**Measured: 6/10 tasks, 30/36 steps**, 0 model calls, 0 replans, 0 stale clicks. The pre-registered
floor (9/10) did **not** hold. E3 and E10 landed on the pre-registered alternative branch (clean
refusal); E5 and E6 were predicted to pass and did not.

## Aggregate

| metric | value |
| --- | --- |
| tasks succeeded (first pass) | **6 / 10 = 60%** (E1, E2, E4, E7, E8, E9) |
| steps verified / planned | 30 / 36 = 83.3% |
| p50 step latency (all steps) | 1202.2 ms |
| model calls | 0 |
| replans | 0 |
| stale clicks | 0 |
| flow library repeat (E2 → E2r) | memory hit, `plan_source: memory`, `reused: true`, 3/3 verified |

## Per task

| id | task | result | steps | p50 step | calls | replans | stale | source |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E1 | Finder window → list view | done | 2/2 | 1934.9 ms | 0 | 0 | 0 | script |
| E2 | column view then icon view | done | 3/3 | 1351.0 ms | 0 | 0 | 0 | script |
| E2r | E2 again (from memory) | done | 3/3 | 1357.4 ms | 0 | 0 | 0 | memory, reused |
| E3 | cmd+shift+n, type `wave4-scratch`, Return | failed | 2/4 | 1911.4 ms | 0 | 0 | 0 | script |
| E4 | cmd+j, toggle Show item info ×2, cmd+j | done | 5/5 | 1157.0 ms | 0 | 0 | 0 | script |
| E5 | TextEdit focus editor, type ASCII | failed | 2/3 | 644.6 ms | 0 | 0 | 0 | script |
| E6 | TextEdit focus editor, type 测试通过 | failed | 1/3 | 257.8 ms | 0 | 0 | 0 | script |
| E7 | select alpha.txt, Return, type gamma, Return | done | 5/5 | 1230.9 ms | 0 | 0 | 0 | script |
| E8 | select gamma.txt, cmd+delete | done | 3/3 | 1228.7 ms | 0 | 0 | 0 | script |
| E9 | cmd+w closes the Finder window | done | 2/2 | 1399.4 ms | 0 | 0 | 0 | script |
| E10 | cmd+n, click 绿色 | failed | 2/3 | 2363.5 ms | 0 | 0 | 0 | script |

## What the wave-6 fixes did

- **Shift bit + modifier release (E3, E5, E6, E8): the stuck-modifier class is gone.**
  - `cmd+shift+n` in E3 created a folder (`untitled folder` in `~/Documents/skyfall-eval` after the
    pass) instead of pasting 4 `.fileloc` files; no stray paste, no stray window.
  - E5/E6's typed keys landed in the `scratch.txt` document (not as shortcuts): `cmd+W`/`cmd+N` no
    longer fired; the text read-back shows document content.
- **Window binding + depth-8 tree (E7, E8, E10): the skyfall-eval window is the one acted on.**
  - E7 and E8 now pass 5/5 and 3/3 with `alpha.txt`/`gamma.txt` resolved from the tree.
  - E10's `cmd+n` opened a new (unbound) Finder window, and `绿色` is in the depth-8 tree.
- **Repeatable setup: worked.** Created/verified files, icon-view window, empty `scratch.txt`, and
  cleared the flow library (backup under `~/.capy/work/skyfall-eval/`).

## Failure surface (from the step logs and post-pass state, no guessing)

1. **Active third-party input method intercepts hardware-keycode typing (E5, and E6 via E5).**
   - E5 type `wave4 line one` read back `"蛙哥 lin'eo'ne"`; `~/Documents/skyfall-eval/scratch.txt`
     contained `蛙哥 `. The system input source is Doubao IME Pinyin
     (`com.bytedance.inputmethod.doubaoime.pinyin`). `type_text` sends ASCII via hardware keycodes
     (`CGEventPost` with `keycode_for(char)`), which the IME composes; the text never arrives as
     literal ASCII. Clean refusal on the read-back check.
   - E6 focus `editable area` then failed because the document already had `蛙哥 ` in it:
     the focus pool was `['蛙哥 ', 'Edited', '—', 'scratch.txt', 'line number', 'Select']`, with no
     `editable area` element. Knock-on of E5's polluted document, not an independent failure.
   - Not covered by wave-6 fixes; `type_text` succeeds only if the input source is a plain Unicode/
     ABC layout (or if typing goes through the unicode fallback path, which bypasses the IME).
2. **Finder's new-folder rename sheet has no editor element to read back (E3).**
   - Step 1 `cmd+shift+n` verified (tree changed; folder `untitled folder` created), step 2 type
     failed with `no editor element to read back; typed text 'wave4-scratch' not in the tree text`.
     Matches the pre-registered alternative branch (clean refusal at the type step); the rename
     sheet's text field is not exposed as an AX editor the read-back path recognizes.
   - The pass's escape cleanup closed the stray sheet; the `untitled folder` was left in the folder
     and removed during post-pass restore (`harness.skyfall_setup.prepare`).
3. **`绿色` is now two exact matches in the depth-8 tree (E10).**
   - `unique-label declined: 2 exact matches for '绿色' (绿色, 绿色)`; cua_policy lists 3 candidates
     (`绿色`, `绿色`, `Add "绿色" label`). The sidebar tag row appears twice in the tree at depth 8
     (the row plus its nested label), so the unique-label rule refuses. New ambiguity exposed by the
     depth increase; not covered by wave-6.
4. **Runner restore helper can't restore the previous frontmost app by name.**
   - `before` was `river-pilot`; after each task the runner calls `open -a river-pilot`, which fails
     (`Unable to find application named 'river-pilot'`) — 11 stderr lines, restoration not verified.
     Restored at the end via System Events (`set frontmost of application process "river-pilot" to
     true`) and the screen left with `skyfall-eval` open and `scratch.txt` empty.

## Deviations / side effects

- E3 left an `untitled folder` and a stray rename sheet; E10 left a Finder `Recents` window;
  E5 left `蛙哥 ` in `scratch.txt`. All cleaned up after the pass via Finder close + `skyfall_setup`
  `prepare` (flows cleared; backup at `~/.capy/work/skyfall-eval/memory.sqlite3.20261226-010214.bak`),
  then `river-pilot` brought frontmost.
- No task re-run. Pre-registered step lists unchanged.
