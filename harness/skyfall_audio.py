"""Audio events for the Skydive loop: microphone -> local speech-to-text -> Change.

The event-driven loop (`harness.skyfall_loop`) consumes `Change(at, source,
kind, detail)` records from any `Source.poll()`. This module is the audio lane:
a daemon that captures the default microphone through an AVAudioEngine helper
(`skyfall_audio_capture.swift`), endpoints speech with an energy segmenter,
transcribes each utterance with whisper.cpp (local model, no network, no paid
API), and pushes the result into the same stream as screen/AX changes:

    with AudioDaemon(engine=discover_engine(), capture=MicCapture()) as audio:
        source = CompositeSource(capture_source, audio)
        # audio.poll() -> [Change(source="audio", kind="speech-start"|"transcript.partial"|"transcript")]

`Change.at` is the perf_counter time the utterance ended (the moment the last
speech frame arrived), so the loop's `react_ms` = speech end -> transcript ->
decide -> act includes STT latency.  `detail["latency_ms"]` is the endpoint ->
transcript time (`emitted_at - ended_at`) and `detail["stt_ms"]` the engine call.

Everything below the microphone is injectable: `WavCapture` feeds a 16 kHz mono
WAV at real-time pace (or on a fake clock), `StubEngine` stands in when no
local model exists, and any object with `.transcribe(pcm, rate, language)` can
be the engine. `python3 -m harness.skyfall_audio probe|bench|listen` is the CLI.

The local model lives in `~/.capy/work/skydive-audio/models/ggml-*.bin`
(`ggml-base.en.bin` 148 MB from the whisper.cpp Hugging Face repo). The
homebrew cellar only ships `for-tests-ggml-tiny.bin`, a toy model; it is
ignored unless named explicitly.
"""

from __future__ import annotations

import argparse
import array
import json
import math
import os
import queue
import resource
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import uuid
import threading
import time
import wave
from collections import deque
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Iterator, Protocol

from .skyfall_loop import Change, QueueSource

HERE = Path(__file__).resolve().parent
SWIFT_SRC = HERE / "skyfall_audio_capture.swift"
BUILD_DIR = Path(os.environ.get("SKYFALL_AUDIO_DIR", Path.home() / ".capy" / "work" / "skyfall-audio"))
BINARY = BUILD_DIR / "bin" / "skyfall-audio-capture"
MODEL_DIRS = [
    Path(os.environ.get("SKYFALL_WHISPER_MODEL_DIR", Path.home() / ".capy" / "work" / "skydive-audio" / "models")),
    BUILD_DIR / "models",
    Path.home() / ".cache" / "whisper.cpp",
]

SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2          # s16le
KIND_SPEECH_START = "speech-start"
KIND_PARTIAL = "transcript.partial"
KIND_FINAL = "transcript"
AUDIO_SOURCE = "audio"

# Model preference: better English models first; multilingual ones after them.
_MODEL_PREFERENCE = (
    "ggml-small.en.bin", "ggml-base.en.bin", "ggml-small.bin", "ggml-base.bin",
    "ggml-tiny.en.bin", "ggml-tiny.bin",
)


class AudioError(RuntimeError):
    """The capture helper could not start or reported an error."""


class PermissionPending(AudioError):
    """The capture helper timed out waiting for the macOS microphone prompt."""


class STTUnavailable(RuntimeError):
    """No local speech-to-text engine is usable on this machine."""


# ------------------------------------------------------------------ sampling


def frame_rms(pcm: bytes) -> float:
    """Root-mean-square of s16le PCM (0.0 for an empty frame)."""
    n = len(pcm) // SAMPLE_WIDTH
    if n <= 0:
        return 0.0
    a = array.array("h")
    a.frombytes(pcm[: n * SAMPLE_WIDTH])
    if sys.byteorder == "big":
        a.byteswap()
    return math.sqrt(sum(v * v for v in a) / n)


