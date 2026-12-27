"""Always-on barge-in listener: VAD -> chunked partial transcripts -> stop word.

The voice loop waits for a full endpointed utterance before it acts; a barge-in
interrupt should land in a few hundred milliseconds instead. This module runs a
second, much cheaper lane over the microphone:

    frames -> EnergySegmenter (VAD) -> growing window PCM every `chunk_ms`
           -> local STT (mlx-whisper) -> `match_stop_words` -> Change(kind="barge-in")

Only stop words are looked for (stop, wait, cancel, 等等, 停, 不对); the
transcript is never sent to a planner. Speech that does not contain one is
logged as a chunk and dropped. Silence never reaches the STT: the VAD gates the
chunking, so idle CPU is the frame RMS only.

`BargeListener.poll()` is a `harness.skyfall_loop.Source`, so it composes with
any other source (`CompositeSource`) and the loop's existing barge-in gate
cancels the pending action the moment the Change arrives. `SkyfallLoop(barge=...)`
additionally halts the loop instead of starting a new attempt for that event.
The whole lane is behind `SKYFALL_BARGE=1` (`barge_enabled()`), and the live
microphone path takes the shared `capyres` `mic` lease while it records.

    python3 -m harness.skyfall_barge listen --seconds 30 --holder jam_x
    python3 -m harness.skyfall_barge once --wav clip.wav --model ...
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from .skyfall_audio import (AUDIO_SOURCE, SAMPLE_RATE, SAMPLE_WIDTH, EnergySegmenter,
                            MicCapture, WavCapture, discover_engine)
from .skyfall_loop import Change, QueueSource

KIND_BARGE = "barge-in"

# Exact-word English stops and substring stops (CJK has no word spaces).
WORD_STOPS = ("stop", "wait", "cancel")
CJK_STOPS = ("等等", "停", "不对", "不對")
STOP_WORDS = WORD_STOPS + CJK_STOPS

CAPYRES = Path.home() / ".local" / "bin" / "capyres"


def barge_enabled() -> bool:
    """Feature flag: SKYFALL_BARGE=1|true|on enables the always-on listener."""
    return os.environ.get("SKYFALL_BARGE", "").strip().lower() in ("1", "true", "on", "yes")


def match_stop_words(text: str, words: Iterable[str] = STOP_WORDS) -> list[str]:
    """Stop words present in a (partial) transcript, in the order they appear.

    English words match as whole words only ("waiting" and "stopwatch" do not
    count); CJK words match as substrings because there are no word boundaries,
    so a bare 停 also matches 停下来 / 停车场.
    """
    if not text:
        return []
    low = text.lower()
    hits: list[tuple[int, str]] = []
    for word in words:
        if word.isascii():
            pat = rf"(?<![a-z]){re.escape(word)}(?![a-z])"
            for m in re.finditer(pat, low):
                hits.append((m.start(), word))
        else:
            start = low.find(word)
            while start >= 0:
                hits.append((start, word))
                start = low.find(word, start + len(word))
    hits.sort(key=lambda h: (h[0], -len(h[1])))
    out: list[str] = []
    for _, word in hits:
        if word not in out:
            out.append(word)
    return out


QWEN_MODEL = Path(os.environ.get(
    "SKYFALL_BARGE_QWEN_MODEL",
    Path.home() / ".capy" / "work" / "skydive-audio" / "models" / "qwen3-asr-0.6b-4bit"))


class QwenAsrEngine:
    """Qwen3-ASR-0.6B 4-bit on MLX: the multilingual keyword-spotting engine.

    whisper-base.en (the default voice lane) cannot read Chinese at all and
    whisper-base-mlx misses 停 / 等等 on short clips; qwen3-asr gets every stop
    word in our matrix at ~120-180 ms per chunk (incl. model load). Weights are
    the local copy already on this Mac (no network).
    """

    name = "qwen3-asr-0.6b-mlx"

    def __init__(self, model_path: str | Path | None = None):
        self.model_path = Path(model_path) if model_path else QWEN_MODEL
        self._model: Any = None
        self.calls = 0

    def available(self) -> tuple[bool, str]:
        if not self.model_path.exists():
            return False, f"qwen3-asr model missing at {self.model_path}"
        try:
            import mlx_audio.stt.utils  # noqa: F401
            import numpy  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            return False, f"mlx_audio/numpy not importable in this interpreter ({exc})"
        return True, "ok"

    def _load(self):
        if self._model is None:
            from mlx_audio.stt.utils import load
            self._model = load(str(self.model_path))
        return self._model

    def transcribe(self, pcm: bytes, rate: int = SAMPLE_RATE, language: str | None = None):
        from .skyfall_audio import EngineResult
        ok, why = self.available()
        if not ok:
            raise RuntimeError(why)
        if rate != SAMPLE_RATE:
            raise RuntimeError(f"qwen3-asr needs {SAMPLE_RATE} Hz PCM, got {rate}")
        import numpy as np
        audio = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768.0
        model = self._load()
        t0 = time.perf_counter()
        out = model.generate(audio, language=language if language not in (None, "auto") else None)
        stt_ms = (time.perf_counter() - t0) * 1000.0
        self.calls += 1
        text = str(getattr(out, "text", out) or "")
        return EngineResult(text, stt_ms, 0.0, self.name)


def default_engine() -> Any:
    """Qwen3-ASR when its local model is present (multilingual), else the voice engine."""
    choice = os.environ.get("SKYFALL_BARGE_ENGINE", "").strip().lower()
    if choice in ("", "qwen3", "qwen", "qwen3-asr", "qwen3-asr-0.6b-mlx"):
        q = QwenAsrEngine()
        ok, _why = q.available()
        if ok:
            return q
        if choice:
            raise SystemExit(f"SKYFALL_BARGE_ENGINE={choice} unavailable: {_why}")
    return discover_engine(language=None)


class BargeListener:
    """Always-on microphone lane: VAD + chunked partial STT + stop-word check.

    `engine` is any object with `.transcribe(pcm, rate, language) -> EngineResult`;
    `capture_factory` defaults to `MicCapture()` (live microphone). Pass
    `lambda: WavCapture(path)` for an offline, reproducible run. The listener
    implements the loop's `Source`: `poll()` drains `Change(kind="barge-in")`
    events (newest word first) without blocking.
    """

    def __init__(self, *, engine: Any, capture_factory: Callable[[], Any] | None = None,
                 stop_words: Iterable[str] = STOP_WORDS, language: str | None = None,
                 frame_ms: int = 30, threshold: float = 300.0, adaptive: bool = True,
                 min_speech_ms: float = 90.0, silence_ms: float = 300.0,
                 max_segment_ms: float = 15000.0, chunk_ms: float = 200.0,
                 min_chunk_ms: float = 240.0, window_ms: float = 2500.0,
                 clock: Callable[[], float] = time.perf_counter,
                 source: str = AUDIO_SOURCE, lease_holder: str | None = None,
                 blocking: bool = False):
        self.engine = engine
        self.capture_factory = capture_factory or (lambda: MicCapture(frame_ms=frame_ms))
        self.stop_words = tuple(stop_words)
        self.language = language
        self.frame_ms = int(frame_ms)
        self.rate = SAMPLE_RATE
        self.chunk_ms = float(chunk_ms)
        self.min_chunk_ms = float(min_chunk_ms)
        self.window_bytes = max(1, int(window_ms / 1000.0 * self.rate) * SAMPLE_WIDTH)
        self.clock = clock
        self.source = source
        self.lease_holder = lease_holder
        self.blocking = bool(blocking)
        self.segmenter = EnergySegmenter(
            rate=self.rate, frame_ms=self.frame_ms, threshold=threshold,
            min_speech_ms=min_speech_ms, silence_ms=silence_ms,
            max_segment_ms=max_segment_ms, pre_roll_ms=min(210.0, min_chunk_ms),
            tail_ms=90.0, adaptive=adaptive)
        self._out = QueueSource()
        self.capture: Any = None
        self.error: str | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.hit_event = threading.Event()
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._slot: tuple[bytes, float, float, int, float] | None = None
        self._fired_seq = 0
        self._last_submit: float | None = None
        self._reader: threading.Thread | None = None
        self._worker: threading.Thread | None = None
        self._eof = False
        self.stats: dict[str, Any] = {
            "frames": 0, "audio_ms": 0.0, "speech_ms": 0.0, "chunks": 0,
            "chunk_stt_ms": [], "chunk_audio_ms": [], "texts": [], "hits": [],
            "errors": 0,
        }
        self._speech_open_at: float | None = None

    # -- lifecycle ------------------------------------------------------------

    def start(self) -> None:
        if self.lease_holder:
            acquire_lease("mic", self.lease_holder)
        self.capture = self.capture_factory()
        self.capture.start()
        self._reader = threading.Thread(target=self._read_loop, name="barge-reader", daemon=True)
        self._worker = threading.Thread(target=self._work_loop, name="barge-worker", daemon=True)
        self._reader.start()
        self._worker.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        self._wake.set()
        try:
            self.capture.stop()
        finally:
            if self._reader is not None:
                self._reader.join(timeout=timeout)
            if self._worker is not None:
                self._worker.join(timeout=timeout)
            if self.lease_holder:
                release_lease("mic", self.lease_holder)

    def reset(self) -> None:
        """Clear the hit latch so the listener can fire again for a new task."""
        self.hit_event.clear()
        with self._lock:
            self._fired_seq = 0

    @property
    def hit(self) -> bool:
        return self.hit_event.is_set()

    @property
    def done(self) -> bool:
        return self._eof and (self._worker is None or not self._worker.is_alive())

    def poll(self) -> list[Change]:
        return self._out.poll()

    # -- threads --------------------------------------------------------------

    def _read_loop(self) -> None:
        try:
            for pcm, at in self.capture.frames():
                if self._stop.is_set():
                    break
                self._on_frame(pcm, at)
            tail = self.segmenter.flush(self.clock())
            if tail is not None and tail.seq != self._fired_seq:
                self._submit(tail.pcm, tail.started_at, tail.ended_at, tail.seq)

        except Exception as exc:  # noqa: BLE001 - a dead microphone must not crash the loop
            self.error = f"capture: {type(exc).__name__}: {exc}"
        finally:
            self._eof = True
            self._wake.set()

    def _on_frame(self, pcm: bytes, at: float) -> None:
        dur_ms = len(pcm) / SAMPLE_WIDTH / self.rate * 1000.0
        with self._lock:
            self.stats["frames"] += 1
            self.stats["audio_ms"] += dur_ms
        started, seg = self.segmenter.feed(pcm, at)
        if started is not None:
            self._speech_open_at = started
            self._last_submit = None
        if self.segmenter.speaking:
            with self._lock:
                self.stats["speech_ms"] += dur_ms
            speaking_ms = (at - self.segmenter.speech_started_at) * 1000.0
            seq = self.segmenter.seq + 1
            if seq == self._fired_seq:
                pass
            elif (speaking_ms >= self.min_chunk_ms
                  and (self._last_submit is None
                       or (at - self._last_submit) * 1000.0 >= self.chunk_ms)):
                self._submit(self.segmenter.current_pcm(), self.segmenter.speech_started_at,
                             at, seq)
                self._last_submit = at
        if seg is not None:
            self._speech_open_at = None
            if seg.seq != self._fired_seq and seg.pcm:
                self._submit(seg.pcm, seg.started_at, seg.ended_at, seg.seq)

    def _submit(self, pcm: bytes, started_at: float, ended_at: float, seq: int) -> None:
        if self.window_bytes and len(pcm) > self.window_bytes:
            pcm = pcm[-self.window_bytes:]
        with self._cond:
            while self.blocking and self._slot is not None and not self._stop.is_set():
                self._cond.wait(0.02)
            self._slot = (pcm, started_at, ended_at, seq, self.clock())
            self._cond.notify_all()
        self._wake.set()

    def _work_loop(self) -> None:
        while True:
            item = None
            with self._cond:
                if self._slot is not None:
                    item = self._slot
                    self._slot = None
                    self._cond.notify_all()
            if item is None:
                if self._eof or self._stop.is_set():
                    # drain anything submitted before EOF, then exit
                    with self._lock:
                        if self._slot is None:
                            break
                    continue
                self._wake.wait(0.05)
                self._wake.clear()
                continue
            pcm, started_at, ended_at, seq, _submitted_at = item
            self._handle(pcm, started_at, ended_at, seq)

    def _handle(self, pcm: bytes, started_at: float, ended_at: float, seq: int) -> None:
        if not pcm or seq == self._fired_seq:
            return
        try:
            result = self.engine.transcribe(pcm, self.rate, self.language)
        except Exception as exc:  # noqa: BLE001 - an STT failure must not kill the lane
            with self._lock:
                self.stats["errors"] += 1
            self.error = f"stt: {type(exc).__name__}: {exc}"
            return
        text = (getattr(result, "text", "") or "").strip()
        stt_ms = float(getattr(result, "stt_ms", 0.0) or 0.0)
        audio_ms = len(pcm) / SAMPLE_WIDTH / self.rate * 1000.0
        with self._lock:
            self.stats["chunks"] += 1
            self.stats["chunk_stt_ms"].append(stt_ms)
            self.stats["chunk_audio_ms"].append(audio_ms)
            if text:
                self.stats["texts"].append(text)
        hits = match_stop_words(text, self.stop_words)
        if not hits:
            return
        if seq == self._fired_seq:
            return
        self._fired_seq = seq
        at = self.clock()
        detail = {
            "keyword": hits[0], "keywords": hits, "text": text, "seq": seq,
            "started_at": started_at, "audio_end_at": ended_at, "emitted_at": at,
            "stt_ms": round(stt_ms, 2), "audio_ms": round(audio_ms, 1),
            "engine": getattr(result, "engine", "") or getattr(self.engine, "name", ""),
        }
        with self._lock:
            self.stats["hits"].append(detail)
        self.hit_event.set()
        self._out.push(Change(at=at, source=self.source, kind=KIND_BARGE, detail=detail))

    # -- reporting ------------------------------------------------------------

    def summary(self) -> dict:
        with self._lock:
            st = {k: (list(v) if isinstance(v, list) else v) for k, v in self.stats.items()}
        stt = sorted(st["chunk_stt_ms"])
        def pct(values: list[float], q: float) -> float | None:
            if not values:
                return None
            return round(values[min(len(values) - 1, max(0, int(round(q * (len(values) - 1)))))], 2)
        return {
            "engine": getattr(self.engine, "name", ""), "language": self.language,
            "frames": st["frames"], "audio_ms": round(st["audio_ms"], 1),
            "speech_ms": round(st["speech_ms"], 1),
            "chunks": st["chunks"], "errors": st["errors"],
            "hits": len(st["hits"]),
            "hit_words": [h["keyword"] for h in st["hits"]],
            "texts": st["texts"],
            "chunk_stt_ms": {"n": len(stt), "p50": pct(stt, 0.5), "p95": pct(stt, 0.95),
                             "max": round(stt[-1], 2) if stt else None,
                             "mean": round(sum(stt) / len(stt), 2) if stt else None},
            "chunk_audio_ms_p50": pct(sorted(st["chunk_audio_ms"]), 0.5),
            "error": self.error,
        }


# ------------------------------------------------------------ mic lease


def _capyres(*args: str) -> tuple[int, str]:
    if not CAPYRES.exists():
        return 0, "capyres not installed"
    res = subprocess.run([str(CAPYRES), *args], capture_output=True, text=True, timeout=10)
    return res.returncode, (res.stdout + res.stderr).strip()


def acquire_lease(resource: str, holder: str, *, ttl: int = 120) -> bool:
    code, out = _capyres("acquire", resource, "--holder", holder, "--ttl", str(ttl))
    if code != 0:
        raise RuntimeError(f"capyres {resource} busy: {out}")
    return True


def renew_lease(resource: str, holder: str, *, ttl: int = 120) -> bool:
    code, _ = _capyres("renew", resource, "--holder", holder, "--ttl", str(ttl))
    return code == 0


def release_lease(resource: str, holder: str) -> bool:
    code, _ = _capyres("release", resource, "--holder", holder)
    return code == 0


# ------------------------------------------------------------------------ CLI


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def _engine(args):
    if getattr(args, "model", None):
        os.environ["SKYFALL_BARGE_QWEN_MODEL"] = args.model
        os.environ["SKYFALL_MLX_MODEL"] = args.model
    engine = default_engine()
    ok, why = engine.available()
    if not ok:
        raise SystemExit(f"no local STT engine: {why}")
    if hasattr(engine, "language"):
        engine.language = None if args.language in (None, "auto") else args.language
    return engine


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m harness.skyfall_barge")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_once = sub.add_parser("once", help="run one WAV through the listener and print events")
    p_once.add_argument("--wav", required=True)
    p_once.add_argument("--language", default="auto")
    p_once.add_argument("--model", default=None)
    p_once.add_argument("--chunk-ms", type=float, default=200.0)
    p_once.add_argument("--realtime", action="store_true")

    p_listen = sub.add_parser("listen", help="live microphone; JSONL barge-in events on stdout")
    p_listen.add_argument("--seconds", type=float, default=15.0)
    p_listen.add_argument("--language", default="auto")
    p_listen.add_argument("--model", default=None)
    p_listen.add_argument("--chunk-ms", type=float, default=200.0)
    p_listen.add_argument("--holder", default=None, help="take the capyres mic lease as this holder")

    args = ap.parse_args(argv)
    engine = _engine(args)
    if args.cmd == "once":
        listener = BargeListener(engine=engine, capture_factory=lambda: WavCapture(args.wav, realtime=args.realtime),
                                 language=None if args.language == "auto" else args.language,
                                 chunk_ms=args.chunk_ms)
        listener.start()
        listener._reader.join()
        listener._worker.join(timeout=10.0)
        listener.stop()
        for ch in listener.poll():
            _print({"kind": ch.kind, **ch.detail})
        _print({"summary": listener.summary()})
        return 0
    listener = BargeListener(engine=engine, language=None if args.language == "auto" else args.language,
                             chunk_ms=args.chunk_ms, lease_holder=args.holder)
    listener.start()
    deadline = time.perf_counter() + args.seconds
    try:
        while time.perf_counter() < deadline:
            for ch in listener.poll():
                print(json.dumps({"kind": ch.kind, **ch.detail}, ensure_ascii=False), flush=True)
            time.sleep(0.02)
    except KeyboardInterrupt:
        pass
    finally:
        listener.stop()
    _print({"summary": listener.summary()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
