# Live re-run of the 10 tasks after the wave-5 fixes (measured 2026-12-26 00:15–00:16 CST)

One pass over the frozen `tasks.json` (same runner: `python3 results/skyfall-live-eval/run_live_eval.py`,
which calls `python -m harness.skyfall_agent "<instruction>" --live --min-idle 0 --json --plan ...`).
Console was unlocked the whole pass, the display woken (`caffeinate -u`) before each task, the CLI took
`~/.capy/locks/screen.lock` itself. The previous frontmost app (`Finder`) was restored after every task.

## Pre-registration verdict

Pre-registered expectation (`prereg-wave5.md`): **10/10 tasks, 36/36 steps**, conservative floor 9/10.

**Measured: 4/10 tasks, 25/36 steps** (E1, E2, E4, E9; plus the memory repeat E2r 3/3). The
pre-registered expectation did **not** hold.

## Aggregate

| metric | value |
| --- | --- |
| tasks succeeded (first pass) | **4 / 10 = 40%** (E1, E2, E4, E9) |
| steps verified / planned | 25 / 36 = 69.4% |
| p50 step latency (all steps) | 400.7 ms |
| model calls | 0 |
| replans | 0 |
| stale clicks | 0 |
| flow library repeat (E2 → E2r) | memory hit, `plan_source: memory`, `reused: true`, 3/3 verified |

## Per task

| id | task | result | steps | p50 step | calls | replans | stale | source |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E1 | Finder window → list view | done | 2/2 | 885.3 ms | 0 | 0 | 0 | script |
| E2 | column view then icon view | done | 3/3 | 431.7 ms | 0 | 0 | 0 | script |
| E2r | E2 again (from memory) | done | 3/3 | 468.7 ms | 0 | 0 | 0 | memory, reused |
| E3 | cmd+shift+n, type `wave4-scratch`, Return | failed | 2/4 | 1186.8 ms | 0 | 0 | 0 | script |
| E4 | cmd+j, toggle Show item info ×2, cmd+j | done | 5/5 | 400.7 ms | 0 | 0 | 0 | script |
| E5 | TextEdit focus editor, type ASCII | failed | 2/3 | 651.0 ms | 0 | 0 | 0 | script |
| E6 | TextEdit focus editor, type 测试通过 | failed | 2/3 | 724.2 ms | 0 | 0 | 0 | script |
| E7 | select alpha.txt, Return, type gamma, Return | failed | 1/5 | 94.7 ms | 0 | 0 | 0 | script |
| E8 | select gamma.txt, cmd+delete | failed | 1/3 | 88.8 ms | 0 | 0 | 0 | script |
| E9 | cmd+w closes the Finder window | done | 2/2 | 960.3 ms | 0 | 0 | 0 | script |
| E10 | cmd+n, click 绿色 | failed | 2/3 | 1163.7 ms | 0 | 0 | 0 | script |

## What the wave-5 fixes did

- **Checkbox verify + escape cleanup (E4): worked.** Both `Show item info` clicks verified on the
  checkbox's own value flipping `1.0 -> 0.0` then `0.0 -> 1.0`, and the panel was closed by `cmd+j`;
  E4 passed 5/5 and no View Options panel leaked into later tasks.
- **Type verification (E3, E5, E6): refused correctly, but the text never landed.** All three type steps
  failed with a witness-backed refusal (`no editor element to read back; typed text 'wave4-scratch' not
  in the tree text` / `read back ''; typed text ... not in the tree text`). The verification fix is doing
  its job (no silent success), but the type path itself is still wrong — see the failure surface below.
- **Image actionability (E7, E8) and CJK label (E10): not exercised.** The policy never saw the
  skyfall-eval window's elements during those tasks (pool had 1 item), so these fixes got no test.

## Failure surface (from the step logs and post-pass state, no guessing)

