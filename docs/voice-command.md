# Voice command prototype — one hotkey, spoken instruction, done

A global keyboard shortcut turns one spoken sentence into one executed
instruction. There is no window to open and nothing to type: press, speak,
pause, and the pill shows the transcript and the result.

```
hotkey (ctrl+alt+space)  ->  microphone (AVAudioEngine tap)  ->  endpoint (energy VAD)
  ->  whisper.cpp (local ggml-base.en)  ->  cleaned transcript
  ->  harness.skyfall_agent (plan -> verified steps on the real screen)  ->  HUD pill: done
```

Status (2026-12-26): the offline chain is verified end to end and the helpers
compile and register; the live pass (a real hotkey press, the pill on screen,
the live agent) is **not yet run** — the owner was at the computer, so the screen
was left alone.

## Files

| File | What it is |
| --- | --- |
| `harness/voice_hotkey.swift` | listen-only `CGEventTap` helper: one JSON line per press, sees the key wherever focus is and also sees synthetic CGEvent presses (a Carbon `RegisterEventHotKey` does not). Needs the host's Accessibility grant. `--probe` registers, reports (`{"type":"probe","combo":"ctrl,alt+space","keyCode":49,"ok":true}`) and exits. |
| `harness/voice_hud.swift` | Non-activating status pill: accessory app, borderless `.nonactivatingPanel`, `ignoresMouseEvents`, bottom-centre. Reads JSON lines (`listening` / `heard` / `done` / `error` / `hide`); `done` hides itself after 3 s. |
| `harness/voice_command.py` | The loop: `HotkeyProcess`, `AudioListenSession` (reuses `skyfall_audio.AudioDaemon`), `clean_transcript`, `AgentRunner` (subprocess to `python -m harness.skyfall_agent --json`), `HudProcess`, and the CLI. |
| `harness/tests/test_voice_command.py` | 28 tests, no microphone, no hotkey, no screen, no clock. |

Both Swift helpers are compiled on first use into `~/.capy/work/skydive-voice/bin/`.

## Run

One entry point, `tools/skydive`:

```bash
tools/skydive                      # voice loop: press ctrl+alt+space, speak, done
tools/skydive "open the notes app" # typed instruction, live on the real screen
tools/skydive once FILE.wav        # replay a WAV as if spoken (--live to act)
tools/skydive probe                # engine, model, hotkey helper
```

Live, the agent takes the shared screen lock and goes through `MacDriver`'s
foreground gate; `--min-idle 300` (the default here, and in `skyfall_agent`'s
own CLI only when `skydive` passes it) refuses to act if the Mac was touched
in the last 5 minutes, so a stray press cannot steal the screen. Pass
`--min-idle 0` when the Mac is ours. The lower-level form is
`python3 -m harness.voice_command listen --min-idle 300`.

Options: `--key space --mods ctrl,alt` changes the shortcut; `--offline` uses
the synthetic demo device instead of the screen; `--stdin-hotkeys` (a press
per stdin line) and `--no-hud` are for debugging; `--json` prints the event
stream instead of the pill.

Offline, one WAV as if spoken after a press:

```bash
python3 -m harness.voice_command once --wav ~/.capy/work/skyfall-audio/wav/u1.wav
# heard: Open the Notes app and create a new node  (stt 395 ms)
# done: Open the Notes app and create a new node (1/1 steps, plan template:open-app, 17 ms)
```

`python3 -m harness.voice_command probe` reports the STT engine, model and
hotkey helper.

## What the loop does

- **Press** while idle → `listening`; the microphone opens, the energy
  segmenter watches 30 ms frames.
- **Pause** (`silence_ms` 420, `max_segment_ms` 12000) → the segment is
  transcribed locally; `transcript` carries `stt_ms`, `audio_ms`.
- **Second press** while listening → ends the utterance early (flush → STT).
- **Transcript** is cleaned (whitespace collapsed, sentence-final punctuation
  dropped — whisper ends every utterance with a period, and the planner would
  otherwise read the app name as `the Notes app.`).
