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
| `harness/voice_hotkey.swift` | Carbon `RegisterEventHotKey` helper: one JSON line per press. Needs no Accessibility grant and no frontmost app. `--probe` registers, reports (`{"type":"probe","combo":"ctrl,alt+space","keyCode":49,"ok":true}`) and exits. |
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

## What is not verified yet

- A real hotkey press through the microphone into the HUD on screen — needs
  the screen free. Suggested smoke before bigger claims: three presses, each
  should show `listening` within ~100 ms, a transcript within ~1.5 s of speech
  end, and `done` for "open the notes app" with Notes frontmost; gate 3/3.
- The live agent path (`MacDriver` foreground, screen lock) from voice input.
- The pill's look — compiled but never displayed.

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

## Demo run

`python3 experiments/voice_demo.py --live --min-idle 0` (the Mac is ours)
runs four spoken fixtures through the real screen — Finder Downloads, Finder
Documents, TextEdit new document + type, Notes search — plus one typed
instruction, and writes `results/voice-demo.json` with transcript, STT ms,
transcript→first action, each step's ms and verification. Fixtures are TTS
WAVs in `~/.capy/work/skydive-voice/fixtures/` (say + afconvert, 16 kHz mono).

## Known gaps

- **Templates only.** The templates above are the whole vocabulary; anything
  else is *unplanned*. Free-form speech needs the plan-level `ModelPlanner`
  wired into `skyfall_agent`'s CLI (via the local Magpie gateway, ~1–5 s per
  plan on a free model). That is the next piece of work, not a tweak to this
  loop.
- No spoken confirmation (TTS) and no sound cue; the pill is the only feedback.
- Whisper's trailing period is stripped everywhere, including the body of a
  `type` instruction.
