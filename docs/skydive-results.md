# SkyDiveLab on macOS — results (28 December 2026)

A local replica of OpenAI's Skydive on this Mac: say something, it acts on the
screen, verifies every step, and remembers. Repo `hu00yan/skydive-lab`. Every
number below names the committed results file and the commit that landed it.

## Headline numbers

| measure | result | source @ commit |
| --- | --- | --- |
| hard suite, 34 scripted multi-step tasks (`tasks36.json`) | run 15: **33/34 tasks, 128/129 steps** in 195.6 s, 0 stale clicks, 0 restore failures, 0 model calls. The only miss (E10) refused a below-the-fold row honestly; after the scroll-into-view fix E10 passed **3/3** → **34/34 covered** across run 15 + E10 replay | `results/skyfall-live-eval/summary36-run15.json` @ `0136d4c`; `results/skyfall-live-eval/results-e10-scroll.md` @ `25500f9` |
| step latency, run 15 | p50 **706.1 ms**, p95 1696.3 ms, p99 2427.9 ms, max 58 248.5 ms (T32's on-device Gemma grounder loading cold) | `summary36-run15.json` @ `0136d4c` |
| first live suite, 20 tasks | 20/20 tasks, 69/69 steps, p50 step 831.3 ms | `results/skyfall-live-eval/prereg-incremental-live.md` @ `55070c1` |
| reaction path (AXObserver notify → verified click) | p50 **28.7 ms**, p95 43.8 ms, 0 stale; 36 live trials | `results/reaction-harness-live.md` / `.json` @ `8a6c063`, `fead270` |
| screen-capture stream frame cost | capture p50 0.26 ms, p95 0.48 ms (already-running 60 fps stream) | `results/capture-bench.json` @ `ffb82a3` |
| on-demand screenshot | SCK window capture 100.9 ms p50 / 21.3 KB p50 vs full screen 237.3 ms p50 / 2.37 MB p50 | `results/crop-observation.md` @ `ebf1a1e` |
| voice: hotkey → mic → transcript | hotkey leg verified with a synthetic press + TTS; whisper.cpp STT p50 404.3 ms; speech end → transcript p50 647.0 ms (incl. 420 ms endpoint silence) | `results/voice-demo.json` @ `a7cc458`; `results/voice-hotkey-smoke.json` @ `77319af` |
| voice demo, 4 spoken/typed tasks | 4/4 tasks, 13/13 steps, 0 stale, 0 replans, per-step p50 570.6 ms | `results/voice-demo.json` @ `a7cc458` |
| instant-command grammar (no model) | match p50 4.3 µs (12 000 lookups); live scroll 257.5 ms, open Calculator 480.5 ms | `results/instant/match-latency.json` @ `5b89954`; `results/instant/live-demo-20261227.json` @ `77f593f` |
| barge-in ("stop") | keyword end → loop halt p50 75.8 ms, p99 332.4 ms, 36/36 detected; barge event → loop halt p50 32.4 ms; 16 tests | `results/barge-in.json` / `.md` @ `7ab5aa9` |
| background-AX mode (`--background`) | 22 of 34 tasks runnable without the pointer/keys, 12 need pointer/keys; 3 live-verified (E1, E5, E9) with cursor and frontmost app unchanged | `results/vdisplay-routes.json` @ `9068a76`; `results/bg-livecheck.json` @ `da0db6d` |
| memory | prefs, task state, revisions, pin TTL, query ranking; 522 tests at measurement time; cross-session replay | `results/skyfall-memory/results.md` @ `33a1f40` |
| public benchmark (macbench, hints stripped) | 15-task slice **8/15 (53.3%)**; 62-task slice **20/62 (32.3%) → 36/62 (58.1%) after the fixes** (36/61 = 59.0% excluding task 076, killed by a sibling thread); published reference (kinclaw + Kimi) 48.0% strict | `results/macbench-strip15*.json` @ `4952d4f`; `results/macbench-wide62*.json` @ `7bb56d1`; `results/macbench-wide62-after*.json` @ `deaa04e` |

Run 15's only failure was E10 as literally written in `tasks36.json`: its
target row sat below the fold and the agent refused to click a clipped row.
That gap is fixed (main `25500f9`): a target missing from the clipped tree is
looked up in the unclipped window tree and scrolled into view before the
click is retried — E10 now passes 3/3. T25 (Safari notification card), the
previous flake, is fixed below and passed 5/5 consecutive runs (`a549269`).

## What was fixed in the night of 27–28 December

Everything below is a defect found by a failure, then repaired in the harness:

- **T25 Safari notification card.** Three causes: Safari remembers a site's
  notification decision forever (the runner now mints a fresh `n<k>.localhost`
  host per pass), Return was taking the address-bar autocompletion instead of
  navigating (150 ms pause before Return plus a tree settle), and a dropped key
  is now pressed once more. 5/5 consecutive runs after the fix (`a549269`).
- **Typed text losing characters** (~11 macbench tasks: Terminal reads `kdir`
  for `mkdir`). The input source switch from the IME to ABC had no settle and
  typing ran at 12 ms/char. Now 150 ms settle, 20 ms/char. One replay:
  task 291 FAIL → PASS (`1fb0a12`).
- **Finder menu-bar clicks unreachable** (~7 tasks): menu items live outside
  the window tree, so "View" was matched ambiguously. `_menu_click` now
  matches against menu elements only and AXPresses the item (`1fb0a12`,
  `09a9fc7`, `f52e3ad`).
- **TextEdit template misfire** when the instruction names `TextEdit.app`
  (`1fb0a12`).
- **Timeouts too tight** for long tasks: now 480 s task / 450 s agent / 120 s
  eval (`1fb0a12`); the live-eval runner pushes `--budget 240` to the task CLI
  (`0136d4c`).
- **Clipped targets** are scrolled into view and retried once (`25500f9`).
- **Harness weaknesses still open**: `reset_safari` restores the start state
  by window title and all fixtures share one title (partly improved in
  `59d6329`); macbench task 044 has a wrong label (evaluator expects 5 matches,
  fixture has 4).

## What does not work (measured)

- **Vision grounding**: on-device Gemma 4 E2B 0/5 and `sensenova-6.8-flash-lite`
  1/4 on picking an element from a screenshot — the AX-tree path carries the
  work (`results/vision-grounder-http.md`, `results/link-vision-measure.json`
  @ `4f04679`).
- **Virtual display**: CGVirtualDisplay works on macOS 27.2 (one head,
  368 ms), but `CGEventPostToPid` is inert, so there is no background pointer
  channel (`results/vdisplay-probe.json` @ `5d42579`). Background-AX covers
  what can be done without a pointer.
- **Windows**: not tested on hardware; design notes only (`docs/drivers.md`).
- Free-form speech outside the planner's shapes still returns `unplanned`
  (`docs/skydive-prototype.md`).

## How to run

```bash
cd ~/mycode/skydive-lab
tools/skydive                        # voice: ctrl+alt+space, speak, pause
tools/skydive "open the notes app"   # typed instruction, live
python3 experiments/macbench_eval.py # public benchmark slice
```

## Sources and provenance

Every number in this page is read from a committed file; the commit given is
the one that added the file (short SHA, resolvable with
`git show <sha>:<path>`):

- Hard suite run 15: `results/skyfall-live-eval/summary36-run15.json`,
  `results/skyfall-live-eval/results-run15.md` — `0136d4c`.
- E10 scroll-into-view replay 3/3: `results/skyfall-live-eval/results-e10-scroll.md`
  and `summary36-run15` sidecar — `25500f9`.
- T25 five consecutive runs: `results/skyfall-live-eval/results-t25-five.md` —
  `a549269`.
- Reaction path: `results/reaction-harness-live.md` — `8a6c063`;
  `results/reaction-harness-live.json` — `fead270`.
- Capture stream: `results/capture-bench.md` / `.json` — `ffb82a3`.
- On-demand screenshot: `results/crop-observation.md` — `ebf1a1e`.
- Voice demo: `results/voice-demo.json` — `a7cc458`; mlx variants —
  `b3f0bcc`, `4c55f0f`; hotkey smoke — `77319af`, pill screenshot —
  `4c55f0f`; voice docs — `0a5b860`.
- Instant grammar: `results/instant/match-latency.json` — `5b89954`;
  `results/instant/live-demo-20261227.json` — `77f593f`.
- Barge-in: `results/barge-in.json` — `7ab5aa9`.
- Background-AX routes: `results/vdisplay-routes.json` — `9068a76`;
  `results/bg-livecheck.json` — `da0db6d`; virtual display probe —
  `5d42579`.
- Memory: `results/skyfall-memory/results.md` — `33a1f40`.
- macbench: `results/macbench-prereg.md` — `0405d41`;
  `results/macbench-strip15*.json` — `4952d4f`; `results/macbench-wide62*.json`
  — `7bb56d1`; after-fix re-run `results/macbench-wide62-after*.json` —
  `deaa04e`; replay results — `1fb0a12`, `5f57aa5`, `09a9fc7`, `f52e3ad`.