- **Instruction** goes to `skyfall_agent --json` (offline: the demo device;
  live: `--live --min-idle N --budget 60`). Flow memory is off
  (`--flows none`): its key is the raw spoken text, which varies in casing
  between transcriptions.
- **Done** shows `done: <instruction> (<verified>/<total> steps, plan, ms)` or
  the failure reason. Presses that arrive while the agent runs are dropped.
- `no-speech` when no segment closed in 20 s or the transcript is empty; an
  STT or microphone error is one `error` event and the loop stays usable.

## Measured (offline, 2026-12-26)

Four WAV fixtures through `once` (real whisper.cpp, the real agent CLI with
the demo device):

| WAV | heard | STT ms | agent | result |
| --- | --- | ---: | ---: | --- |
| u1 | Open the Notes app and create a new node | 395 | 20 ms | done (template:open-app) |
| u2 | Click the Save button | 357 | 0.5 ms | unplanned |
| u3 | Delete the selected message and go back to the inbox | 384 | 0.5 ms | unplanned |
| u4 | Show me the calendar for next Friday | 356 | 0.5 ms | unplanned |

Total wall for all four including process starts: 1.9 s. `unplanned` is the
planner's honest reach, not a wiring failure — see below.

Hotkey helper: compiled, `--probe` registered `ctrl,alt+space` (keyCode 49,
`ok: true`). HUD helper: compiled. `skyfall_audio probe`: engine whisper.cpp,
model `ggml-base.en.bin`, microphone TCC `authorized`.

## Live run (2026-12-27 03:42 local, Mac ours, screen flock free)

`python3 experiments/voice_demo.py --live --min-idle 0` — WAV fixtures played
in real time through whisper and the live agent. **4/4 tasks done, 13/13 steps
verified, 0 stale clicks, 0 replans.** Frontmost restored to the app that was
in front before the demo. Run log: `results/voice-demo.json`.

| task | heard | plan | steps | STT ms | speech end→transcript ms | transcript→first action ms | agent wall ms |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| finder-documents | Open the Documents folder and finder | finder-folder | 2/2 | 404 | 647 | 694 | 2315 |
| textedit-new-doc | TextEdit, New Document, Type Hello from Skydive | textedit | 4/4 | 433 | 710 | 744 | 8344 |
| notes-search | Search Notes for Skyfall | notes-search | 3/3 | 385 | 592 | 713 | 13596 |
| typed-textedit | TextEdit, new document, type typed line one | textedit | 4/4 | – | – | 766 | 2880 |

Stage percentiles (n is small — 3 spoken tasks, 4 tasks, 13 steps):

| stage | n | p50 | p95 | p99 | max |
| --- | ---: | ---: | ---: | ---: | ---: |
| STT (whisper child) | 3 | 404 | 433 | 433 | 433 |
| speech end → transcript (incl. 420 ms endpoint silence) | 3 | 647 | 710 | 710 | 710 |
| transcript → first action (runner spawn + plan + step 0 start) | 4 | 713 | 766 | 766 | 766 |
| per step | 13 | 571 | 8096 | 8096 | 8096 |
| agent wall, transcript → done | 4 | 2880 | 13596 | 13596 | 13596 |

Two outliers drive the per-step p95: clicking the Search button in Notes
(8.1 s, 17-note library; re-read after the action) and opening TextEdit with
three windows already open (5.9 s). Every other step was 333–576 ms.

Verification for each step came from the tree re-read: `open` → frontmost is
the app; `click` → expected state / tree changed; `focus` → editable area has
keyboard focus; `type` → read back (`Hello from Skydive`, `Skyfall`, `Typed
line one` — TextEdit capitalised the first letter, the tree holds it).

### mlx-whisper engine (`SKYFALL_STT=mlx`, 2026-12-27 12:02 local)