def pcm_to_wav_bytes(pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    buf = BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(SAMPLE_WIDTH)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def read_pcm_wav(path: str | Path) -> tuple[bytes, int]:
    """Read a 16-bit mono WAV; anything else is an error (convert with afconvert)."""
    with wave.open(str(path), "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != SAMPLE_WIDTH:
            raise AudioError(
                f"{path}: need mono 16-bit PCM, got {w.getnchannels()} ch / "
                f"{w.getsampwidth() * 8} bit (afconvert -f WAVE -d LEI16@16000 -c 1 in out)")
        return w.readframes(w.getnframes()), w.getframerate()


def suggest_threshold(pcm: bytes, *, frame_ms: int = 30, rate: int = SAMPLE_RATE) -> float:
    """Energy threshold for a recording with no known noise floor."""
    step = max(1, rate * frame_ms // 1000) * SAMPLE_WIDTH
    levels = sorted(frame_rms(pcm[i:i + step]) for i in range(0, len(pcm), step))
    if not levels:
        return 300.0
    p90 = levels[int(0.9 * (len(levels) - 1))]
    return float(max(80.0, min(3000.0, 0.12 * p90)))


# ------------------------------------------------------------------- capture


class Capture(Protocol):
    """Audio input: frames of s16le mono PCM stamped with perf_counter arrival."""

    rate: int

    def start(self) -> None: ...
    def frames(self) -> Iterator[tuple[bytes, float]]: ...
    def stop(self) -> None: ...


def ensure_helper(rebuild: bool = False) -> Path:
    """Compile the AVAudioEngine helper if missing or older than its source."""
    if BINARY.exists() and not rebuild and BINARY.stat().st_mtime >= SWIFT_SRC.stat().st_mtime:
        return BINARY
    BINARY.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "swiftc", "-O", "-swift-version", "5", "-o", str(BINARY), str(SWIFT_SRC),
        "-framework", "AVFoundation", "-framework", "Foundation",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise AudioError(f"swiftc failed:\n{res.stderr[-2000:]}")
    return BINARY


def mic_status(binary: Path | None = None) -> str:
    """TCC state for the microphone without touching the engine: authorized|denied|notDetermined|..."""
    exe = binary or ensure_helper()
    try:
        res = subprocess.run([str(exe), "--status"], capture_output=True, text=True, timeout=10)
    except Exception as exc:  # noqa: BLE001 - status is advisory
        return f"unknown ({exc})"
    for line in res.stderr.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("type") == "status":
            return str(msg.get("mic", "unknown"))
    return "unknown"


class MicCapture:
    """Default-input microphone via the skyfall-audio-capture helper (AVAudioEngine).

    stdout is raw 16 kHz mono s16le PCM; stderr is JSON control lines (`starting`,
    `ready`, `error`, `stats`). The helper also reports permission problems: if
    macOS holds the start behind the microphone prompt it exits 3 after 4 s and
    `self.error_msg` says so. `command` replaces the helper (tests, fake mics).
    """

    def __init__(self, *, frame_ms: int = 30, rate: int = SAMPLE_RATE,
                 command: list[str] | None = None, max_seconds: float = 0.0,
                 binary: Path | None = None, start_timeout: float = 8.0):
        self.rate = int(rate)
        self.frame_ms = int(frame_ms)
        self.command = command
        self.max_seconds = float(max_seconds)
        self.binary = binary
        self.start_timeout = float(start_timeout)
        self.proc: subprocess.Popen | None = None
        self.ready: dict = {}
        self.stats: dict = {}
        self.messages: list[dict] = []
        self.error_msg: str | None = None
        self._err_thread: threading.Thread | None = None
        self._ready_ev = threading.Event()

    def _cmd(self) -> list[str]:
        if self.command:
            return list(self.command)
        exe = self.binary or ensure_helper()
        cmd = [str(exe), "--rate", str(self.rate), "--frame-ms", str(self.frame_ms)]
        if self.max_seconds > 0:
            cmd += ["--max-seconds", str(self.max_seconds)]
        return cmd

    def _drain_stderr(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        for raw in self.proc.stderr:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                msg = {"type": "log", "message": line}
            self.messages.append(msg)
            if msg.get("type") == "ready":
                self.ready = msg
                self._ready_ev.set()
            elif msg.get("type") == "error":
                self.error_msg = str(msg.get("message", "capture error"))
            elif msg.get("type") == "stats":
                self.stats = msg
        self._ready_ev.set()

    def start(self) -> None:
        self.proc = subprocess.Popen(self._cmd(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     bufsize=0)
        self._err_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._err_thread.start()

    def frames(self) -> Iterator[tuple[bytes, float]]:
        assert self.proc is not None and self.proc.stdout is not None
        frame_bytes = max(1, self.rate * self.frame_ms // 1000) * SAMPLE_WIDTH
        buf = bytearray()
        fd = self.proc.stdout
        while True:
            chunk = fd.read(frame_bytes - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) >= frame_bytes:
                at = time.perf_counter()
                yield bytes(buf[:frame_bytes]), at
                del buf[:frame_bytes]
        # A short final frame is still audio; keep it rather than dropping it.
        if buf:
            yield bytes(buf), time.perf_counter()

    def stop(self) -> None:
        if self.proc is None:
            return
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=2.0)
        if self._err_thread is not None:
            self._err_thread.join(timeout=2.0)
        if self.proc.stdout is not None:
            try:
                self.proc.stdout.close()
            except Exception:  # noqa: BLE001 - best-effort close
                pass
        if self.proc.stderr is not None:
            try:
                self.proc.stderr.close()
            except Exception:  # noqa: BLE001
                pass


class WavCapture:
    """A 16 kHz mono WAV played as frames, paced by `clock`/`sleep`.

    Default is real time (perf_counter/time.sleep). Passing a `FakeClock`'s
    `now`/`sleep` advances that clock 30 ms per frame instead, so the whole
    daemon runs headless and instantly. Without `sleep` (and not real-time)
    frame timestamps are synthetic `t0 + i * frame_dur`.
    """

    def __init__(self, path: str | Path, *, frame_ms: int = 30, realtime: bool = True,
                 clock: Callable[[], float] | None = None,
                 sleep: Callable[[float], None] | None = None):
        self.path = Path(path)
        self.frame_ms = int(frame_ms)
        self.realtime = bool(realtime)
        self.clock = clock or time.perf_counter
        if sleep is not None:
            self.sleep: Callable[[float], None] | None = sleep
        elif realtime:
            self.sleep = time.sleep
        else:
            self.sleep = None
        self.rate = SAMPLE_RATE
        self._pcm = b""
        self._pos = 0
        self.started_at: float | None = None

    def start(self) -> None:
        pcm, rate = read_pcm_wav(self.path)
        self._pcm = pcm
        self.rate = rate
        self._pos = 0

    def frames(self) -> Iterator[tuple[bytes, float]]:
        step = max(1, self.rate * self.frame_ms // 1000) * SAMPLE_WIDTH
        started = self.clock()
        self.started_at = started
        i = 0
        while self._pos < len(self._pcm):
            chunk = self._pcm[self._pos:self._pos + step]
            self._pos += step
            i += 1
            due = started + (i * step / SAMPLE_WIDTH) / self.rate
            if self.sleep is not None:
                delay = due - self.clock()
                if delay > 0:
                    self.sleep(delay)
                at = max(due, self.clock())
            else:
                at = due
            yield chunk, at

    def stop(self) -> None:
        return None


# ----------------------------------------------------------------- segmenter


@dataclass
class SpeechSegment:
    """One endpointed utterance: PCM plus perf_counter bounds."""

    seq: int
    started_at: float
    ended_at: float
    pcm: bytes
    rms: float = 0.0
    forced: bool = False          # cut by max_segment_ms, not by silence


class EnergySegmenter:
    """Endpointing on frame energy: speech starts after `min_speech_ms` above
    the threshold and ends after `silence_ms` below it (or at `max_segment_ms`).

    Frames arrive with `at` = arrival time (frame end); a frame covers
    [at - frame_dur, at]. `started_at` includes `pre_roll_ms` of audio before the
    first above-threshold frame (so a soft first consonant is not clipped), and
    the emitted PCM carries `tail_ms` of trailing silence for the recognizer.
    `ended_at` is the end of the last speech frame, which is the clock the
    speech-to-transcript latency is measured from.

    With `adaptive` on, the threshold is floored by a slowly-tracked noise
    floor so a noisy room does not keep the segmenter open.
    """

    def __init__(self, *, rate: int = SAMPLE_RATE, frame_ms: int = 30,
                 threshold: float = 300.0, min_speech_ms: float = 150.0,
                 silence_ms: float = 420.0, max_segment_ms: float = 12000.0,
                 pre_roll_ms: float = 240.0, tail_ms: float = 150.0,
                 adaptive: bool = True, noise_gain: float = 3.5, noise_cap: float = 1500.0):
        self.rate = int(rate)
        self.frame_ms = int(frame_ms)
        self.frame_dur = self.frame_ms / 1000.0
        self.threshold = float(threshold)
        self.min_speech_ms = float(min_speech_ms)
        self.silence_ms = float(silence_ms)
        self.max_segment_ms = float(max_segment_ms)
        self.tail_ms = float(tail_ms)
        self.adaptive = bool(adaptive)
        self.noise_gain = float(noise_gain)
        self.noise_cap = float(noise_cap)
        self.pre_frames = max(1, int(math.ceil(pre_roll_ms / self.frame_ms)))
        self._pre: deque[tuple[bytes, float, float]] = deque(maxlen=self.pre_frames)
        self._frames: list[bytes] = []
        self._tail: list[bytes] = []
        self._speech_end_at = 0.0
        self._speech_start_at = 0.0
        self._speech_rms: list[float] = []
        self._pending_frames: list[tuple[bytes, float, float]] = []
        self._pending_start_at = 0.0
        self._silence_ms = 0.0
        self._state = "idle"          # idle | pending | speech
        self.noise_floor: float | None = None
        self.seq = 0

    # -- helpers ------------------------------------------------------------

    def effective_threshold(self) -> float:
        floor = self.noise_floor or 0.0
        return max(self.threshold, min(self.noise_gain * floor, self.noise_cap)) if self.adaptive else self.threshold

    @property
    def speaking(self) -> bool:
        return self._state == "speech"

    @property
    def speech_started_at(self) -> float:
        return self._speech_start_at

    def current_pcm(self) -> bytes:
        """Speech audio collected so far for the open utterance (partials)."""
        if self._state != "speech":
            return b""
        return b"".join(self._frames)

    def _close(self, *, forced: bool = False) -> SpeechSegment:
        pcm = b"".join(self._frames + self._tail)
        rms = (sum(self._speech_rms) / len(self._speech_rms)) if self._speech_rms else 0.0
        self.seq += 1
        seg = SpeechSegment(self.seq, self._speech_start_at, self._speech_end_at, pcm,
                            rms=float(rms), forced=forced)
        self._frames, self._tail, self._speech_rms = [], [], []
        self._pending_frames = []
        self._silence_ms = 0.0
        self._state = "idle"
        return seg

    # -- state machine --------------------------------------------------------

    def feed(self, pcm: bytes, at: float) -> tuple[float | None, SpeechSegment | None]:
        """Consume one frame; returns (speech_start_time, finished_segment)."""
        level = frame_rms(pcm)
        start = at - self.frame_dur
        thresh = self.effective_threshold()
        above = level >= thresh

        if self._state == "idle":
            if not above and self.adaptive:
                if self.noise_floor is None:
                    self.noise_floor = level
                elif level < thresh:
                    self.noise_floor = 0.95 * self.noise_floor + 0.05 * level
            if above:
                self._pending_frames = list(self._pre) + [(pcm, start, at)]
                self._pending_start_at = (self._pre[0][1] if self._pre else start)
                self._state = "pending"
                self._silence_ms = 0.0
            self._pre.append((pcm, start, at))
            return None, None

        if self._state == "pending":
            if above:
                self._pending_frames.append((pcm, start, at))
                self._pre.append((pcm, start, at))
                if len(self._pending_frames) * self.frame_ms >= self.min_speech_ms:
                    self._state = "speech"
                    self._speech_start_at = self._pending_start_at
                    self._speech_end_at = at
                    self._speech_rms = [frame_rms(f[0]) for f in self._pending_frames]
                    self._frames = [f[0] for f in self._pending_frames]
                    self._pending_frames = []
                    self._silence_ms = 0.0
                    self._tail = []
                    return self._speech_start_at, None
                return None, None
            # a short blip: back to idle, keep the frames as pre-roll candidates
            self._pending_frames = []
            self._pre.append((pcm, start, at))
            self._state = "idle"
            return None, None

        # state == speech
        if above:
            if self._silence_ms > 0:
                # the pause was shorter than silence_ms: the utterance continues
                self._frames.extend(self._tail)
                self._silence_ms = 0.0
            self._frames.append(pcm)
            self._speech_rms.append(level)
            self._speech_end_at = at
            self._tail = []
            self._pre.append((pcm, start, at))
            if (self._speech_end_at - self._speech_start_at) * 1000.0 >= self.max_segment_ms:
                return None, self._close(forced=True)
            return None, None

        # below threshold while speaking: trailing silence
        self._tail.append(pcm)
        self._pre.append((pcm, start, at))
        self._silence_ms += self.frame_dur * 1000.0
        tail_frames = int(math.ceil(self.tail_ms / self.frame_ms))
        if len(self._tail) > tail_frames:
            self._tail = self._tail[-tail_frames:]
        if self._silence_ms >= self.silence_ms:
            forced = (self._speech_end_at - self._speech_start_at) * 1000.0 >= self.max_segment_ms
            return None, self._close(forced=forced)
        return None, None

    def flush(self, at: float) -> SpeechSegment | None:
        """Close the open utterance at end of input."""
        if self._state == "speech":
            return self._close(forced=True)
        self._pending_frames = []
        self._state = "idle"
        return None


# ------------------------------------------------------------------- engines


@dataclass
class EngineResult:
    text: str
    stt_ms: float
    cpu_ms: float = 0.0
    engine: str = ""


class STTEngine(Protocol):
    name: str

    def available(self) -> tuple[bool, str]: ...
    def transcribe(self, pcm: bytes, rate: int = SAMPLE_RATE, language: str = "en") -> EngineResult: ...


class StubEngine:
    """Used when no local STT is available: the daemon still runs and segments
    speech, every transcription raises `STTUnavailable` (recorded in stats)."""

    name = "stub"

    def __init__(self, reason: str = "no local STT engine available"):
        self.reason = reason
        self.calls = 0

    def available(self) -> tuple[bool, str]:
        return False, self.reason

    def transcribe(self, pcm: bytes, rate: int = SAMPLE_RATE, language: str = "en") -> EngineResult:
        self.calls += 1
        raise STTUnavailable(self.reason)


def _children_cpu_s() -> float:
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    return ru.ru_utime + ru.ru_stime


def _clean_whisper_text(stdout: str) -> str:
    keep: list[str] = []
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            continue      # [BLANK_AUDIO], [ Silence ], [MUSIC]
        if line.startswith(("whisper_", "system_info:", "ggml_", "main:", "read_audio_data:")):
            continue
        keep.append(line)
    return " ".join(keep).strip()


class WhisperCppEngine:
    """whisper.cpp `whisper-cli` on a local ggml model; one process per utterance."""

    name = "whisper.cpp"

    def __init__(self, *, model: str | Path | None = None, cli: str | Path | None = None,
                 language: str = "en", threads: int = 4, timeout: float = 60.0,
                 command: list[str] | None = None, extra_args: tuple[str, ...] = ()):
        self.model = str(model) if model else None
        self.cli = str(cli) if cli else None
        self.language = language
        self.threads = int(threads)
        self.timeout = float(timeout)
        self.command = command            # test/override: full argv before the flags
        self.extra_args = tuple(extra_args)
        self.calls = 0

    def available(self) -> tuple[bool, str]:
        if self.command:
            return True, "command override"
        cli = self.cli or find_whisper_cli()
        if not cli:
            return False, "whisper-cli not found on PATH"
        if not self.model or not Path(self.model).exists():
            return False, f"whisper model missing ({self.model or 'none found'})"
        return True, "ok"

    def argv(self, wav_path: str, language: str | None = None) -> list[str]:
        head = self.command or [self.cli or "whisper-cli"]
        lang = language or self.language
        return [*head, "-m", str(self.model), "-f", wav_path, "-l", lang,
                "-nt", "-np", "-t", str(self.threads), *self.extra_args]

    def transcribe(self, pcm: bytes, rate: int = SAMPLE_RATE, language: str | None = None) -> EngineResult:
        ok, why = self.available()
        if not ok:
            raise STTUnavailable(why)
        self.calls += 1
        with tempfile.TemporaryDirectory(prefix="skyfall-audio-") as tmp:
            wav_path = os.path.join(tmp, "chunk.wav")
            Path(wav_path).write_bytes(pcm_to_wav_bytes(pcm, rate))
            cpu0 = _children_cpu_s()
            t0 = time.perf_counter()
            try:
                res = subprocess.run(self.argv(wav_path, language), capture_output=True, text=True,
                                     timeout=self.timeout)
            except subprocess.TimeoutExpired as exc:
                raise STTUnavailable(f"whisper-cli timed out after {self.timeout:.0f}s") from exc
            stt_ms = (time.perf_counter() - t0) * 1000.0
            cpu_ms = max(0.0, (_children_cpu_s() - cpu0) * 1000.0)
        if res.returncode != 0:
            tail = (res.stderr or "").strip().splitlines()[-1:] or ["no stderr"]
            raise STTUnavailable(f"whisper-cli exited {res.returncode}: {tail[0][:200]}")
        return EngineResult(_clean_whisper_text(res.stdout), stt_ms, cpu_ms, self.name)


class MlxWhisperEngine:
    """mlx-whisper on Apple Silicon: the model stays loaded in process.

    Enabled with `SKYFALL_STT=mlx` (needs an interpreter that has `mlx_whisper`).
    Same Whisper weights, Metal decode; ~140 ms per short utterance on an M1 Pro
    against ~410 ms for whisper.cpp spawning a process per call.
    """

    name = "mlx-whisper"
    DEFAULT_MODEL = "mlx-community/whisper-base.en-mlx"

    def __init__(self, *, model: str | Path | None = None, language: str = "en",
                 transcribe: Callable | None = None):
        self.model = str(model) if model else self.DEFAULT_MODEL
        self.language = language
        self._transcribe = transcribe
        self.calls = 0

    def available(self) -> tuple[bool, str]:
        if self._transcribe is not None:
            return True, "ok"
        try:
            import mlx_whisper  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            return False, f"mlx_whisper not importable in this interpreter ({exc})"
        return True, "ok"

    def transcribe(self, pcm: bytes, rate: int = SAMPLE_RATE, language: str | None = None) -> EngineResult:
        ok, why = self.available()
        if not ok:
            raise STTUnavailable(why)
        if rate != SAMPLE_RATE:
            raise STTUnavailable(f"mlx-whisper needs {SAMPLE_RATE} Hz PCM, got {rate}")
        try:
            import numpy as np
        except Exception as exc:  # noqa: BLE001
            raise STTUnavailable(f"numpy missing in this interpreter ({exc})") from exc
        audio = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768.0
        if self._transcribe is None:
            import mlx_whisper
            self._transcribe = mlx_whisper.transcribe
        self.calls += 1
        t0 = time.perf_counter()
        try:
            res = self._transcribe(audio, path_or_hf_repo=self.model,
                                   language=language or self.language)
        except Exception as exc:  # noqa: BLE001
            raise STTUnavailable(f"mlx-whisper failed: {exc}") from exc
        stt_ms = (time.perf_counter() - t0) * 1000.0
        raw = res.get("text", "") if isinstance(res, dict) else str(res)
        return EngineResult(_clean_whisper_text(raw), stt_ms, 0.0, self.name)


def _groq_retry_after(header: str | None, body: str = "") -> float | None:
    """Seconds to wait after a Groq 429: the retry-after header, or 'try again in 1m2s'."""
    import re

    if header:
        try:
            return max(0.5, float(header))
        except ValueError:
            pass
    match = re.search(r"try again in ((?:\d+h)?(?:\d+m)?(?:[\d.]+s)?)", body or "")
    if match and match.group(1):
        text = match.group(1)
        total = 0.0
        for value, unit in re.findall(r"([\d.]+)([hms])", text):
            total += float(value) * {"h": 3600.0, "m": 60.0, "s": 1.0}[unit]
        if total > 0:
            return total
    return None


def _multipart(fields: dict, files: dict) -> tuple[bytes, str]:
    boundary = "----skyfall" + uuid.uuid4().hex
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
                      f"{value}\r\n").encode("utf-8"))
    for name, (filename, data, ctype) in files.items():
        parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; "
                      f"filename=\"{filename}\"\r\nContent-Type: {ctype}\r\n\r\n").encode("utf-8"))
        parts.append(data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class GroqWhisperEngine:
    """whisper-large-v3-turbo on Groq's OpenAI-compatible transcription API.

    Enabled with `SKYFALL_STT=groq`. Key from GROQ_API_KEY (or the file named by
    SKYFALL_GROQ_KEY_FILE), model from SKYFALL_GROQ_MODEL (default
    whisper-large-v3-turbo), endpoint from SKYFALL_GROQ_URL. Language "auto"
    (or None) lets the service detect it, so Chinese and English go through the
    same path. Proxy from SKYFALL_GROQ_PROXY or HTTPS_PROXY (this Mac's TUN
    fake-IP needs the local mihomo on 127.0.0.1:7890); `tries` retries ride
    out the dropped TLS handshakes the proxy is known for. Each call uploads a
    16 kHz mono WAV of the whole endpointed utterance — there is no streaming
    variant of the endpoint, so latency = upload + decode + download.

    The connection is kept alive between calls (one TLS handshake, then plain
    HTTP requests): through the local proxy a fresh handshake fails often
    (measured ~4 attempts per call without keep-alive, 1 with it). A 429 (the
    free tier's daily request cap) is reported immediately, not retried.
    """

    name = "groq-whisper"
    DEFAULT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
    DEFAULT_MODEL = "whisper-large-v3-turbo"

    def __init__(self, *, api_key: str | None = None, model: str | None = None,
                 url: str | None = None, proxy: str | None = None,
                 timeout: float = 20.0, tries: int = 5, language: str = "en",
                 keep_alive: bool = True):
        self.api_key = api_key or os.environ.get("GROQ_API_KEY", "")
        if not self.api_key:
            key_file = os.environ.get("SKYFALL_GROQ_KEY_FILE", "")
            if key_file and Path(key_file).exists():
                self.api_key = Path(key_file).read_text(encoding="utf-8").strip()
        self.model = model or os.environ.get("SKYFALL_GROQ_MODEL") or self.DEFAULT_MODEL
        self.url = url or os.environ.get("SKYFALL_GROQ_URL") or self.DEFAULT_URL
        self.proxy = proxy if proxy is not None else (
            os.environ.get("SKYFALL_GROQ_PROXY") or os.environ.get("HTTPS_PROXY")
            or os.environ.get("https_proxy") or "")
        self.timeout = float(timeout)
        self.tries = max(1, int(tries))
        self.language = language
        self.keep_alive = bool(keep_alive)
        self.calls = 0
        self.attempts = 0
        self.rate_limited = ""
        self.last_error = ""
        self._conn: Any = None
        self._path = "/"

    def available(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, "GROQ_API_KEY is not set"
        return True, "ok"

    def _connection(self) -> Any:
        import http.client
        import ssl
        from urllib.parse import urlsplit

        parts = urlsplit(self.url)
        host = parts.hostname or "api.groq.com"
        port = parts.port or 443
        if parts.scheme == "http":
            conn = http.client.HTTPConnection(host, port, timeout=self.timeout)
            return conn, parts.path or "/"
        if self.proxy:
            pparts = urlsplit(self.proxy if "://" in self.proxy else "http://" + self.proxy)
            conn = http.client.HTTPSConnection(pparts.hostname, pparts.port or 80,
                                               timeout=self.timeout,
                                               context=ssl.create_default_context())
            conn.set_tunnel(host, port)
        else:
            conn = http.client.HTTPSConnection(host, port, timeout=self.timeout,
                                               context=ssl.create_default_context())
        return conn, parts.path or "/"

    def _close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
        self._conn = None

    def transcribe(self, pcm: bytes, rate: int = SAMPLE_RATE,
                   language: str | None = None) -> EngineResult:
        import http.client

        ok, why = self.available()
        if not ok:
            raise STTUnavailable(why)
        lang = self.language if language is None else language
        fields = {"model": self.model, "response_format": "json", "temperature": "0"}
        if lang and str(lang).strip().lower() not in ("auto", "none", "any"):
            fields["language"] = str(lang).strip()
        body, ctype = _multipart(fields, {"file": ("speech.wav", pcm_to_wav_bytes(pcm, rate), "audio/wav")})
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": ctype,
                   "User-Agent": "SkyDiveLab/1.0 (voice-lane)", "Connection": "keep-alive"}
        last: Exception | None = None
        for attempt in range(self.tries):
            self.attempts += 1
            started = time.perf_counter()
            try:
                if self._conn is None or not self.keep_alive:
                    self._conn, path = self._connection()
                else:
                    path = self._path or "/"
                self._path = path
                self._conn.request("POST", path, body=body, headers=headers)
                resp = self._conn.getresponse()
                raw = resp.read()
                stt_ms = (time.perf_counter() - started) * 1000.0
                if resp.status == 200:
                    payload = json.loads(raw.decode("utf-8"))
                    self.calls += 1
                    text = _clean_whisper_text(str(payload.get("text", "")))
                    if not self.keep_alive:
                        self._close()
                    return EngineResult(text, stt_ms, 0.0, self.name)
                if resp.status == 429:
                    self.rate_limited = raw.decode("utf-8", "replace")[:300]
                    self._close()
                    wait = _groq_retry_after(resp.getheader("retry-after"), self.rate_limited)
                    if attempt + 1 < self.tries and wait is not None:
                        time.sleep(min(wait, 90.0))
                        last = RuntimeError(f"429 rate limit, waited {wait:.0f}s")
                        continue
                    raise STTUnavailable(f"groq rate limit: {self.rate_limited}")
                if 400 <= resp.status < 500:
                    self.last_error = raw.decode("utf-8", "replace")[:200]
                    self._close()
                    raise STTUnavailable(f"groq HTTP {resp.status}: {self.last_error}")
                last = RuntimeError(f"groq HTTP {resp.status}: {raw[:120]!r}")
                self._close()
            except STTUnavailable:
                raise
            except (http.client.HTTPException, OSError, ValueError) as exc:
                last = exc
                self.last_error = str(exc)
                self._close()
            if attempt + 1 < self.tries:
                time.sleep(0.35 * (attempt + 1))
        raise STTUnavailable(f"groq stt failed after {self.tries} tries: {last}")


def find_whisper_cli(explicit: str | None = None) -> str | None:
    for cand in (explicit, os.environ.get("SKYFALL_WHISPER_CLI"), shutil.which("whisper-cli"),
                 "/opt/homebrew/bin/whisper-cli", "/usr/local/bin/whisper-cli"):
        if cand and Path(cand).exists():
            return str(cand)
    return None


def find_whisper_model(explicit: str | Path | None = None,
                       dirs: list[Path] | None = None) -> Path | None:
    """Best local model: explicit path, then $SKYFALL_WHISPER_MODEL, then MODEL_DIRS."""
    cands: list[Path] = []
    if explicit:
        cands.append(Path(explicit))
    if os.environ.get("SKYFALL_WHISPER_MODEL"):
        cands.append(Path(os.environ["SKYFALL_WHISPER_MODEL"]))
    for d in (dirs if dirs is not None else MODEL_DIRS):
        if not d.exists():
            continue
        for name in _MODEL_PREFERENCE:
            p = d / name
            if p.exists() and p.stat().st_size > 1_000_000:
                cands.append(p)
        for p in sorted(d.glob("ggml-*.bin")):
            if "for-tests" not in p.name and p.stat().st_size > 1_000_000:
                cands.append(p)
    for c in cands:
        if c.exists() and c.stat().st_size > 0:
            return c
    return None


def discover_engine(*, whisper_cli: str | None = None, model: str | Path | None = None,
                    language: str = "en", threads: int = 4) -> STTEngine:
    """WhisperCppEngine when whisper-cli and a model are present, else StubEngine.

    `SKYFALL_STT=mlx` selects the in-process mlx-whisper engine instead (run the
    interpreter that has mlx_whisper; SKYFALL_MLX_MODEL overrides the HF repo).
    """
    choice = os.environ.get("SKYFALL_STT", "").strip().lower()
    if choice in ("groq", "groq-whisper", "cloud"):
        engine = GroqWhisperEngine(language=language)
        ok, why = engine.available()
        if ok:
            return engine
        return StubEngine("groq STT requested but " + why)
    if choice in ("mlx", "mlx-whisper"):
        engine = MlxWhisperEngine(model=os.environ.get("SKYFALL_MLX_MODEL") or None, language=language)
        ok, why = engine.available()
        if ok:
            return engine
        return StubEngine("mlx STT requested but " + why)
    cli = find_whisper_cli(whisper_cli)
    mdl = find_whisper_model(model)
    if cli and mdl:
        return WhisperCppEngine(model=mdl, cli=cli, language=language, threads=threads)
    missing = []
    if not cli:
        missing.append("whisper-cli")
    if not mdl:
        missing.append(f"model (put ggml-base.en.bin in {MODEL_DIRS[0]})")
    return StubEngine("no local STT: missing " + " and ".join(missing))


# -------------------------------------------------------------------- daemon


def _percentiles(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "p50": None, "p95": None, "max": None, "mean": None}
    ordered = sorted(values)
    def pct(q: float) -> float:
        return round(ordered[min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))], 2)
    return {"n": len(ordered), "p50": pct(0.5), "p95": pct(0.95), "max": round(ordered[-1], 2),
            "mean": round(sum(ordered) / len(ordered), 2)}


_SENTINEL = object()


class AudioDaemon:
    """Microphone (or WAV) -> endpointing -> local STT -> `Change` events.

    Implements the loop's `Source` protocol: `poll()` drains transcript changes
    without blocking, sorted by `at`.  Emitted changes:

      speech-start        at = speech onset; detail {"seq"}
      transcript.partial  at = audio snapshot end; detail text, is_final=False
      transcript          at = speech end; detail text, is_final=True, plus
                          started_at/ended_at/emitted_at/stt_ms/latency_ms/cpu_ms

    `partial_ms > 0` re-transcribes the growing utterance at that cadence so a
    model sees words while the user is still talking; only the newest partial
    is kept when the worker falls behind, and partials older than a finished
    final are dropped.
    """

    def __init__(self, *, engine: STTEngine, capture: Capture,
                 segmenter: EnergySegmenter | None = None, partial_ms: float = 0.0,
                 language: str = "en", clock: Callable[[], float] = time.perf_counter,
                 source: str = AUDIO_SOURCE, emit_speech_start: bool = True):
        self.engine = engine
        self.capture = capture
        self.segmenter = segmenter or EnergySegmenter(rate=getattr(capture, "rate", SAMPLE_RATE))
        self.partial_ms = float(partial_ms)
        self.language = language
        self.clock = clock
        self.source = source
        self.emit_speech_start = bool(emit_speech_start)
        self._out = QueueSource()
        self._finals: queue.Queue = queue.Queue()
        self._partial: tuple[bytes, float, float, int] | None = None
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._eof = threading.Event()
        self._reader: threading.Thread | None = None
        self._worker: threading.Thread | None = None
        self._last_partial_at = 0.0
        self._started_cpu = _own_cpu_s()
        self.error: str | None = None
        self.stats: dict = {
            "frames": 0, "audio_ms": 0.0, "segments": 0, "partials": 0, "errors": 0,
            "final_latency_ms": [], "partial_latency_ms": [], "final_stt_ms": [],
            "partial_stt_ms": [], "final_cpu_ms": [], "speech_ms": 0.0,
        }

    # -- lifecycle ------------------------------------------------------------

    def start(self) -> "AudioDaemon":
        self.capture.start()
        self._started_cpu = _own_cpu_s()
        self._reader = threading.Thread(target=self._read_loop, name="skyfall-audio-reader", daemon=True)
        self._worker = threading.Thread(target=self._work_loop, name="skyfall-audio-stt", daemon=True)
        self._reader.start()
        self._worker.start()
        return self

    def stop(self, timeout: float = 20.0) -> dict:
        self._stop.set()
        try:
            self.capture.stop()
        except Exception as exc:  # noqa: BLE001
            self.error = self.error or f"capture stop: {exc}"
        if self._reader is not None:
            self._reader.join(timeout=timeout)
        seg = self.segmenter.flush(self.clock())
        if seg is not None:
            self._finals.put(seg)
        self._finals.put(_SENTINEL)
        self._wake.set()
        if self._worker is not None:
            self._worker.join(timeout=timeout)
        return self.summary()

    def __enter__(self) -> "AudioDaemon":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    @property
    def done(self) -> bool:
        """True once input ended, the last final was stored, and the worker exited."""
        return self._eof.is_set() and (self._worker is None or not self._worker.is_alive())

    def poll(self) -> list[Change]:
        return self._out.poll()

    # -- threads --------------------------------------------------------------

    def _emit(self, change: Change) -> None:
        self._out.push(change)

    def _read_loop(self) -> None:
        got_any = False
        try:
            for pcm, at in self.capture.frames():
                if self._stop.is_set():
                    break
                got_any = True
                with self._lock:
                    self.stats["frames"] += 1
                    self.stats["audio_ms"] += len(pcm) / SAMPLE_WIDTH / self.segmenter.rate * 1000.0
                started, seg = self.segmenter.feed(pcm, at)
                if started is not None and self.emit_speech_start:
                    self._emit(Change(at=started, source=self.source, kind=KIND_SPEECH_START,
                                      detail={"seq": self.segmenter.seq + 1}))
                if self.partial_ms > 0 and self.segmenter.speaking:
                    now = self.clock()
                    if (now - self._last_partial_at) * 1000.0 >= self.partial_ms:
                        snapshot = self.segmenter.current_pcm()
                        if snapshot:
                            with self._lock:
                                self._partial = (snapshot, self.segmenter.speech_started_at, at,
                                                 self.segmenter.seq + 1)
                            self._wake.set()
                        self._last_partial_at = now
                if seg is not None:
                    self._finals.put(seg)
                    self._wake.set()
            tail = self.segmenter.flush(self.clock())
            if tail is not None:
                self._finals.put(tail)
                self._wake.set()
        except Exception as exc:  # noqa: BLE001 - a dead microphone must not crash the loop
            self.error = f"capture: {type(exc).__name__}: {exc}"
        finally:
            if not got_any:
                msg = getattr(self.capture, "error_msg", None)
                if msg:
                    self.error = f"capture: {msg}"
            self._eof.set()
            self._wake.set()

    def _work_loop(self) -> None:
        while True:
            item = None
            try:
                item = self._finals.get(timeout=0.02)
            except queue.Empty:
                pass
            if item is _SENTINEL:
                break
            if item is not None:
                with self._lock:
                    self._partial = None       # a final supersedes pending partials
                self._handle(item.pcm, item.started_at, item.ended_at, is_final=True,
                             seq=item.seq, rms=item.rms)
                continue
            partial = None
            with self._lock:
                if self._partial is not None:
                    partial = self._partial
                    self._partial = None
            if partial is not None:
                pcm, started_at, ended_at, seq = partial
                self._handle(pcm, started_at, ended_at, is_final=False, seq=seq)
                continue
            if (self._eof.is_set() or self._stop.is_set()) and self._finals.empty():
                break
            self._wake.wait(0.05)
            self._wake.clear()

    # -- one transcription ----------------------------------------------------

    def _handle(self, pcm: bytes, started_at: float, ended_at: float, *,
                is_final: bool, seq: int, rms: float = 0.0) -> None:
        if not pcm:
            return
        try:
            result = self.engine.transcribe(pcm, self.segmenter.rate, self.language)
        except STTUnavailable as exc:
            with self._lock:
                self.stats["errors"] += 1
            self.error = f"stt: {exc}"
            return
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self.stats["errors"] += 1
            self.error = f"stt: {type(exc).__name__}: {exc}"
            return
        emitted_at = self.clock()
        text = (result.text or "").strip()
        if not text:
            return
        latency_ms = max(0.0, (emitted_at - ended_at) * 1000.0)
        audio_ms = len(pcm) / SAMPLE_WIDTH / self.segmenter.rate * 1000.0
        detail = {
            "seq": seq, "text": text, "engine": result.engine or self.engine.name,
            "is_final": bool(is_final), "started_at": started_at, "ended_at": ended_at,
            "emitted_at": emitted_at, "stt_ms": round(result.stt_ms, 2),
            "latency_ms": round(latency_ms, 2), "cpu_ms": round(result.cpu_ms, 2),
            "audio_ms": round(audio_ms, 1), "rms": round(rms, 1),
        }
        kind = KIND_FINAL if is_final else KIND_PARTIAL
        with self._lock:
            if is_final:
                self.stats["segments"] += 1
                self.stats["speech_ms"] += audio_ms
                self.stats["final_latency_ms"].append(latency_ms)
                self.stats["final_stt_ms"].append(result.stt_ms)
                self.stats["final_cpu_ms"].append(result.cpu_ms)
            else:
                self.stats["partials"] += 1
                self.stats["partial_latency_ms"].append(latency_ms)
                self.stats["partial_stt_ms"].append(result.stt_ms)
        self._emit(Change(at=ended_at, source=self.source, kind=kind, detail=detail))

    # -- reporting ------------------------------------------------------------

    def summary(self) -> dict:
        with self._lock:
            st = {k: (list(v) if isinstance(v, list) else v) for k, v in self.stats.items()}
        own_cpu = max(0.0, _own_cpu_s() - self._started_cpu) * 1000.0
        audio_ms = st["audio_ms"]
        stt_cpu = sum(st["final_cpu_ms"])
        out = {
            "engine": self.engine.name, "source": self.source, "language": self.language,
            "frames": st["frames"], "audio_ms": round(audio_ms, 1),
            "speech_ms": round(st["speech_ms"], 1),
            "speech_ratio": round(st["speech_ms"] / audio_ms, 3) if audio_ms > 0 else None,
            "finals": st["segments"], "partials": st["partials"], "errors": st["errors"],
            "latency_ms": _percentiles(st["final_latency_ms"]),
            "partial_latency_ms": _percentiles(st["partial_latency_ms"]),
            "stt_ms": _percentiles(st["final_stt_ms"]),
            "partial_stt_ms": _percentiles(st["partial_stt_ms"]),
            "stt_cpu_ms": _percentiles(st["final_cpu_ms"]),
            "daemon_cpu_ms": round(own_cpu, 1),
            "error": self.error,
        }
        # CPU per second of audio: the STT child if it is reported, else the daemon process.
        if audio_ms > 0:
            out["stt_cpu_per_audio_s"] = round(stt_cpu / audio_ms * 1000.0 / 1000.0, 4)
            out["daemon_cpu_per_audio_s"] = round(own_cpu / audio_ms, 4)
        return out


def _own_cpu_s() -> float:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    return ru.ru_utime + ru.ru_stime


# ------------------------------------------------------------------ benchmark


def _norm_words(text: str) -> list[str]:
    out, cur = [], []
    for ch in text.lower():
        if ch.isalnum() or ch == "'":
            cur.append(ch)
        elif cur:
            out.append("".join(cur))
            cur = []
    if cur:
        out.append("".join(cur))
    return out


def word_error_rate(ref: str, hyp: str) -> float:
    """Word-level edit distance / reference length (0.0 = exact)."""
    r, h = _norm_words(ref), _norm_words(hyp)
    if not r:
        return 0.0 if not h else 1.0
    prev = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        cur = [i]
        for j, hw in enumerate(h, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rw != hw)))
        prev = cur
    return prev[-1] / len(r)


