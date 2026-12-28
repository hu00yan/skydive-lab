# SkyDiveLab

SkyDiveLab is a **voice-first, local computer-use agent for macOS**. Press one
hotkey, say one sentence; it plans the steps, acts on the real desktop,
verifies every action by re-reading the Accessibility tree, and remembers
what worked. No cloud, no paid model, no screenshot loop.

- **AX tree, no screenshots** — targets come from the macOS Accessibility
  tree; a screenshot grounder is only an opt-in fallback (and is not good
  enough yet).
- **Local whisper** — speech-to-text runs locally: whisper.cpp
  (`ggml-base.en.bin`) or mlx-whisper.
- **Deterministic planner** — zero-model instant grammar and templates;
  a free text model can plan when attached, but never picks coordinates.
- **Tree re-read verification** — after every action the tree is re-read;
  the re-read decides, not the input receipt.
- **Memory** — pins, flows, session summaries, task state and prefs in
  sqlite, reused across sessions.
- **Safe by default** — background-AX first, virtual display second,
  exclusive screen last; the foreground is gated on screen lock and idle time
  and restores whoever was in front.

## 30-second demo

```console
$ tools/skydive
  press ctrl+alt+space, say: "TextEdit, new document, type hello from skydive"
  [pill] heard: TextEdit, new document, type hello from skydive  (stt 433 ms)
  [pill] ✓ done: TextEdit, new document, type hello from skydive (4/4 steps, plan template:textedit, 4035 ms)
```

What it does: opens TextEdit, creates a new document, focuses the text area,
types the sentence — each step verified by re-reading the AX tree. The live
voice demo ran **4/4 tasks, 13/13 steps verified, 0 stale clicks, 0 replans**
(`results/voice-demo.json`, commit `a7cc458`). The hotkey → mic → pill leg is
in `results/voice-hotkey-smoke.json` (`77319af`). To record your own 60–90 s
clip, see [docs/demo-script.md](docs/demo-script.md).

## Architecture

```mermaid
flowchart LR
    H["hotkey<br/>ctrl+alt+space"] --> M["mic<br/>AVAudioEngine tap"]
    M --> E["VAD endpoint"]
    E --> S["local STT<br/>whisper.cpp / mlx-whisper"]
    S --> P["planner<br/>instant grammar · templates · deterministic policy"]
    P --> A["AX action<br/>press / click / type / key / scroll / open"]
    A --> V{"tree re-read<br/>verify"}
    V -->|yes| R[("memory<br/>pins · flows · summaries · prefs")]
    V -->|no| T["settle · retry · replan"]
    T --> P
    R --> P
    V -->|"next step"| P
```

The voice loop is `tools/skydive` → `harness/voice_command.py`. The agent core
is `harness/skyfall_agent.py` + `harness/skyfall_loop.py`; the macOS hand is
`harness/driver_macos.py` (AX tree, CGEvent input, window-scoped capture).
The always-on "stop / wait / cancel" listener (`harness/skyfall_barge.py`) is
an opt-in side channel that can halt the loop mid-task. The internal module
prefix is `skyfall_*` (for example `harness/skyfall_agent.py`,
`harness/skyfall_loop.py`); the product name is SkyDiveLab.

## Headline numbers

Measured on an M1 Pro MacBook Pro, 2026-12-27/28. Every figure is cited to its
committed results file and the commit that landed it.