Same demo under the venv interpreter (`~/.capy/work/skydive-audio/venv/bin/python`),
log `results/voice-demo-mlx.json`: **4/4 done**. STT 1195 / 233 / 247 ms — the
first utterance pays the in-process model load; warm STT is ~233–247 ms (a
second run at 12:29 with a silent-clip warm-up first measured 568 / 109 / 87 ms,
log `results/voice-demo-mlx-rerun.json`). Speech end → transcript 1435 / 506 /
458 ms; transcript → first action 783 / 765 / 758 ms (the typed task's 17.8 s
spawn was a wait for the shared screen flock held by another thread);
per-step p50 656 ms (p95 8159 ms — the Notes Search re-read).

### Hotkey → microphone → pill (2026-12-27 12:28 local)

`python3 experiments/voice_hotkey_smoke.py` — nobody at the keyboard: the
script posts a synthetic `ctrl+alt+space` press (CGEvent), speaks the
instruction aloud with `say`, and the microphone really hears it. Log
`results/voice-hotkey-smoke.json`, screenshot of the pill
`results/voice-hotkey-shots/pill-20261227-122800.png`.

| point | value |
| --- | --- |
| press → heard (0.8 s wait + TTS speech + 420 ms endpoint + STT 979 ms cold) | 8478 ms |
| press → done | 13420 ms |
| heard | `TextEdit, new document, type hello from skydive` |
| done | `TextEdit, new document, type hello from skydive (4/4 steps, plan template:textedit, 4035 ms)` |

The pill showed `✓ done: TextEdit, new document, type hello from skydive…`.
The hotkey helper is now a listen-only `CGEventTap` (CoreGraphics), not a
Carbon `RegisterEventHotKey`: Carbon hotkeys never saw synthetic CGEvent
presses (tried CGEvent post and System Events), the tap sees both synthetic
and real key-downs and needs the host's Accessibility grant.

### Cloud STT (Groq, `SKYFALL_STT=groq`, 2026-12-28/29)

`whisper-large-v3` on Groq's transcription API (key already on the machine;
no signup). Numbers from `experiments/groq_stt_bench.py` (the 52-sentence
ordinary TTS corpus en+zh) and `experiments/voice_chain_bench.py` (20 of them
through the whole voice loop with the Antseed planner, demo device):

| measure | whisper-large-v3 | whisper-large-v3-turbo |
| --- | --- | --- |
| WER en (32) | **2.1 %** (32/32) | 3.7 % (23 ok before the cap) |
| CER zh (20) | **1.7 %** (20/20) | 0.9 % (15 ok before the cap) |
| STT ms (load-respecting pace 7 s, n=52) | p50 1670, p95 3116–3603 | p50 ~700 |
| STT ms (chain bench, n=20) | **p50 494, p95 711** | – |
| end → transcript (chain bench, incl. 420 ms silence) | **p50 753, p95 922** | – |
| transcript → first action (Antseed planner) | **p50 1402, p95 6467** | – |
| planner call ms (n=54) | p50 1214, p95 2044 | – |

`whisper-large-v3-turbo` is faster (~0.7 s) but its free tier caps at 100
requests/day; `whisper-large-v3` is 10 RPM (pace requests), so it is the one
that sustained a whole benchmark. The chain bench's p95 is two Antseed
outliers (6.5 s, 9.9 s: extra plan/replan calls from the peer); 18 of 20 were
1.0–2.4 s. The 17 failures there are the demo device refusing the actions,
not the pipeline. Local mlx/whisper.cpp remain the fallback (default
unchanged); `SKYFALL_STT=groq` selects this engine.

## Spoken instruction shapes (template planner)

| Say | Plan |
| --- | --- |
| "open the notes app" | `open-app`: open the app |
| "open the downloads folder in Finder" | `finder-folder`: open Finder, click Downloads (also Documents/Desktop/Applications) |
| "TextEdit, new document, type hello from skydive" | `textedit`: open TextEdit, New Document, focus, type |
| "search notes for skyfall" | `notes-search`: open Notes, click Search, type the query |

