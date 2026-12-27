# Barge-in by keyword: always-on listener measured on TTS WAVs

2026-12-27, M1 Pro (32 GB), local only, $0. Code: `harness/skyfall_barge.py` behind
`SKYFALL_BARGE=1`, `harness/skyfall_loop.py` (halt on barge event),
`harness/skyfall_agent.py` (`abort` between steps). Full JSON:
`results/barge-in.json`. Eval corpus in `~/.capy/work/barge-eval/corpus`
(`experiments/barge_corpus.py`).

**Verdict: fit as an opt-in reducer of wasted actions, not as a safety-critical
stop.** On ordinary speech the listener produced **0 false triggers in 52 clean
utterances and 0 in 104 noisy copies**; keyword→loop-halt latency was **p50
75.8 ms, p99 332.4 ms (n=36, 36/36 detected)**; idle CPU was **0.98 % of one
core**, 63.8 % while someone talks continuously. The costs: recall was 13/15 on
positive clips (missed a short "wait" heard as "Way", and "cancel that" heard as
"Cancelled that"), and 3/14 near-miss utterances triggered (a misheard "stopgap"
→ "User stop", and 停 inside 停车场/停车). A false trigger wastes the current task
but cannot corrupt state: the loop only cancels the pending action.

## Setup

- **Listener**: `EnergySegmenter` VAD (adaptive threshold 300, min speech 90 ms,
  silence 300 ms), growing speech window chunked every 200 ms (first chunk at
  240 ms, max window 2.5 s), one local STT call per chunk, then a stop-word
  check (`stop`, `wait`, `cancel` as whole words; `等等`, `停`, `不对`/`不對` as
  substrings). No endpoint wait: the word can fire from a partial report of the
  growing window.
- **Engine**: Qwen3-ASR-0.6B 4-bit on MLX (`mlx_audio`, local weights), warm
  p50 ≈ 149.9 ms / chunk, p95 166.1 ms. Whisper base.en cannot be used: it is
  English-only ("停" → "Kim Yisa"); multilingual whisper-base-mlx also missed
  停/等等 on short clips ("停" → "Thank you", "等等" → "").
- **Corpus**: macOS TTS (`say` + `afconvert`, 16 kHz mono). 52 ordinary
  utterances (32 en: Samantha/Daniel; 20 zh: Tingting/Meijia), 14 near-miss,
  15 positive stop-word clips, room-tone (RSS 25) and loud noise (RSS 500).
  This is clean synthetic speech, not a human microphone recording; see limits.

## False triggers (offline replay, every chunk transcribed)

| speech set | n | triggers | rate |
| --- | ---: | ---: | ---: |
| ordinary clean | 52 | 0 | 0.0 % |
| ordinary + noise σ=120 | 52 | 0 | 0.0 % |
| ordinary + noise σ=400 | 52 | 0 | 0.0 % |
| room tone (20 s) | 1 | 0 | 0.0 % |
| near-miss (incl. Chinese 停车场) | 14 | 3 | 21.4 % |

The three near-miss triggers:
- `Use a stopgap measure for now.` → heard `User stop.` (`stop`)
- `这附近有没有停车场？` → heard as spoken, matches `停` (parking lot)
- `停车费多少钱？` → heard `停车。`, matches `停`

Positive recall was **13/15** (86.7 %): `wait` (Samantha) was heard as `Way.`,
and `cancel that` was heard as `Cancelled that.` (the matcher needs the whole
word `cancel`). Both are real misses on short utterances of exactly the word a
user would say first.

## Detection latency: keyword acoustic end → running loop halted

36 real-time trials (12 keyword clips × 3 repeats; loop = real `SkyfallLoop`
with a fake 50 ms tree read, 20 ms act and a 120 ms tick source; halt =
`loop.halted`). Keyword end is the trimmed clip end on the WAV timeline; "fired
before end" means the model completed the word from a partial window.