def bench(engine: STTEngine, wav: str | Path, *, ref: str | None = None, repeat: int = 1,
          realtime: bool = True, partial_ms: float = 0.0,
          threshold: float | None = None, timeout: float = 60.0) -> dict:
    """Latency + CPU + accuracy of one WAV through the whole path.

    `direct` runs the engine on the whole file (`repeat` times); `stream` runs
    the same audio through `AudioDaemon` as if it came from the microphone and
    reports each transcript change with its endpoint->transcript latency.
    """
    pcm, rate = read_pcm_wav(wav)
    audio_ms = len(pcm) / SAMPLE_WIDTH / rate * 1000.0
    out: dict = {
        "wav": str(wav), "audio_ms": round(audio_ms, 1), "engine": engine.name,
        "ref": ref, "direct": [], "stream": None,
    }
    for _ in range(max(1, int(repeat))):
        res = engine.transcribe(pcm, rate=rate)
        out["direct"].append({
            "text": res.text, "stt_ms": round(res.stt_ms, 2), "cpu_ms": round(res.cpu_ms, 2),
            "wer": round(word_error_rate(ref, res.text), 3) if ref else None,
        })
    seg = EnergySegmenter(rate=rate, threshold=threshold if threshold is not None else suggest_threshold(pcm))
    capture = WavCapture(wav, realtime=realtime)
    daemon = AudioDaemon(engine=engine, capture=capture, segmenter=seg, partial_ms=partial_ms)
    daemon.start()
    deadline = time.perf_counter() + audio_ms / 1000.0 + timeout
    changes: list[Change] = []
    while not daemon.done and time.perf_counter() < deadline:
        changes.extend(daemon.poll())
        time.sleep(0.01)
    changes.extend(daemon.poll())
    daemon.stop(timeout=timeout)
    changes.extend(daemon.poll())
    finals = [c for c in changes if c.kind == KIND_FINAL]
    partials = [c for c in changes if c.kind == KIND_PARTIAL]
    starts = [c for c in changes if c.kind == KIND_SPEECH_START]
    out["stream"] = {
        "speech_starts": len(starts),
        "partials": [{"text": c.detail["text"], "latency_ms": c.detail["latency_ms"],
                      "stt_ms": c.detail["stt_ms"]} for c in partials],
        "finals": [{
            "text": c.detail["text"], "latency_ms": c.detail["latency_ms"],
            "stt_ms": c.detail["stt_ms"], "cpu_ms": c.detail["cpu_ms"],
            "audio_ms": c.detail["audio_ms"], "ended_at": c.detail["ended_at"],
            "wer": round(word_error_rate(ref, c.detail["text"]), 3) if ref else None,
        } for c in finals],
        "summary": daemon.summary(),
    }
    return out