Whisper writes app names the way they sound ("text edit") — `clean_transcript`
maps that back to `TextEdit` before planning. Other utterances are
*unplanned* (u2–u4).

## Planning: template fast path -> free-form -> unplanned fallback

The voice CLI (`listen`, `once`, `tools/skydive`) now defaults to
`--mode cloud --provider antseed,magpie`:

1. **Template fast path** — the instant grammar and the strict templates above
   plan without a model call (0 network, ~ms).
2. **Free-form planner** — anything else goes to the plan-level `ModelPlanner`
   (same `skyfall_modes.build_planner` path the app uses). First provider:
   the local **Antseed** gateway (`http://127.0.0.1:8379/v1`, model
   `nvidia-nemotron-3.5-lightning-30b-a3b` — the gateway renamed it from the
   dashed `-3-5-` id; `~/.config/antseed/key.txt`). If that provider returns
   an error, the runner tries the next one in the list — **magpie**, i.e.
   Magpie's free `prime-inference/PrimeIntellect/INTELLECT-4-free` (slow:
   ~9 s per plan, up to ~100 s for a replan).
3. **Unplanned fallback** — if no provider produced a plan the loop emits
   `done` with `status: "unplanned"`, a `hint` string ("try: ..." with the four
   example phrases) and the planner's error in `reason`; the pill shows
   `⚠︎ unplanned: ...`; nothing is acted on (no pointer, no keys); the loop is
   back to idle and the next press starts a fresh attempt.

2026-12-29 state of the backends: the Antseed workspace was out of credits
(every request `antseed_buyer_fault`), so every free-form plan in that window
went through the Magpie fallback. Planned-by-model rate on the 20-utterance
chain bench (when Antseed still answered): 19/20 planned, 1 unplanned; planner
call p50 1.2 s / p95 2.0 s.

## Demo run

`python3 experiments/voice_demo.py --live --min-idle 0` (the Mac is ours)
runs four spoken fixtures through the real screen — Finder Downloads, Finder
Documents, TextEdit new document + type, Notes search — plus one typed
instruction, and writes `results/voice-demo.json` with transcript, STT ms,
transcript→first action, each step's ms and verification. Fixtures are TTS
WAVs in `~/.capy/work/skydive-voice/fixtures/` (say + afconvert, 16 kHz mono).

## Known gaps

- **Free-form plans depend on the model backend.** Antseed was out of credits
  on 2026-12-29; the Magpie fallback works but is slow (~9 s+ per plan), and a
  bad reply ends as *unplanned* (see the fallback above).
- No spoken confirmation (TTS) and no sound cue; the pill is the only feedback.
- Whisper's trailing period is stripped everywhere, including the body of a
  `type` instruction.

## SkyDiveLab menu-bar app and planning modes (2026-12-28)

`app/SkyDiveLab/` is the Swift/AppKit menu-bar wrapper: `build.sh` writes
`~/Applications/SkyDiveLab.app`; double-click it, press `ctrl+alt+space`, speak.
The app launches `python -m harness.voice_command listen --json --mode <mode>`
as a child process and renders its JSON events as the status pill; it owns the
menu bar icon, start/stop, mode switch, settings pane (model, cloud endpoint and
API key in Keychain) and the hotkey through that child. Details:
`docs/skydive-lab-app.md`.

Planning modes (`--mode local|hybrid|cloud`, or the app's Mode menu):

* `local` — deterministic fast path (instant grammar + templates, strict
  open-app) then a local GGUF via `llama-server` (default MiniCPM4-0.5B).
* `hybrid` — deterministic, then local for simple instructions and the cloud
  planner for hard/multi-step ones, each falling back to the other.
* `cloud` — deterministic, then any OpenAI-compatible endpoint with a key
  (the checkout defaults to the local Magpie gateway with free models).

Every result JSON reports `planner_calls`, `planner_network`, `planner_backends`
and `planner_ms`. Speech recognition stays local in every mode.
