# Skyfall audio lane — microphone to transcript `Change`

`harness/skyfall_audio.py` is the audio source for the event-driven loop in
`harness/skyfall_loop.py`. It captures the default microphone, endpoints
utterances, transcribes them locally with whisper.cpp and emits the same
`Change(at, source, kind, detail)` records that screen / AX changes use, so a
loop or agent can consume both through one `CompositeSource`:

```python
from harness.skyfall_audio import AudioDaemon, MicCapture, discover_engine
from harness.skyfall_loop import CompositeSource

audio = AudioDaemon(engine=discover_engine(), capture=MicCapture(), partial_ms=0.0)
with audio:
    source = CompositeSource(screen_source, audio)
    # source.poll() now returns screen changes and audio transcript changes
```

## Events

| kind | `Change.at` | `detail` |
| --- | --- | --- |
| `speech-start` | speech onset (pre-roll start) | `seq` |
| `transcript.partial` | end of the audio snapshot | `text`, `is_final=false`, `stt_ms`, `latency_ms`, `audio_ms`, `seq` |
| `transcript` | end of the last speech frame | `text`, `is_final=true`, `started_at`, `ended_at`, `emitted_at`, `stt_ms`, `latency_ms`, `cpu_ms`, `audio_ms`, `rms`, `engine`, `seq` |

`at` is on the loop's `perf_counter` clock. Because `at` is the moment speech
ended, `SkyfallLoop`'s `react_ms = act_started - event_at` contains the STT
latency (and the endpointing silence timeout) in addition to decide + act.

`latency_ms = emitted_at - ended_at` is endpoint → transcript. With
`partial_ms > 0`, the growing utterance is re-transcribed on that cadence and
`transcript.partial` events arrive while the user is still talking; when a
final exists, pending partials are dropped, and an in-flight partial can delay
the final by up to one STT call.

## Pipeline

1. **Capture** — `skyfall_audio_capture.swift` (AVAudioEngine input tap) writes
   16 kHz mono s16le PCM to stdout and JSON control lines (`starting`, `ready`,
   `error`, `stats`) to stderr. `MicCapture` runs it and slices the stream into
   30 ms frames stamped with `perf_counter` arrival. The helper exits 3 after a
   4 s watchdog if macOS holds the start behind the microphone TCC prompt, and
   `--status` reports `authorized|denied|notDetermined` without touching the
   engine. `WavCapture` feeds a 16 kHz mono WAV instead (real-time, or on a
   `FakeClock` for tests).
2. **Endpointing** — `EnergySegmenter`: frame RMS with an adaptive noise-floor
   threshold, `min_speech_ms` confirmation against clicks, `pre_roll_ms` in
   front of the first speech frame, closes after `silence_ms` below threshold
   (or `max_segment_ms`), and keeps `tail_ms` of silence for the recognizer.
   `ended_at` is the last speech frame, not the end of the silence wait.
3. **STT** — `WhisperCppEngine` shells out to `whisper-cli -m <model> -f <wav>
   -l en -nt -np -t 4` on a temp WAV per utterance; `stt_ms` is wall time and
   `cpu_ms` the child's user+sys rusage. `StubEngine` is returned by
   `discover_engine()` when `whisper-cli` or a model is missing: the daemon
   still segments speech and records `errors` + `error` instead of emitting.
4. **Daemon** — reader thread (capture → segmenter → partial snapshots /
   finals queue) and one STT worker thread; `poll()` drains `Change` records
   without blocking.

## Local model

`discover_engine()` looks for `whisper-cli` and for a `ggml-*.bin` model in
`~/.capy/work/skydive-audio/models/` (then `~/.capy/work/skyfall-audio/models`,
`~/.cache/whisper.cpp`), preferring `ggml-small.en` > `ggml-base.en` >
`ggml-small` > `ggml-base` > `ggml-tiny*`. Homebrew's whisper.cpp ships only a
575 KB `for-tests-ggml-tiny.bin`; it is ignored. The 148 MB `ggml-base.en.bin`
was fetched from the whisper.cpp Hugging Face repo via the mirror
(`https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin`).
Override with `SKYFALL_WHISPER_MODEL`, `SKYFALL_WHISPER_MODEL_DIR` or
`SKYFALL_WHISPER_CLI`.

Apple's Speech framework is not wired: the PyObjC `Speech`/`AVFoundation`
bindings are not installed on any Python on this Mac, and SFSpeechRecognizer
needs its own TCC grant; whisper.cpp with a local model was available and is
the engine.

## Engines (`SKYFALL_STT`)

| value | engine | notes |
| --- | --- | --- |
| unset | `WhisperCppEngine` | local `whisper-cli` + ggml model, one process per utterance |
| `mlx` | `MlxWhisperEngine` | in-process mlx-whisper, Apple Silicon, ~90–250 ms warm, English only |
| `groq` | `GroqWhisperEngine` | `whisper-large-v3-turbo` or `whisper-large-v3` on Groq's OpenAI-compatible endpoint; key `GROQ_API_KEY`, model `SKYFALL_GROQ_MODEL`, proxy `SKYFALL_GROQ_PROXY` (this Mac's TUN fake-IP needs `http://127.0.0.1:7890`), `language` `auto` for en+zh |

Groq numbers (TTS corpus, 2026-12-28/29): `whisper-large-v3` WER **2.1 %** en
(32/32) and CER **1.7 %** zh (20/20), STT p50 0.5–1.7 s (run-to-run) and
p95 3.1 s; `whisper-large-v3-turbo` WER 3.7 % en / CER 0.9 % zh on the subset
that got through, STT p50 ~0.7 s — but its free tier is 100 requests/day
(`whisper-large-v3` is 10 RPM, so pace requests ~7 s apart). A 429 is retried
after the `Retry-After` / "try again in …" hint, up to `tries`. The HTTP
connection is kept alive between calls (through the local proxy a fresh TLS
handshake fails often). See `experiments/groq_stt_bench.py` and
`experiments/voice_chain_bench.py`.

## CLI

```bash
python3 -m harness.skyfall_audio probe                 # engine, model, helper, mic TCC state
python3 -m harness.skyfall_audio probe --mic-seconds 1.5   # also open the mic briefly
python3 -m harness.skyfall_audio bench --wav u3.wav --ref "delete the selected message and go back to the inbox" --partial-ms 300
python3 -m harness.skyfall_audio listen --seconds 10 --partial-ms 400   # JSONL events on stdout
```

`bench` reports direct engine passes (`stt_ms`, `cpu_ms`, WER) and a streamed
pass through the daemon (final `latency_ms`, partials, daemon CPU).

## Tests

`python3 -m unittest harness.tests.test_skyfall_audio` — 31 tests, no mic, no
whisper binary, fake clock: segmenter state machine, WAV capture, daemon
events/latency bookkeeping, partial-then-final, a scripted helper for
`MicCapture`, whisper argv/parsing with a fake command, model discovery
preference, stub fallback, probe JSON, bench shape, and an end-to-end
`SkyfallLoop` run driven by a transcript `Change` where `react_ms` includes the
STT time.