# ---------------------------------------------------------------------- probe


def probe(*, mic_seconds: float = 0.0) -> dict:
    """What this machine can do for the audio lane, as a JSON-ready dict."""
    cli = find_whisper_cli()
    model = find_whisper_model()
    engine = discover_engine()
    ok, why = engine.available()
    pyobjc = {}
    for mod in ("objc", "AVFoundation", "Speech", "Quartz"):
        try:
            __import__(mod)
            pyobjc[mod] = True
        except Exception:  # noqa: BLE001
            pyobjc[mod] = False
    cap: dict = {
        "helper": str(BINARY), "helper_compiled": BINARY.exists(),
        "swift_src": str(SWIFT_SRC), "mic_status": None, "probe": None,
    }
    try:
        ensure_helper()
        cap["helper_compiled"] = True
        cap["mic_status"] = mic_status()
    except Exception as exc:  # noqa: BLE001
        cap["error"] = f"{type(exc).__name__}: {exc}"
    if mic_seconds > 0:
        frames, nbytes, err = 0, 0, None
        try:
            capture = MicCapture(max_seconds=mic_seconds)
            capture.start()
            for pcm, _at in capture.frames():
                frames += 1
                nbytes += len(pcm)
            capture.stop()
            err = capture.error_msg
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        cap["probe"] = {"seconds": mic_seconds, "frames": frames, "pcm_bytes": nbytes, "error": err}
    return {
        "engine": engine.name, "stt_available": ok, "why": why,
        "whisper_cli": cli, "model": str(model) if model else None,
        "model_dirs": [str(d) for d in MODEL_DIRS],
        "apple_speech_pyobjc": pyobjc, "capture": cap,
        "python": sys.version.split()[0],
    }