1. **Stuck modifier after a `key` chord breaks the next `type` step (E3, E5, E6).**
   - E3: after `key cmd+shift+n`, typing `wave4-scratch` produced no text in the tree and no
     `wave4-scratch` folder, but at the same second (00:15:36) four files
     `Pasted 2026-12-26 at 12.15.36 AM*.fileloc` appeared in `~/Documents/skyfall-eval` — the `v`
     of `wave4` was delivered as `cmd+V` (paste of the clipboard's 4 file refs), i.e. the Command modifier
     from `cmd+shift+n` was still flagged on the per-character key events.
   - E5: typing `wave4 line one` into TextEdit closed the `scratch.txt` window (`cmd+W` from the `w`) and
     created a new `Untitled` document (`cmd+N` from the `n`); the read-back was `''`.
   - E6: `测试通过` created a second `Untitled 2` document; again no text landed.
   - After the pass TextEdit's document list was `Untitled 2, Untitled` (both empty), no longer
     `scratch.txt`. E3's failure matches the pre-registered alternative branch ("else fail cleanly at the
     type step"); E5 and E6 were pre-registered to pass and did not.
2. **A new Finder window took the front (E7, E8, E10).** E7/E8/E10's click steps all report
   `no element matches ...; the pool has ['1 item', 'resize icon', 'back', 'forward', 'icon view',
   'list view']` — a 1-item Finder window, not the `skyfall-eval` window. After the pass Finder held two
   windows: `Recents` (front, 1 item) and `skyfall-eval` (still open behind it). One of the stripped
   modifier chords during E5/E6 is the likely source (a `cmd+N` opening a new Finder window at Recents);
   it is not directly logged. E10's own `cmd+n` also opens a new window at Recents (clean state), and the
   sidebar tag `绿色` is an AX `text` element with no actions, so it is not in the pruner's actionable
   pool even in the clean window (read-only tree check after the pass).

## Deviations from the planned protocol (recorded)

- **Scratch state was absent at the start of the session** (no `~/Documents/skyfall-eval`, no Finder
  window, no TextEdit document, no leftover View Options panel, no textClipping). The setup required by
  `tasks.json` was re-created before the measured pass: folder with `alpha.txt`, `beta.txt`, `archive/`,
  `scratch.txt`, one Finder window on it in icon view, one TextEdit document `scratch.txt`, and the flow
  library was cleared (backed up to `~/.capy/work/skyfall-eval/memory.sqlite3.wave4.bak`) so E2 records
  and E2r replays from memory as in wave 4.
- **An aborted launch at 00:13** (after E1, during E2) was stopped by my own idle watchdog. That
  watchdog was invalid: this driver's posted key events reset `HIDIdleTime` (documented in
  `harness/driver_macos.py: CtypesIdle`), so the harness's own first click looked like a human
  keystroke. The partial run's state was reset (Finder window back to icon view, flow library cleared)
  and the complete pass at 00:15:20–00:16:05 is the single measured pass. The "stop if idle < 60 s"
  guard could not be applied as stated for the same reason.
- **Post-pass cleanup**: removed the four `.fileloc` files created by E3's paste, closed the two empty
  `Untitled` TextEdit documents without saving, closed the `Recents` Finder window, and returned the
  frontmost app to `River Pilot` (what was frontmost before the session). `scratch.txt` remained
  0 bytes and the scratch folder holds only `alpha.txt`, `beta.txt`, `archive/`, `scratch.txt`.
- No contamination from a person was observed (no unexpected text, no pasted web content); the
  `.fileloc` files are the harness's own E3 paste.

## Next (not measured here)

- Release the modifiers (or post explicit modifier-key up / cleared-flag events) after a `key` chord so
  the next `type_text` is not interpreted as Command shortcuts, and reopen the TextEdit document as
  the only document before typing.
- Make the Finder step bind to the `skyfall-eval` window (or refuse when the frontmost Finder window is
  not the target window), and make a sidebar tag label (actionable `text` row) reachable by the pruner
  for E10.
