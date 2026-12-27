# Barge-in by keyword (always-on listener)

A second, cheap audio lane that runs while the main loop is working. It does
not wait for an endpointed utterance: it VAD-gates the microphone, transcribes
a growing window every 200 ms, and looks for six stop words only:

    stop · wait · cancel · 等等 · 停 · 不对 (plus 不對)

A hit is a `Change(source="audio", kind="barge-in", detail={keyword, text, ...})`.
Feeding it into `SkyfallLoop` cancels the pending action at the next gate
(observe / decide / commit) and, with `barge=...`, stops the loop instead of
starting a new attempt. `SkyfallAgent(abort=...)` stops the multi-step task
between steps.

Everything is behind one flag: `SKYFALL_BARGE=1` (`barge_enabled()`); with the
flag off none of this code is constructed by the voice lane.

## Files

| file | role |
| --- | --- |
| `harness/skyfall_barge.py` | `match_stop_words`, `BargeListener`, `QwenAsrEngine`, `default_engine`, capyres mic lease helpers, CLI |
| `harness/skyfall_loop.py` | `SkyfallLoop(..., barge=predicate)`: a barge event halts the loop (`loop.halted`), no new attempt starts |
| `harness/skyfall_agent.py` | `SkyfallAgent(..., abort=callable)`: checked before every step, `status="cancelled"` |
| `experiments/barge_corpus.py` | builds the TTS eval corpus in `~/.capy/work/barge-eval/corpus` |
| `experiments/barge_measure.py` | false-trigger / latency / CPU / soak measurements |
| `results/barge-in.md` | measured numbers and the fit verdict |

## Engine

`default_engine()` picks **Qwen3-ASR-0.6B 4-bit on MLX** (`mlx_audio`,
weights already at `~/.capy/work/skydive-audio/models/qwen3-asr-0.6b-4bit`)
when it is present, else the voice lane's engine. Whisper base.en cannot read
Chinese at all ("停" → "Kim Yisa"), so it cannot be the keyword listener for the
CJK stop words; `SKYFALL_BARGE_ENGINE=whisper` forces it for comparison.
`SKYFALL_BARGE_QWEN_MODEL` overrides the model path.

Chunks are ~130-190 ms of CPU each regardless of window size (whisper/Qwen pad
to a fixed encoder window), so the cadence (`chunk_ms=200`) is the cost knob.
The window is capped at 2.5 s and rolls forward.

## Wiring it up

```python
from harness.skyfall_loop import CompositeSource
from harness.skyfall_barge import BargeListener, default_engine, barge_enabled

listener = None
if barge_enabled():
    listener = BargeListener(engine=default_engine(), lease_holder=my_thread_code)
    listener.start()                      # acquires the capyres mic lease

source = CompositeSource(screen_source, listener)   # poll() merges both
loop = SkyfallLoop(query, source=source, ..., barge=lambda c: c.kind == "barge-in")
records = loop.run(seconds=...)           # stops as soon as a stop word lands
agent = SkyfallAgent(device, ..., abort=(listener.hit_event.is_set if listener else None))
```

`BargeListener` implements `Source` (`poll()`) and exposes `hit_event`,
`hit`, `reset()`, `summary()`. `start()`/`stop()` take and release
`capyres mic --holder <holder>` so the microphone is never held while another
thread records; the listener never touches the screen or the screen lock.

## CLI

```bash
# one WAV through the real lane (Qwen + VAD + chunking), JSON events
~/.capy/work/skydive-audio/venv/bin/python -m harness.skyfall_barge once --wav clip.wav

# live microphone for 10 s, taking the shared mic lease as <holder>
~/.capy/work/skydive-audio/venv/bin/python -m harness.skyfall_barge listen \
    --seconds 10 --holder <thread-code>
```

## Measurement commands

```bash
PY=~/.capy/work/skydive-audio/venv/bin/python
$PY experiments/barge_corpus.py                       # ~2 min of TTS
$PY experiments/barge_measure.py false-triggers       # ~6 min
$PY experiments/barge_measure.py latency --repeats 3  # ~35 s, real time
$PY experiments/barge_measure.py cpu                  # ~3.5 min, real time
$PY experiments/barge_measure.py soak --minutes 30    # 30 min real time
```

All runs replay WAVs through `WavCapture`, the same frame interface the live
microphone uses; no screen work and no live microphone except the 8 s idle
smoke noted in the results.
