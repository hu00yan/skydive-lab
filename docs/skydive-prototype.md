# SkyDiveLab voice prototype: one hotkey, spoken instruction, done

> Voice prototype report, 2026-12-27. For current headline numbers see
> `docs/skydive-results.md`; every measurement here is cited to its committed
> results file in "Provenance" below.

A voice-first front end for SkyDiveLab (`~/mycode/skydive-lab`, main
`f974a27`+, 2026-12-27). Press one key, say one sentence, watch it verify each
step and finish. No cloud, no paid model, no screenshot loop: accessibility
tree, local whisper, deterministic planner, tree re-read verification.

## What to run

```bash
cd ~/mycode/skydive-lab
tools/skydive                      # voice loop: press ctrl+alt+space, speak, pause
tools/skydive "open the notes app" # typed instruction, live
tools/skydive probe                # STT engine, model, hotkey helper status
```

`tools/skydive` = `python3 -m harness.voice_command listen`; `skydive do
"..."` = `python3 -m harness.skyfall_agent "..." --live`. The live agent
takes the screen flock itself and refuses foreground input until the Mac has
been idle for `--min-idle` seconds (300 by default in `skydive`; pass
`--min-idle 0` when the Mac is yours).

## What to say

The template planner handles four shapes today:

| Say | It does |
| --- | --- |
| "open the notes app" | opens the app |
| "open the documents folder in Finder" | opens Finder, clicks Documents (also Downloads / Desktop / Applications) |
| "TextEdit, new document, type hello from skydive" | opens TextEdit, New Document, focuses, types |
| "search notes for skyfall" | opens Notes, clicks Search, types the query |

A pause (420 ms) ends the utterance; a second hotkey press ends it early.
Anything outside these shapes comes back as `unplanned` (the planner is
templates only; a free model planner is the next step).

## What it does

```
hotkey (ctrl+alt+space) -> microphone -> endpoint (energy VAD) -> whisper.cpp (local)
  -> clean transcript -> plan (template) -> for each step: read AX tree, choose
     element, act, re-read tree to verify -> done
```

- STT: whisper.cpp `ggml-base.en.bin`, local, no network.
- Verification: tree re-read after every action (frontmost app / expected
  state / focus / read-back).
- Safety: shared screen flock and foreground gate (idle threshold, budget,
  restores the app that was in front); the on-screen status pill never takes
  focus.
- Feedback: a small pill shows listening → transcript → result (or failure).

## Numbers from the live run (2026-12-27 03:42 local)

`python3 experiments/voice_demo.py --live --min-idle 0` — three spoken WAV
fixtures played in real time plus one typed instruction, on this Mac.
**4/4 tasks done, 13/13 steps verified, 0 stale clicks, 0 replans.** Log:
`results/voice-demo.json`.

| task | heard | steps | STT ms | speech end→transcript ms | transcript→first action ms | agent wall ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| finder-documents | Open the Documents folder and finder | 2/2 | 404 | 647 | 694 | 2315 |
| textedit-new-doc | TextEdit, New Document, Type Hello from Skydive | 4/4 | 433 | 710 | 744 | 8344 |
| notes-search | Search Notes for Skyfall | 3/3 | 385 | 592 | 713 | 13596 |
| typed-textedit | TextEdit, new document, type typed line one | 4/4 | – | – | 766 | 2880 |

| stage | n | p50 | p95 | p99 |
| --- | ---: | ---: | ---: | ---: |
| STT (whisper child) | 3 | 404 ms | 433 ms | 433 ms |
| speech end → transcript (incl. 420 ms endpoint silence) | 3 | 647 ms | 710 ms | 710 ms |
| transcript → first action (runner spawn + plan + step 0 start) | 4 | 713 ms | 766 ms | 766 ms |
| per step | 13 | 571 ms | 8096 ms | 8096 ms |
| agent wall, transcript → done | 4 | 2880 ms | 13596 ms | 13596 ms |

The per-step p95 is two outliers — clicking Notes' Search button took 8.1 s
(17-note library, re-read after the action) and opening TextEdit with three
windows already open took 5.9 s. Every other step took 333–576 ms. n is small
(3 spoken tasks, 13 steps), so treat p95/p99 as "the max seen", not a tail.

### mlx-whisper engine (`SKYFALL_STT=mlx`, 12:02 local)

Same demo under `~/.capy/work/skydive-audio/venv/bin/python`, log
`results/voice-demo-mlx.json` — **4/4 done**. STT 1195 ms (first utterance pays
the in-process model load), then 233 and 247 ms; a 12:29 rerun with a silent
warm-up first measured 568 / 109 / 87 ms (`results/voice-demo-mlx-rerun.json`,
3/4 — finder-documents failed on a 2-match "Documents" ambiguity left by
another thread's Finder windows). Speech end → transcript 1435 / 506 / 458 ms;
transcript → first action 783 / 765 / 758 ms (typed task 17.8 s spawn = waiting
for the shared screen flock held by another thread); per-step p50 656 ms.

### Hotkey → microphone → pill (12:28 local)

`python3 experiments/voice_hotkey_smoke.py` — nobody at the keyboard: a
synthetic `ctrl+alt+space` press, the instruction spoken aloud with `say`, the
microphone hears it. Log `results/voice-hotkey-smoke.json`, pill screenshot
`results/voice-hotkey-shots/pill-20261227-122800.png`.

| point | value |
| --- | --- |
| press → heard (0.8 s wait + speech + 420 ms endpoint + STT 979 ms cold) | 8478 ms |
| press → done | 13420 ms |
| heard / done | `TextEdit, new document, type hello from skydive` → 4/4 steps, 4035 ms |

The pill showed `✓ done: TextEdit, new document, type hello from skydive…`.
The hotkey helper is a listen-only `CGEventTap` (CoreGraphics): Carbon
`RegisterEventHotKey` never saw synthetic CGEvent presses, the tap sees both
synthetic and real key-downs.

## What is not verified

- A physical key press by a person (synthetic press and TTS speech stood in).
- Free-form speech (only the four shapes above plan).
- The Gallery-style "not the first try" recovery paths — the run needed none.

Code: `harness/voice_command.py`, `harness/voice_hotkey.swift`,
`harness/voice_hud.swift`, `tools/skydive`, `experiments/voice_demo.py`,
`docs/voice-command.md`, tests `harness/tests/test_voice_command.py` (31).

## Provenance

Each measurement in this page is read from a committed results file; the SHA
is the commit that added it:

| measurement | results file | commit |
| --- | --- | --- |
| voice demo, whisper.cpp: 4/4 tasks, 13/13 steps, STT 404/433/385 ms, speech end → transcript 647/710/592 ms, first action 694/744/713/766 ms, per-step p50 571 ms | `results/voice-demo.json` | `a7cc458` |
| mlx-whisper run: 4/4, STT 1195/233/247 ms, per-step p50 656 ms | `results/voice-demo-mlx.json` | `b3f0bcc` |
| mlx warm rerun: 3/4, STT 568/109/87 ms, per-step p50 527 ms | `results/voice-demo-mlx-rerun.json` | `4c55f0f` |
| hotkey → mic → pill: press → heard 8478.5 ms, press → done 13 419.7 ms, heard → done 4035 ms | `results/voice-hotkey-smoke.json`; `results/voice-hotkey-shots/pill-20261227-122800.png` | `77319af`; `4c55f0f` |

The 31 voice-command tests are `harness/tests/test_voice_command.py`.