# ------------------------------------------------------------------------ CLI


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m harness.skyfall_audio")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_probe = sub.add_parser("probe", help="report local STT, model and microphone permission state")
    p_probe.add_argument("--mic-seconds", type=float, default=0.0,
                         help="also open the microphone for this long (may raise the TCC prompt)")

    p_bench = sub.add_parser("bench", help="latency/CPU/accuracy for a 16 kHz mono WAV")
    p_bench.add_argument("--wav", required=True)
    p_bench.add_argument("--ref", default=None, help="reference transcript for WER")
    p_bench.add_argument("--repeat", type=int, default=1)
    p_bench.add_argument("--partial-ms", type=float, default=0.0)
    p_bench.add_argument("--threshold", type=float, default=None)
    p_bench.add_argument("--fast", action="store_true", help="feed the WAV without real-time pacing")
    p_bench.add_argument("--model", default=None)
    p_bench.add_argument("--whisper-cli", default=None)

    p_listen = sub.add_parser("listen", help="microphone daemon: JSONL transcript events on stdout")
    p_listen.add_argument("--seconds", type=float, default=10.0)
    p_listen.add_argument("--partial-ms", type=float, default=0.0)
    p_listen.add_argument("--threshold", type=float, default=300.0)
    p_listen.add_argument("--language", default="en")
    p_listen.add_argument("--model", default=None)
    p_listen.add_argument("--whisper-cli", default=None)

    args = ap.parse_args(argv)
    if args.cmd == "probe":
        _print(probe(mic_seconds=args.mic_seconds))
        return 0
    if args.cmd == "bench":
        engine = discover_engine(whisper_cli=args.whisper_cli, model=args.model)
        if not engine.available()[0]:
            _print({"error": engine.available()[1]})
            return 2
        _print(bench(engine, args.wav, ref=args.ref, repeat=args.repeat, realtime=not args.fast,
                     partial_ms=args.partial_ms, threshold=args.threshold))
        return 0
    if args.cmd == "listen":
        engine = discover_engine(whisper_cli=args.whisper_cli, model=args.model)
        if not engine.available()[0]:
            print(json.dumps({"error": engine.available()[1]}))
            return 2
        seg = EnergySegmenter(threshold=args.threshold)
        daemon = AudioDaemon(engine=engine, capture=MicCapture(), segmenter=seg,
                             partial_ms=args.partial_ms, language=args.language)
        daemon.start()
        deadline = time.perf_counter() + args.seconds
        try:
            while time.perf_counter() < deadline:
                for ch in daemon.poll():
                    print(json.dumps({"kind": ch.kind, "at": round(ch.at, 3), **ch.detail},
                                     ensure_ascii=False), flush=True)
                time.sleep(0.02)
        except KeyboardInterrupt:
            pass
        finally:
            summary = daemon.stop()
        for ch in daemon.poll():
            print(json.dumps({"kind": ch.kind, "at": round(ch.at, 3), **ch.detail}, ensure_ascii=False))
        print(json.dumps({"summary": summary}))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
