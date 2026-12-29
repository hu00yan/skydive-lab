"""One hotkey -> spoken instruction -> done.

The voice-command loop sits on top of the two pieces skydive-lab already has:

    hotkey (voice_hotkey.swift, listen-only CGEventTap)
        -> microphone (skyfall_audio.MicCapture / AVAudioEngine helper)
        -> endpoint (skyfall_audio.EnergySegmenter, silence_ms)
        -> transcript (skyfall_audio.WhisperCppEngine, local ggml model)
        -> instruction -> harness.skyfall_agent (plan -> verified steps)
        -> done

One press starts listening; a pause ends the utterance and it runs; a second
press while listening ends it early. Presses while the agent runs are ignored.
Every state change is one JSON event dict on the `emit` callback (the CLI
prints them as JSONL).

Offline (no microphone, no screen):

    python3 -m harness.voice_command once --wav ~/.capy/work/skyfall-audio/wav/u1.wav

Live (the agent takes the shared screen lock and honours the idle gate):

    python3 -m harness.voice_command listen --min-idle 300
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Protocol

from .skyfall_audio import (
    KIND_FINAL,
    AudioDaemon,
    EnergySegmenter,
    MicCapture,
    SAMPLE_RATE,
    WavCapture,
    discover_engine,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
HOTKEY_SRC = Path(__file__).with_name("voice_hotkey.swift")
HOTKEY_BIN = Path.home() / ".capy/work/skydive-voice/bin/voice-hotkey"
HUD_SRC = Path(__file__).with_name("voice_hud.swift")
HUD_BIN = Path.home() / ".capy/work/skydive-voice/bin/voice-hud"

IDLE = "idle"
LISTENING = "listening"
RUNNING = "running"


# ------------------------------------------------------------------ hotkeys


class Hotkeys(Protocol):
    """Pollable hotkey source: `poll()` drains presses, `exhausted` ends the loop."""

    def start(self) -> None: ...

    def poll(self) -> list[str]: ...

    @property
    def exhausted(self) -> bool: ...

    def stop(self) -> None: ...


class ListHotkeys:
    """Scripted presses, one per poll; exhausted once drained."""

    def __init__(self, events: Iterable[str] = ()):
        self._queue = list(events)
        self.started = False

    def start(self) -> None:
        self.started = True

    def poll(self) -> list[str]:
        if not self._queue:
            return []
        return [self._queue.pop(0)]

    @property
    def exhausted(self) -> bool:
        return not self._queue

    def stop(self) -> None:
        return None


class StdinHotkeys:
    """Debug source: one press per line on stdin (press, or an empty line)."""

    def __init__(self, stream=None):
        self._stream = stream
        self._queue: queue.Queue = queue.Queue()
        self._eof = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        def read() -> None:
            stream = self._stream or sys.stdin
            try:
                for line in stream:
                    self._queue.put("press")
            finally:
                self._eof.set()

        self._thread = threading.Thread(target=read, name="voice-stdin-hotkeys", daemon=True)
        self._thread.start()

    def poll(self) -> list[str]:
        out: list[str] = []
        while True:
            try:
                out.append(self._queue.get_nowait())
            except queue.Empty:
                return out

    @property
    def exhausted(self) -> bool:
        return self._eof.is_set() and self._queue.empty()

    def stop(self) -> None:
        return None


class HotkeyProcess:
    """`voice_hotkey.swift` as a child process; its "press" lines become polls."""

    def __init__(self, binary: str | Path = HOTKEY_BIN, *, key: str = "space",
                 mods: str = "ctrl,alt", popen: Callable[..., subprocess.Popen] = subprocess.Popen):
        self.binary = Path(binary)
        self.key = key
        self.mods = mods
        self._popen = popen
        self.proc: subprocess.Popen | None = None
        self._queue: queue.Queue = queue.Queue()
        self._reader: threading.Thread | None = None
        self.presses = 0
        self.presses_mono: list[float] = []
        self.presses_unix: list[float] = []
        self.stderr: list[dict] = []
        self.error: str = ""

    def start(self) -> None:
        self.proc = self._popen(
            [str(self.binary), "--key", self.key, "--mods", self.mods],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
        )
        self._reader = threading.Thread(target=self._read, name="voice-hotkey", daemon=True)
        self._reader.start()
        self._err_reader = threading.Thread(target=self._read_err, name="voice-hotkey-err",
                                            daemon=True)
        self._err_reader.start()

    def _read_err(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        try:
            for line in self.proc.stderr:
                line = line.strip()
                if line:
                    self.error = line[:400]
        except ValueError:
            return

    def _read(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("type") == "press":
                    self.presses += 1
                    self.presses_mono.append(time.perf_counter())
                    if msg.get("at") is not None:
                        self.presses_unix.append(float(msg["at"]))
                    self._queue.put("press")
        except ValueError:      # pipe closed under the reader on shutdown
            return

    def poll(self) -> list[str]:
        out: list[str] = []
        while True:
            try:
                out.append(self._queue.get_nowait())
            except queue.Empty:
                return out

    @property
    def exhausted(self) -> bool:
        return self.proc is not None and self.proc.poll() is not None and self._queue.empty()

    def stop(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            for pipe in (self.proc.stdout, self.proc.stderr):
                if pipe is not None:
                    pipe.close()


def _ensure_binary(src: Path, binary: Path, frameworks: Iterable[str], rebuild: bool) -> Path:
    binary = Path(binary)
    if binary.exists() and not rebuild and binary.stat().st_mtime >= src.stat().st_mtime:
        return binary
    binary.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["swiftc", "-O", "-swift-version", "5", "-o", str(binary), str(src)]
    for framework in frameworks:
        cmd += ["-framework", framework]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"swiftc failed:\n{res.stderr[-2000:]}")
    return binary


_TRAILING_PUNCT = " .。,，!！?？;；:：\"'”’"
_SPOKEN_ALIASES = ((re.compile(r"\btext\s*edit\b", re.I), "TextEdit"),)


def clean_transcript(text: str) -> str:
    """Spoken text -> instruction: collapse spaces, drop sentence-final punctuation.

    Whisper ends every utterance with a period, and the planner's app name
    would otherwise be "the Notes app.". It also writes app names the way they
    sound ("text edit"), which neither the TextEdit hint nor the open-app
    template recognises.
    """
    out = re.sub(r"\s+", " ", (text or "").strip()).strip(_TRAILING_PUNCT)
    for pattern, replacement in _SPOKEN_ALIASES:
        out = pattern.sub(replacement, out)
    return out


def ensure_hotkey_binary(rebuild: bool = False, binary: str | Path = HOTKEY_BIN) -> Path:
    """Compile voice_hotkey.swift if missing or older than its source."""
    return _ensure_binary(HOTKEY_SRC, Path(binary), ("CoreGraphics", "Foundation"), rebuild)


def ensure_hud_binary(rebuild: bool = False, binary: str | Path = HUD_BIN) -> Path:
    """Compile voice_hud.swift if missing or older than its source."""
    return _ensure_binary(HUD_SRC, Path(binary), ("AppKit", "Foundation"), rebuild)


def hud_line(event: dict) -> dict | None:
    """Loop event -> the JSON line the HUD pill understands (None: no change)."""
    kind = event.get("kind")
    if kind in ("ready", "listening"):
        return {"state": "listening"} if kind == "listening" else None
    if kind == "transcript":
        return {"state": "heard", "text": str(event.get("text", ""))}
    if kind == "done":
        if event.get("status") == "done":
            return {"state": "done", "text": str(event.get("summary", ""))}
        return {"state": "error", "text": str(event.get("summary", ""))}
    if kind == "error":
        return {"state": "error", "text": str(event.get("reason", ""))}
    if kind == "no-speech":
        return {"state": "error", "text": "no speech heard"}
    if kind == "stopped":
        return {"state": "hide"}
    return None


class HudProcess:
    """`voice_hud.swift` as a child process; JSON lines in, a pill on screen."""

    def __init__(self, binary: str | Path = HUD_BIN, *,
                 popen: Callable[..., subprocess.Popen] = subprocess.Popen):
        self.binary = Path(binary)
        self._popen = popen
        self.proc: subprocess.Popen | None = None
        self.sent: list[dict] = []

    def start(self) -> None:
        self.proc = self._popen([str(self.binary)], stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)

    def send(self, event: dict) -> None:
        line = hud_line(event)
        if line is None or self.proc is None or self.proc.stdin is None:
            return
        self.sent.append(line)
        try:
            self.proc.stdin.write(json.dumps(line, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def stop(self) -> None:
        if self.proc is None:
            return
        for payload in ({"state": "hide"},):
            self.sent.append(payload)
            try:
                if self.proc.stdin is not None:
                    self.proc.stdin.write(json.dumps(payload) + "\n")
                    self.proc.stdin.flush()
                    self.proc.stdin.close()
            except (OSError, ValueError):
                pass
        try:
            self.proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            self.proc.terminate()


# ---------------------------------------------------------------- transcript


@dataclass
class Transcript:
    text: str
    stt_ms: float = 0.0
    audio_ms: float = 0.0
    latency_ms: float = 0.0
    engine: str = ""
    seq: int = 0


def _transcript_from_detail(detail: dict) -> Transcript:
    return Transcript(
        text=str(detail.get("text", "")).strip(),
        stt_ms=float(detail.get("stt_ms", 0.0)),
        audio_ms=float(detail.get("audio_ms", 0.0)),
        latency_ms=float(detail.get("latency_ms", 0.0)),
        engine=str(detail.get("engine", "")),
        seq=int(detail.get("seq", 0)),
    )


class AudioListenSession:
    """One press: microphone (or WAV) -> endpoint -> one final transcript."""

    def __init__(self, engine, capture_factory: Callable[[], Any], *,
                 silence_ms: float = 420.0, max_segment_ms: float = 12000.0,
                 language: str = "en"):
        self.engine = engine
        self._capture_factory = capture_factory
        self.silence_ms = silence_ms
        self.max_segment_ms = max_segment_ms
        self.language = language
        self.daemon: AudioDaemon | None = None
        self.error: str | None = None
        self._final: Transcript | None = None
        self._stopped = False

    def start(self) -> None:
        capture = self._capture_factory()
        segmenter = EnergySegmenter(
            rate=getattr(capture, "rate", SAMPLE_RATE),
            silence_ms=self.silence_ms, max_segment_ms=self.max_segment_ms,
        )
        self.daemon = AudioDaemon(engine=self.engine, capture=capture, segmenter=segmenter,
                                  language=self.language)
        self.daemon.start()

    def poll(self) -> Transcript | None:
        if self.daemon is None:
            return self._final
        for change in self.daemon.poll():
            if change.kind == KIND_FINAL and self._final is None:
                self._final = _transcript_from_detail(change.detail)
        if self.error is None and self.daemon.error:
            self.error = self.daemon.error
        return self._final

    def stop(self) -> Transcript | None:
        if self.daemon is not None and not self._stopped:
            self._stopped = True
            self.daemon.stop()
            if self.error is None and self.daemon.error:
                self.error = self.daemon.error
        return self.poll()


# ------------------------------------------------------------------- runner


@dataclass
class AgentOutcome:
    instruction: str
    status: str = "error"          # done | failed | unplanned | error
    plan_source: str = ""
    steps_ok: int = 0
    steps_total: int = 0
    reason: str = ""
    wall_ms: float = 0.0
    reused: bool = False
    recorded: bool = False
    flow_id: str | None = None
    planner_calls: int = 0
    planner_network: bool = False
    planner_backends: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    def summary(self) -> str:
        if self.status == "done":
            head = f"done: {self.instruction}"
            tail = f"{self.steps_ok}/{self.steps_total} steps"
            if self.plan_source:
                tail += f", plan {self.plan_source}"
            if self.wall_ms:
                tail += f", {self.wall_ms:.0f} ms"
            return f"{head} ({tail})"
        reason = f": {self.reason}" if self.reason else ""
        return f"{self.status}: {self.instruction}{reason}"

    def as_dict(self) -> dict:
        return {
            "instruction": self.instruction, "status": self.status, "summary": self.summary(),
            "plan_source": self.plan_source, "steps_ok": self.steps_ok,
            "steps_total": self.steps_total, "reason": self.reason,
            "wall_ms": round(self.wall_ms, 1), "reused": self.reused,
            "recorded": self.recorded, "flow_id": self.flow_id,
            "planner_calls": self.planner_calls,
            "planner_network": self.planner_network,
            "planner_backends": list(self.planner_backends),
        }


EXAMPLE_INSTRUCTIONS = (
    "open the notes app",
    "open the documents folder in Finder",
    "TextEdit, new document, type hello from skydive",
    "search notes for skyfall",
)


def unplanned_hint() -> str:
    """Fallback after neither template nor planner produced a plan: say one of these."""
    return "try: " + "; ".join(f'"{e}"' for e in EXAMPLE_INSTRUCTIONS)


class AgentRunner:
    """Runs one instruction through `python -m harness.skyfall_agent`."""

    def __init__(self, *, live: bool = False, min_idle: int = 300, budget: float = 120.0,
                 max_replans: int = 2, flows: str | None = "none",
                 mode: str | None = None, config: str | Path | None = None,
                 provider: str | None = "antseed",
                 python: str = sys.executable, cwd: str | Path = REPO_ROOT,
                 timeout_s: float = 240.0,
                 run: Callable[..., subprocess.CompletedProcess] = subprocess.run):
        self.live = live
        self.min_idle = min_idle
        self.budget = budget
        self.max_replans = max_replans
        self.flows = flows
        self.mode = mode
        self.config = str(config) if config else None
        self.provider = provider
        self.providers = [p.strip() for p in str(provider or "").split(",") if p.strip()]
        self.python = python
        self.cwd = str(cwd)
        self.timeout_s = timeout_s
        self._run = run

    def command(self, instruction: str) -> list[str]:
        cmd = [self.python, "-m", "harness.skyfall_agent", instruction, "--json",
               "--max-replans", str(self.max_replans)]
        if self.live:
            cmd += ["--live", "--min-idle", str(self.min_idle), "--budget", str(self.budget)]
        if self.flows is not None:
            cmd += ["--flows", self.flows]
        if self.mode:
            cmd += ["--mode", self.mode]
        if self.config:
            cmd += ["--config", self.config]
        return cmd

    def __call__(self, instruction: str) -> AgentOutcome:
        if not self.providers:
            return self._invoke(instruction, None)
        outcome = None
        for provider in self.providers:
            outcome = self._invoke(instruction, provider)
            if outcome.status == "unplanned" and len(self.providers) > 1:
                continue        # the planner backend failed; try the next provider
            return outcome
        return outcome or AgentOutcome(instruction, status="error", reason="no provider")

    def _invoke(self, instruction: str, provider: str | None) -> AgentOutcome:
        t0 = time.perf_counter()
        env = dict(os.environ)
        if provider:
            env["SKYFALL_PLANNER_PROVIDER"] = provider
        try:
            res = self._run(self.command(instruction), cwd=self.cwd, capture_output=True,
                            text=True, timeout=self.timeout_s, env=env)
        except subprocess.TimeoutExpired:
            return AgentOutcome(instruction, status="error",
                                reason=f"agent timed out after {self.timeout_s:.0f} s",
                                wall_ms=(time.perf_counter() - t0) * 1000.0)
        raw = _parse_agent_json(res.stdout)
        if raw is None:
            err = (res.stderr or res.stdout or "").strip()[-400:]
            return AgentOutcome(instruction, status="error",
                                reason=f"unparseable agent output (exit {res.returncode}): {err}",
                                wall_ms=time.perf_counter() * 1000.0 - t0 * 1000.0)
        steps = raw.get("steps") or []
        return AgentOutcome(
            instruction=str(raw.get("instruction", instruction)),
            status=str(raw.get("status", "failed")),
            plan_source=str(raw.get("plan_source", "")),
            steps_ok=sum(1 for s in steps if s.get("verified")),
            steps_total=len(steps),
            reason=str(raw.get("reason", "")),
            wall_ms=float(raw.get("wall_ms", 0.0)),
            reused=bool(raw.get("reused")),
            recorded=bool(raw.get("recorded")),
            flow_id=raw.get("flow_id"),
            planner_calls=int(raw.get("planner_calls") or 0),
            planner_network=bool(raw.get("planner_network")),
            planner_backends=list(raw.get("planner_backends") or []),
            raw=raw,
        )


def _parse_agent_json(stdout: str) -> dict | None:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        pass
    start = text.find("{")
    if start < 0:
        return None
    try:
        obj = json.loads(text[start:])
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


# --------------------------------------------------------------------- loop


class VoiceCommandLoop:
    """Hotkey presses -> transcript -> agent -> done, as one pollable loop."""

    def __init__(self, hotkeys: Hotkeys, make_session: Callable[[], Any],
                 runner: Callable[[str], AgentOutcome], *,
                 emit: Callable[[dict], None] | None = None,
                 clock: Callable[[], float] = time.perf_counter,
                 sleep: Callable[[float], None] = time.sleep,
                 poll_s: float = 0.01, listen_timeout_s: float = 20.0):
        self.hotkeys = hotkeys
        self.make_session = make_session
        self.runner = runner
        self.emit = emit
        self.clock = clock
        self.sleep = sleep
        self.poll_s = poll_s
        self.listen_timeout_s = listen_timeout_s
        self.state = IDLE
        self.events: list[dict] = []
        self.finished = 0
        self.last: AgentOutcome | None = None
        self._session: Any = None
        self._listen_started = 0.0
        self._stopped = False

    # -- plumbing -------------------------------------------------------------

    def _emit(self, event: dict) -> None:
        event = {"at": round(self.clock(), 3), **event}
        self.events.append(event)
        if self.emit is not None:
            self.emit(event)

    def stop(self) -> None:
        self._stopped = True

    def _drop_session(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            try:
                session.stop()
            except Exception:  # noqa: BLE001 - teardown must not raise
                pass

    # -- states ---------------------------------------------------------------

    def _begin_listen(self) -> None:
        try:
            session = self.make_session()
            session.start()
        except Exception as exc:  # noqa: BLE001
            self._emit({"kind": "error", "reason": f"listen: {type(exc).__name__}: {exc}"})
            return
        self._session = session
        self._listen_started = self.clock()
        self.state = LISTENING
        self._emit({"kind": "listening"})

    def _poll_listening(self) -> None:
        if self.state != LISTENING or self._session is None:
            return
        transcript = self._session.poll()
        if transcript is not None:
            self._finish_listen(transcript=transcript)
        elif self._session.error:
            reason = self._session.error
            self.state = IDLE
            self._drop_session()
            self._emit({"kind": "error", "reason": reason})
        elif self.clock() - self._listen_started > self.listen_timeout_s:
            self._finish_listen(forced=True)

    def _finish_listen(self, transcript: Transcript | None = None, forced: bool = False) -> None:
        session = self._session
        self._session = None
        error = session.error if session is not None else None
        if transcript is None and session is not None:
            transcript = session.stop()
            error = error or session.error
        elif session is not None:
            session.stop()
        self.state = IDLE
        if transcript is None or not transcript.text.strip():
            if error:
                self._emit({"kind": "error", "reason": error})
            else:
                self._emit({"kind": "no-speech", "stopped_early": forced})
            return
        text = clean_transcript(transcript.text)
        if not text:
            self._emit({"kind": "no-speech", "stopped_early": forced})
            return
        self._emit({
            "kind": "transcript", "text": text, "stt_ms": transcript.stt_ms,
            "audio_ms": transcript.audio_ms, "latency_ms": transcript.latency_ms,
            "engine": transcript.engine, "stopped_early": forced,
        })
        self._run_instruction(text)

    def _run_instruction(self, text: str) -> None:
        self.state = RUNNING
        self._emit({"kind": "running", "instruction": text})
        started = self.clock()
        try:
            outcome = self.runner(text)
        except Exception as exc:  # noqa: BLE001
            outcome = AgentOutcome(text, status="error", reason=f"{type(exc).__name__}: {exc}")
        if outcome is None:
            outcome = AgentOutcome(text, status="error", reason="runner returned nothing")
        self.last = outcome
        self.finished += 1
        self.state = IDLE
        event = {"kind": "done", "elapsed_ms": round((self.clock() - started) * 1000.0, 1),
                 **outcome.as_dict()}
        if outcome.status == "unplanned":
            event["hint"] = unplanned_hint()
        self._emit(event)
        self.hotkeys.poll()   # presses that arrived while acting are ignored

    def _on_hotkey(self, event: str) -> None:
        if event != "press":
            return
        if self.state == IDLE:
            self._begin_listen()
        elif self.state == LISTENING:
            self._finish_listen(forced=True)
        else:
            self._emit({"kind": "busy", "state": self.state})

    # -- main -----------------------------------------------------------------

    def run(self, max_instructions: int = 0) -> list[dict]:
        self._stopped = False
        self.hotkeys.start()
        self._emit({"kind": "ready"})
        try:
            while not self._stopped:
                for event in self.hotkeys.poll():
                    self._on_hotkey(event)
                self._poll_listening()
                if max_instructions and self.finished >= max_instructions and self.state == IDLE:
                    break
                if self.state == IDLE and self.hotkeys.exhausted:
                    if not self._stopped and getattr(self.hotkeys, "error", ""):
                        self._emit({"kind": "error",
                                    "reason": f"hotkey helper stopped: {self.hotkeys.error}"})
                    break
                self.sleep(self.poll_s)
        finally:
            self._drop_session()
            self.hotkeys.stop()
        self._emit({"kind": "stopped", "instructions": self.finished})
        return self.events


# ---------------------------------------------------------------------- CLI


def run_once(wav: str | Path, *, live: bool = False, min_idle: int = 300,
             silence_ms: float = 420.0, engine=None, runner=None,
             mode: str | None = "cloud", config: str | Path | None = None,
             provider: str | None = "antseed") -> list[dict]:
    """One WAV as if it had been spoken after a hotkey press."""
    engine = engine or discover_engine()
    make_session = lambda: AudioListenSession(  # noqa: E731
        engine, lambda: WavCapture(wav, realtime=False), silence_ms=silence_ms)
    hotkeys = ListHotkeys(["press"])
    runner = runner or AgentRunner(live=live, min_idle=min_idle, mode=mode, config=config,
                                   provider=provider)
    loop = VoiceCommandLoop(hotkeys, make_session, runner, listen_timeout_s=30.0)
    return loop.run(max_instructions=1)


def run_listen(*, live: bool, min_idle: int, key: str, mods: str,
               engine=None, runner=None, emit=None, hud: bool = False,
               hotkeys: Hotkeys | None = None, make_session=None,
               mode: str | None = "cloud", config: str | Path | None = None,
               provider: str | None = "antseed") -> list[dict]:
    engine = engine or discover_engine()
    if hotkeys is None:
        binary = ensure_hotkey_binary()
        hotkeys = HotkeyProcess(binary, key=key, mods=mods)
    if make_session is None:
        make_session = lambda: AudioListenSession(engine, MicCapture)  # noqa: E731
    hud_proc = None
    if hud:
        hud_proc = HudProcess(ensure_hud_binary())
        hud_proc.start()
        downstream = emit

        def emit_both(event: dict) -> None:
            hud_proc.send(event)
            if downstream is not None:
                downstream(event)

        emit = emit_both
    try:
        runner = runner or AgentRunner(live=live, min_idle=min_idle, mode=mode, config=config,
                                   provider=provider)
        loop = VoiceCommandLoop(hotkeys, make_session, runner, emit=emit)
        return loop.run()
    finally:
        if hud_proc is not None:
            hud_proc.stop()


def _print_event(event: dict) -> None:
    kind = event.get("kind")
    if kind == "transcript":
        print(f"heard: {event.get('text')}  (stt {event.get('stt_ms', 0):.0f} ms)")
    elif kind == "done":
        print(event.get("summary", ""))
        if event.get("hint"):
            print(f"  {event['hint']}")
    elif kind == "error":
        print(f"error: {event.get('reason')}")
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m harness.voice_command")
    sub = parser.add_subparsers(dest="cmd", required=True)

    once = sub.add_parser("once", help="one WAV as if spoken after a hotkey press")
    once.add_argument("--wav", required=True)
    once.add_argument("--live", action="store_true", help="act on the real screen")
    once.add_argument("--min-idle", type=int, default=300)
    once.add_argument("--json", action="store_true")
    once.add_argument("--mode", default="cloud", choices=("local", "hybrid", "cloud"),
                      help="cloud (default): template fast path, then the model planner")
    once.add_argument("--provider", default="antseed,magpie",
                      help="cloud planner provider, or a comma list to fall back through "
                           "(default antseed,magpie)")
    once.add_argument("--config", default=None)

    listen = sub.add_parser("listen", help="the hotkey loop")
    listen.add_argument("--offline", action="store_true", help="use the offline demo device")
    listen.add_argument("--min-idle", type=int, default=300)
    listen.add_argument("--key", default="space")
    listen.add_argument("--mods", default="ctrl,alt")
    listen.add_argument("--json", action="store_true")
    listen.add_argument("--no-hud", action="store_true", help="no status pill on screen")
    listen.add_argument("--stdin-hotkeys", action="store_true",
                        help="debug: a press per stdin line instead of the global hotkey")
    listen.add_argument("--mode", default="cloud", choices=("local", "hybrid", "cloud"),
                        help="cloud (default): template fast path, then the model planner")
    listen.add_argument("--provider", default="antseed,magpie",
                        help="cloud planner provider, or a comma list to fall back through "
                             "(default antseed,magpie)")
    listen.add_argument("--config", default=None, help="Skyfall config JSON")

    probe_p = sub.add_parser("probe", help="engine, model, mode and hotkey helper status")
    probe_p.add_argument("--mode", default=None, choices=("local", "hybrid", "cloud"))
    probe_p.add_argument("--config", default=None)

    args = parser.parse_args(argv)

    if args.cmd == "probe":
        engine = discover_engine()
        binary = ensure_hotkey_binary()
        from .skyfall_modes import probe as mode_probe

        print(json.dumps({
            "engine": type(engine).__name__, "available": engine.available()[0],
            "engine_detail": engine.available()[1], "hotkey_binary": str(binary),
            "hotkey_source": str(HOTKEY_SRC), "modes": mode_probe(args.mode, args.config),
        }, indent=2))
        return 0

    if args.cmd == "once":
        events = run_once(args.wav, live=args.live, min_idle=args.min_idle,
                          mode=args.mode, config=args.config, provider=args.provider)
    else:
        def emit(event: dict) -> None:
            if args.json:
                print(json.dumps(event, ensure_ascii=False), flush=True)
            else:
                _print_event(event)
        events = run_listen(live=not args.offline, min_idle=args.min_idle,
                            key=args.key, mods=args.mods, emit=emit,
                            hud=not args.no_hud and not args.json,
                            hotkeys=StdinHotkeys() if args.stdin_hotkeys else None,
                            mode=args.mode, config=args.config, provider=args.provider)

    if args.json and args.cmd == "once":
        for event in events:
            print(json.dumps(event, ensure_ascii=False))
    elif args.cmd == "once":
        for event in events:
            if event.get("kind") in ("transcript", "done", "error", "no-speech"):
                _print_event(event)
    done = [e for e in events if e.get("kind") == "done"]
    return 0 if done and done[-1].get("status") == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