| measure | result | source @ commit |
| --- | --- | --- |
| 34-task hard suite (`tasks36.json`) | **33/34 tasks, 128/129 steps** in run 15; the only miss (E10, a row below the fold) was refused honestly and then passed **3/3** after the scroll-into-view fix → **34/34 covered** | `results/skyfall-live-eval/summary36-run15.json`, `results-e10-scroll.md` @ `0136d4c`, `25500f9` |
| step latency, run 15 | p50 **706.1 ms**, p95 1.70 s, p99 2.43 s; **0 model calls**, 0 replans, 0 stale clicks, 0 restore failures | `summary36-run15.json` @ `0136d4c` |
| first 20-task suite | 20/20 tasks, 69/69 steps, p50 831.3 ms | `results/skyfall-live-eval/prereg-incremental-live.md` @ `55070c1` |
| reaction path (AX notify → verified click) | p50 **28.7 ms**, p95 43.8 ms, 36 live trials, 0 stale | `results/reaction-harness-live.md` @ `8a6c063` |
| voice input | STT p50 404 ms; speech end → transcript p50 647 ms; 4/4 tasks, 13/13 steps, per-step p50 571 ms | `results/voice-demo.json` @ `a7cc458` |
| instant commands (no model) | grammar match p50 4.3 µs (12 000 lookups); live scroll 257 ms, open Calculator 480 ms | `results/instant/match-latency.json` @ `5b89954`; `results/instant/live-demo-20261227.json` @ `77f593f` |
| barge-in ("stop") | keyword end → loop halt p50 **75.8 ms**, p99 332.4 ms, 36/36 detected; barge event → loop halt p50 32.4 ms | `results/barge-in.md` @ `7ab5aa9` |
| screenshots | on-demand SCK window capture 100.9 ms / 21.3 KB vs full screen 237.3 ms / 2.37 MB | `results/crop-observation.md` @ `ebf1a1e` |
| background-AX | 22 of 34 suite tasks runnable without pointer/keys; 12 need pointer/keys; 3 live-verified with cursor/front app unchanged | `results/vdisplay-routes.json` @ `9068a76`; `results/bg-livecheck.json` @ `da0db6d` |
| memory | prefs, task state, revisions, pin TTL, query ranking; 522 tests at measurement time; cross-session replay | `results/skyfall-memory/results.md` @ `33a1f40` |
| public macbench (hints stripped) | 15-task slice **8/15 (53.3%)**; 62-task Finder+Terminal slice **20/62 (32.3%) → 36/62 (58.1%) after the fixes** (36/61 = 59.0% excluding task 076, killed by a sibling thread); published reference kinclaw + Kimi 48.0% strict | `results/macbench-strip15*.json` @ `4952d4f`; `results/macbench-wide62*.json` @ `7bb56d1`; `results/macbench-wide62-after*.json` @ `deaa04e`; `results/macbench-prereg.md` @ `0405d41` |

The after-fix re-run of the same 62-task slice (hints stripped, same planner)
moved **20/62 (32.3%) → 36/62 (58.1%)** (`results/macbench-wide62-after*.json`
@ `deaa04e`): 18 tasks fixed, 2 regressed. Excluding task 076, which was
killed by a sibling thread, it is 36/61 = 59.0%. The harness fixes were
dropped characters when switching input source, Finder menu-bar fallback,
TextEdit template guard and wider timeouts.

## What does not work

- **Vision grounding.** On-device Gemma 4 E2B picked the target **0/5** times
  and `sensenova-6.8-flash-lite` **1/4** on saved link crops
  (`results/vision-grounder-http.md`, `results/link-vision-measure.json` @
  `4f04679`). The AX-tree path carries the work; unnamed image-only targets
  are named from `alt`/`src` or acknowledged as blocked.
- **Virtual display pointer.** `CGVirtualDisplay` creates a head (368 ms) and
  it is capturable and AX-addressable, but `CGEventPostToPid` is inert, so
  there is no background pointer/key channel; pointer steps still need the
  exclusive screen (`results/vdisplay-probe.json` @ `5d42579`).
- **Windows.** The driver interface exists (`harness/driver_windows.py`) with
  headless UIA tests and design notes in `docs/drivers.md`, but it has never
  been run on Windows hardware.
- **Free-form speech.** The voice prototype plans four template shapes (open
  an app, a folder in Finder, TextEdit typing, Notes search) plus the instant
  grammar; anything else returns `unplanned` unless a model planner is
  attached.

## How to run

Requirements: macOS on Apple Silicon, Python 3 (stdlib for the harness), and
Accessibility + Screen Recording (+ Microphone for the voice loop) grants.

```bash
git clone https://github.com/hu00yan/skydive-lab.git
cd skydive-lab

python3 -m harness.cli --doctor          # what this Mac grants right now
tools/skydive                            # voice: press ctrl+alt+space, speak, pause
tools/skydive "open the notes app" --min-idle 0   # typed instruction, live
tools/skydive probe                      # STT engine, model, hotkey helper

python3 -m unittest discover -s harness/tests -t .   # headless test suite
python3 -m unittest discover -s tests -v             # pipeline tests
```

More detail: [docs/README.md](docs/README.md) is the docs index, including
the [deep results](docs/skydive-results.md), the
[voice prototype](docs/skydive-prototype.md), the
[hard-suite failure analysis](docs/skydive-failures.md), the
[public macbench report](docs/public-benchmark-first-run.md), the
[demo script](docs/demo-script.md) and the
[X launch thread draft](docs/launch-thread.md).