| component | n | p50 ms | p95 ms | p99 ms | max ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| **keyword end → loop halt (total)** | 36 | **75.8** | **316.6** | **332.4** | 332.4 |
| keyword end → barge event (listener) | 36 | 33.9 | 296.5 | 303.2 | 303.2 |
| barge event → loop halt (loop poll) | 36 | 32.4 | 60.8 | 83.7 | 83.7 |
| total, English keywords | 18 | 86.8 | 319.6 | 332.4 | 332.4 |
| total, Chinese keywords | 18 | 28.9 | 252.8 | 297.6 | 297.6 |

Detected 36/36; min −54.4 ms (5 trials fired before the acoustic end). The
event-to-halt leg is the loop's existing gate poll: it cancels the pending
action, then halts instead of starting a new attempt.

## CPU of the always-on listener (in-process, one core = 100 %)

| arm | wall s | CPU s | CPU % | chunks |
| --- | ---: | ---: | ---: | ---: |
| room tone 40 s (idle) | 40.05 | 0.394 | **0.98 %** | 0 |
| ordinary speech 157.5 s continuous | 157.88 | 100.65 | **63.75 %** (38.3 CPU-s per audio-min) | 764 |

Idle is the capture frame RMS only; the STT is never called in silence. While
someone speaks, one chunk per 200 ms costs ~150 ms of CPU (GPU Metal work is in
addition and not counted here), so a person talking continuously saturates
about 2/3 of one core. `chunk_ms` is the knob (200 → 300 ms saves a third of
the speech cost at +~100 ms worst-case latency).

## Memory over 30 minutes

Real-time soak over a mixed loop of ordinary + positive clips with 0.7 s gaps
(`experiments/barge_measure.py soak --minutes 30`), RSS sampled every 30 s.
The runner capped the process at its 1800 s limit just after the 29.7 min
sample; 59 samples cover the full window.

| t | RSS MB | chunks | hits |
| ---: | ---: | ---: | ---: |
| 0.5 min | 1087 | 113 | 0 |
| 5.5 min | 1043 | 769 | 0 |
| 15.6 min | 1043 | 3804 | 61 |
| 25.6 min | 927 | 5651 | 91 |
| 29.7 min | 935 | 7242 | 122 |

No growth: first to last sample −153 MB (the model is loaded before the first
sample; RSS drops ~100 MB around 25 min when the MLX buffer cache is released).
Max − min over the 30 minutes was 166 MB. The soak's combined CPU over 1781 s
was 882 s = 49.5 % of one core average (0.7 s gaps included; 7242 chunks).

## Live microphone

Not exercised with speech: the 8 s idle smoke (`python3 -m
harness.skyfall_barge listen --seconds 8 --holder <thread>`, taking/releasing
the `capyres mic` lease) opened the real `MicCapture` helper, delivered 253
frames / 7.6 s audio, 0 chunks (quiet room), 0 hits, lease free after. All
latency/false-trigger numbers come from WAV replay through the same
`WavCapture` frame interface; the acoustic microphone path with a human voice
was not run (night, nobody speaking at the Mac).

## Limits

- TTS voices, not human recordings, and only 52 ordinary utterances. Real speech
  adds ASR errors (one already showed up as the "stopgap" false trigger) and the
  English word "wait" is common in ordinary conversation — the ordinary corpus
  contained no standalone `wait`, so the false-trigger rate for people saying
  "wait" for other reasons is untested and would be higher.
- A short sole word can be missed ("wait" → "Way") or fire early (partial
  window). The 停 substring will always fire on 停车场/停车.
- One process; latency is measured with a fake loop, not with the live driver.

## Files

- `harness/skyfall_barge.py`, `harness/skyfall_loop.py`, `harness/skyfall_agent.py`
- `harness/skyfall_audio.py` (`WavCapture.started_at`)
- `harness/tests/test_skyfall_barge.py`
- `experiments/barge_corpus.py`, `experiments/barge_measure.py`
- `docs/barge-in.md`, `results/barge-in.md`, `results/barge-in.json`
