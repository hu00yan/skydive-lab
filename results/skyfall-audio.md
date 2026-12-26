# Skyfall audio lane — capture + local STT, measured (2026-12-26)

## What shipped

- `harness/skyfall_audio.py` — `MicCapture` (AVAudioEngine helper), `WavCapture`,
  `EnergySegmenter`, `WhisperCppEngine` / `StubEngine` / `discover_engine()`,
  `AudioDaemon` (a loop `Source` emitting `Change` records), `bench()`, `probe()`,
  `python3 -m harness.skyfall_audio probe|bench|listen`.
- `harness/skyfall_audio_capture.swift` — AVAudioEngine input tap → 16 kHz mono
  s16le PCM on stdout, JSON control lines on stderr, `--status` TCC probe and a
  4 s start watchdog (reports a pending permission prompt instead of hanging).
- `harness/tests/test_skyfall_audio.py` — 31 headless tests (fake clock, fake
  engine, scripted helper); full harness suite 476/476 green.
- `docs/skyfall-audio.md` — event contract, pipeline, model location, CLI.

No paid APIs: whisper.cpp (`/opt/homebrew/bin/whisper-cli`, 1.9.5) on a local
`ggml-base.en.bin` (148 MB, fetched from hf-mirror for $0), Apple Silicon M1 Pro.

## Machine state (probe)

| item | value |
| --- | --- |
| engine | `whisper.cpp` (available) |
| model | `~/.capy/work/skydive-audio/models/ggml-base.en.bin` |
| capture helper | compiled to `~/.capy/work/skyfall-audio/bin/skyfall-audio-capture` |
| microphone TCC | first run `notDetermined` (helper hung on the prompt; watchdog now exits 3 after 4 s); after the prompt was allowed: `authorized` |
| PyObjC Speech/AVFoundation | not installed on any Python here (`objc`/`Foundation` only in `/usr/bin/python3`) → Apple Speech not wired |

## Pre-registered expectations vs measured

Predicted before the measured passes:

1. **WAV pass (4 TTS utterances, real time through the daemon)** — endpoint →
   transcript latency = silence timeout (420 ms) + STT (~400–500 ms) → 800–950 ms;
   STT CPU 0.1–0.3 CPU-s per second of audio; WER ≤ 0.1.
2. **Partials (`partial_ms=300`)** — first partial ~0.4–0.6 s behind the audio,
   final delayed by up to one in-flight partial call.
3. **Live mic pass (`say` through the Mac speakers → built-in mic)** — same
   latency as the WAV pass, recognizer may mishear "note" as "node".

### Measured — WAV pass (`say -v Samantha` → afconvert LEI16@16000 mono, real time)

| utterance | audio ms | direct stt ms | final latency ms | stt ms | WER |
| --- | --- | --- | --- | --- | --- |
| "open the notes app and create a new note" | 2234 | 441.8 | 733.9 | 430.6 | 0.111 ("…new node.") |
| "click the save button" | 1321.6 | 387.2 | 692.7 | 418.9 | 0.0 |
| "delete the selected message and go back to the inbox" | 3014.4 | 422.0 | 878.4 | 456.7 | 0.0 |
| "show me the calendar for next friday" | 2273.7 | 406.8 | 661.1 | 418.9 | 0.0 |

- latency p50 713 ms, range 661–878 ms (predicted 800–950 → **slightly better**;
  endpointing closed at 30–60 ms granularity).
- STT child CPU: 0.11–0.22 CPU-s per audio-s (mean per call 270–315 CPU-ms for
  1.2–2.7 s utterances); daemon process CPU 23–42 ms per utterance (~0.01–0.02
  CPU-s per audio-s).
- WER: 1/9 words on u1 (the well-known "note"→"node" TTS mishearing), 0/4, 0/9, 0/7.

### Measured — partials (u3, `partial_ms=300`)

7 partials in 2.74 s of speech; partial latency (snapshot → transcript) p50
507 ms, p95 661 ms, stt p50 400 ms; final latency 934 ms (vs 878 ms without
partials — one in-flight partial call ahead of the final). First partial text
arrives ~420 ms after speech onset.

### Measured — live microphone pass (one pass, under the screen lock)

`listen --seconds 9 --partial-ms 400 --threshold 250`, with two phrases played
by `say` ~1.2 s and ~5.7 s in (speakers → MacBook mic; **not** a human voice):

| phrase | final transcript | final latency ms | stt ms | stt cpu ms | speech ms |
| --- | --- | --- | --- | --- | --- |
| "open the notes app and create a new note" | "Open the Notes app and create a new node." | 1023.2 (partials queued) | 411.5 | 295.4 | 2310 |
| "click the save button" | "Click this button." | 577.8 | 389.0 | 269.5 | 600 |

- partials streamed: "All right." → "Open the notebook." → "Open the notes app and…"
  → "Open the Notes app and create a new" → "Open the Notes app and create a new node."
  then "Please" for the second phrase before the final.
- summary: 8.58 s audio, 2.91 s speech (ratio 0.339, includes trailing silence
  in the segment), 2 finals, 6 partials, 0 errors; latency p50 577.8 ms, max
  1023.2 ms; stt p50 389.0 ms; stt CPU 0.066 CPU-s per audio-s; daemon CPU
  70.4 ms total (0.008 CPU-s per audio-s).
- recognizer: u1 again "note"→"node"; u2 "save"→"this" (speaker → mic bleed).

### Conservative reading

Live speech → transcript on this Mac is ~0.6 s for a clean short phrase
(420 ms endpoint silence + ~390–420 ms whisper.cpp on base.en), ~1 s when
partials are enabled and a partial call is in flight. CPU is ~0.07–0.22 CPU-s
per audio-s for the recognizer and ≤0.02 for the Python daemon. Endpointing
granularity is limited by the AVAudioEngine tap: macOS delivered ~100 ms PCM
batches regardless of the requested 10 ms buffer.

## Friction found

- Microphone TCC was `notDetermined` on the first launch; `AVAudioEngine.inputNode`
  blocked on the system prompt and the helper had no output. Added a 4 s
  watchdog (exit 3, `error` line) and `--status`. On a later run the prompt had
  been allowed (`authorized`) and capture worked.
- `AVAudioConverter` must be `reset()` before each reused conversion — without
  it only the first 100 ms buffer produced samples.
- The bench loop deadlocked on `done` because the worker only exited after
  `stop()`; the reader now flushes the open segment at EOF and the worker exits
  once input ended and both queues are drained.
- `flock` is not installed on this Mac (`command not found`); the screen lock
  was taken with `fcntl.flock` on `~/.capy/locks/screen.lock` (same flock(2)).
