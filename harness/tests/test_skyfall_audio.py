"""Audio lane tests: no microphone, no whisper binary, no real clock.

Synthetic 16 kHz PCM stands in for speech, `WavCapture` on a `FakeClock` drives
the daemon, and a fake engine returns canned text — the same `AudioDaemon` and
`Change` records the live lane produces.
"""

from __future__ import annotations

import array
import io
import json
import math
import os
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path

from harness.elements import Element
from harness.policy import Choice
from harness.skyfall_audio import (AUDIO_SOURCE, KIND_FINAL, KIND_PARTIAL, KIND_SPEECH_START,
                                   AudioDaemon, AudioError, EnergySegmenter, EngineResult,
                                   MicCapture, MlxWhisperEngine, STTUnavailable, StubEngine,
                                   WhisperCppEngine,
                                   WavCapture, _clean_whisper_text, bench, discover_engine,
                                   ensure_helper, find_whisper_model, frame_rms, pcm_to_wav_bytes,
                                   probe, read_pcm_wav, suggest_threshold, word_error_rate)
from harness.skyfall_loop import (Change, CompositeSource, FakeClock, ListSource, QueueSource,
                                  SkyfallLoop, tree_verify)

RATE = 16000
FRAME_MS = 30


def pcm_tone(ms: int, *, amp: int = 4000, freq: float = 440.0, rate: int = RATE) -> bytes:
    n = int(rate * ms / 1000)
    a = array.array("h", (int(amp * math.sin(2 * math.pi * freq * i / rate)) for i in range(n)))
    return a.tobytes()


def pcm_silence(ms: int, *, amp: int = 0, rate: int = RATE) -> bytes:
    n = int(rate * ms / 1000)
    return (array.array("h", [amp] * n)).tobytes()


def frames(pcm: bytes, frame_ms: int = FRAME_MS):
    step = RATE * frame_ms // 1000 * 2
    return [pcm[i:i + step] for i in range(0, len(pcm), step)]


def write_wav(path: Path, pcm: bytes, rate: int = RATE) -> Path:
    path.write_bytes(pcm_to_wav_bytes(pcm, rate))
    return path


class FakeEngine:
    """Instant local STT: records what it saw and returns canned text."""

    name = "fake"

    def __init__(self, text: str = "open the notes app", *, fail: Exception | None = None,
                 clock: FakeClock | None = None, delay_s: float = 0.0,
                 fn=None):
        self.text = text
        self.fail = fail
        self.clock = clock
        self.delay_s = delay_s
        self.fn = fn
        self.calls: list[tuple[int, int, str]] = []

    def available(self):
        return True, "ok"

    def transcribe(self, pcm: bytes, rate: int = RATE, language: str = "en") -> EngineResult:
        self.calls.append((len(pcm), rate, language))
        if self.clock is not None and self.delay_s > 0:
            self.clock.advance(self.delay_s)
        elif self.delay_s > 0:
            time.sleep(self.delay_s)
        if self.fail is not None:
            raise self.fail
        text = self.fn(pcm) if self.fn else self.text
        return EngineResult(text, stt_ms=self.delay_s * 1000.0, cpu_ms=1.0, engine=self.name)


def drain(daemon: AudioDaemon, timeout: float = 10.0) -> list[Change]:
    out: list[Change] = []
    deadline = time.time() + timeout
    while not daemon.done and time.time() < deadline:
        out.extend(daemon.poll())
        if not daemon.done:
            time.sleep(0.005)
    daemon.stop()
    out.extend(daemon.poll())
    return out


def run_wav(tmp: Path, pcm: bytes, engine, *, partial_ms: float = 0.0,
            segmenter: EnergySegmenter | None = None, clock: FakeClock | None = None):
    clock = clock or FakeClock(0.0)
    path = write_wav(tmp / "speech.wav", pcm)
    capture = WavCapture(path, realtime=False, clock=clock.now, sleep=clock.sleep)
    daemon = AudioDaemon(engine=engine, capture=capture,
                         segmenter=segmenter or EnergySegmenter(threshold=1000.0, adaptive=False),
                         partial_ms=partial_ms, clock=clock.now)
    daemon.start()
    changes = drain(daemon)
    return changes, daemon, clock


# ------------------------------------------------------------------- sampling


class SamplingTests(unittest.TestCase):
    def test_frame_rms(self):
        self.assertEqual(frame_rms(b""), 0.0)
        self.assertEqual(frame_rms(pcm_silence(30)), 0.0)
        dc = array.array("h", [1000] * 480).tobytes()
        self.assertAlmostEqual(frame_rms(dc), 1000.0, delta=1e-6)

    def test_wav_roundtrip_and_16k_mono_check(self):
        pcm = pcm_tone(300)
        with tempfile.TemporaryDirectory() as d:
            p = write_wav(Path(d) / "a.wav", pcm)
            got, rate = read_pcm_wav(p)
            self.assertEqual((got, rate), (pcm, RATE))
            # wrong channel count is refused with a conversion hint
            stereo = Path(d) / "stereo.wav"
            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                w.setnchannels(2)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(pcm)
            stereo.write_bytes(buf.getvalue())
            with self.assertRaises(AudioError):
                read_pcm_wav(stereo)

    def test_suggest_threshold_tracks_level(self):
        quiet = pcm_silence(120, amp=20) + pcm_tone(300, amp=4000) + pcm_silence(120, amp=20)
        loud = pcm_silence(120, amp=20) + pcm_tone(300, amp=20000) + pcm_silence(120, amp=20)
        self.assertGreaterEqual(suggest_threshold(quiet), 80.0)
        self.assertGreater(suggest_threshold(loud), suggest_threshold(quiet))
        self.assertEqual(suggest_threshold(b""), 300.0)

    def test_word_error_rate(self):
        self.assertEqual(word_error_rate("Click the Save button.", "click the save button"), 0.0)
        self.assertAlmostEqual(word_error_rate("click the save button", "click the button"), 0.25)
        self.assertEqual(word_error_rate("", ""), 0.0)
        self.assertEqual(word_error_rate("hello", ""), 1.0)


# ------------------------------------------------------------------ segmenter


class SegmenterTests(unittest.TestCase):
    def feed_all(self, seg: EnergySegmenter, pcm: bytes, *, t0: float = 0.0):
        starts, segs = [], []
        at = t0
        for frame in frames(pcm):
            at += FRAME_MS / 1000.0
            started, finished = seg.feed(frame, at)
            if started is not None:
                starts.append(started)
            if finished is not None:
                segs.append(finished)
        return starts, segs, at

    def test_one_utterance_with_pre_roll_and_silence(self):
        pcm = pcm_silence(300) + pcm_tone(600) + pcm_silence(600)
        seg = EnergySegmenter(threshold=1000.0, adaptive=False, pre_roll_ms=90.0,
                              silence_ms=420.0, min_speech_ms=150.0)
        starts, segs, end = self.feed_all(seg, pcm)
        self.assertEqual(len(starts), 1)
        self.assertEqual(len(segs), 1)
        s = segs[0]
        self.assertEqual(s.seq, 1)
        self.assertTrue(s.rms > 1000.0)
        # speech energy runs 0.30..0.90 s; pre-roll adds 90 ms in front
        self.assertAlmostEqual(s.started_at, 0.30 - 0.09, delta=0.035)
        self.assertAlmostEqual(starts[0], s.started_at)
        # ended at the last speech frame (~0.90 s), not after the silence tail
        self.assertAlmostEqual(s.ended_at, 0.90, delta=0.04)
        self.assertFalse(s.forced)
        # pcm carries the speech plus the 150 ms tail for the recognizer
        self.assertGreaterEqual(len(s.pcm) / 2 / RATE, 0.60 + 0.15 - 0.02)
        self.assertLess(len(s.pcm) / 2 / RATE, 0.60 + 0.35 + 0.09)

    def test_short_blip_is_not_speech(self):
        pcm = pcm_silence(150) + pcm_tone(30) + pcm_silence(600)
        seg = EnergySegmenter(threshold=1000.0, adaptive=False, min_speech_ms=150.0)
        starts, segs, _ = self.feed_all(seg, pcm)
        self.assertEqual(starts, [])
        self.assertEqual(segs, [])
        self.assertFalse(seg.speaking)

    def test_two_utterances_in_one_stream(self):
        pcm = (pcm_silence(150) + pcm_tone(450) + pcm_silence(600)
               + pcm_tone(300) + pcm_silence(500))
        seg = EnergySegmenter(threshold=1000.0, adaptive=False)
        starts, segs, _ = self.feed_all(seg, pcm)
        self.assertEqual([s.seq for s in segs], [1, 2])
        self.assertEqual(len(starts), 2)
        self.assertGreater(segs[1].started_at, segs[0].ended_at)

    def test_max_segment_forces_a_cut(self):
        seg = EnergySegmenter(threshold=1000.0, adaptive=False, max_segment_ms=300.0,
                              min_speech_ms=90.0, silence_ms=420.0)
        starts, segs, _ = self.feed_all(seg, pcm_tone(900))
        self.assertGreaterEqual(len(segs), 1)
        self.assertTrue(segs[0].forced)
        self.assertLessEqual((segs[0].ended_at - segs[0].started_at) * 1000.0, 300.0 + FRAME_MS)

    def test_flush_closes_open_speech(self):
        seg = EnergySegmenter(threshold=1000.0, adaptive=False, silence_ms=420.0)
        self.feed_all(seg, pcm_tone(400))
        self.assertTrue(seg.speaking)
        self.assertTrue(len(seg.current_pcm()) > 0)
        out = seg.flush(1.0)
        self.assertIsNotNone(out)
        self.assertTrue(out.forced)
        self.assertFalse(seg.speaking)
        self.assertEqual(seg.flush(1.0), None)

    def test_adaptive_floor_raises_the_threshold(self):
        seg = EnergySegmenter(threshold=100.0, adaptive=True, noise_gain=5.0, noise_cap=1500.0)
        for i in range(40):
            seg.feed(pcm_silence(30, amp=50), 0.03 * (i + 1))
        self.assertAlmostEqual(seg.noise_floor, 50.0, delta=1.0)
        self.assertAlmostEqual(seg.effective_threshold(), 250.0, delta=5.0)

    def test_short_pause_inside_speech_does_not_split(self):
        pcm = pcm_tone(300) + pcm_silence(150) + pcm_tone(300) + pcm_silence(600)
        seg = EnergySegmenter(threshold=1000.0, adaptive=False, silence_ms=420.0)
        _, segs, _ = self.feed_all(seg, pcm)
        self.assertEqual(len(segs), 1)
        self.assertGreaterEqual(len(segs[0].pcm) / 2 / RATE, 0.70)


# ------------------------------------------------------------------- daemon


class DaemonTests(unittest.TestCase):
    def test_transcript_change_carries_the_loop_contract(self):
        with tempfile.TemporaryDirectory() as d:
            engine = FakeEngine("open the notes app")
            pcm = pcm_silence(300) + pcm_tone(600) + pcm_silence(600)
            changes, daemon, clock = run_wav(Path(d), pcm, engine)
            kinds = [c.kind for c in changes]
            self.assertEqual(kinds.count(KIND_SPEECH_START), 1)
            finals = [c for c in changes if c.kind == KIND_FINAL]
            self.assertEqual(len(finals), 1)
            c = finals[0]
            self.assertEqual(c.source, AUDIO_SOURCE)
            self.assertEqual(c.detail["text"], "open the notes app")
            self.assertTrue(c.detail["is_final"])
            self.assertEqual(c.at, c.detail["ended_at"])
            self.assertGreaterEqual(c.at, c.detail["started_at"])
            self.assertGreaterEqual(c.detail["latency_ms"], 0.0)
            self.assertEqual(c.detail["engine"], "fake")
            self.assertGreater(c.detail["audio_ms"], 500.0)
            self.assertEqual(len(engine.calls), 1)
            self.assertEqual(engine.calls[0][1], RATE)
            self.assertEqual(daemon.error, None)
            s = daemon.summary()
            self.assertEqual(s["finals"], 1)
            self.assertEqual(s["latency_ms"]["n"], 1)
            self.assertGreater(s["daemon_cpu_ms"], 0.0)

    def test_changes_are_sorted_and_poll_never_blocks(self):
        with tempfile.TemporaryDirectory() as d:
            pcm = (pcm_silence(120) + pcm_tone(450) + pcm_silence(600)
                   + pcm_tone(450) + pcm_silence(600))
            engine = FakeEngine(fn=lambda p: f"utterance {len(p)}")
            changes, daemon, _ = run_wav(Path(d), pcm, engine)
            self.assertEqual([c.kind for c in changes].count(KIND_FINAL), 2)
            self.assertEqual(changes, sorted(changes, key=lambda c: c.at))
            t0 = time.perf_counter()
            self.assertEqual(daemon.poll(), [])
            self.assertLess(time.perf_counter() - t0, 0.05)

    def test_empty_transcript_is_not_emitted(self):
        with tempfile.TemporaryDirectory() as d:
            engine = FakeEngine("   ")
            pcm = pcm_silence(120) + pcm_tone(450) + pcm_silence(600)
            changes, daemon, _ = run_wav(Path(d), pcm, engine)
            self.assertEqual([c for c in changes if c.kind == KIND_FINAL], [])
            self.assertEqual([c.kind for c in changes].count(KIND_SPEECH_START), 1)

    def test_stub_engine_records_unavailable_without_crashing(self):
        with tempfile.TemporaryDirectory() as d:
            engine = StubEngine("no model here")
            self.assertEqual(engine.available(), (False, "no model here"))
            with self.assertRaises(STTUnavailable):
                engine.transcribe(b"\x00\x00" * 100)
            pcm = pcm_silence(120) + pcm_tone(450) + pcm_silence(600)
            changes, daemon, _ = run_wav(Path(d), pcm, engine)
            self.assertEqual([c for c in changes if c.kind == KIND_FINAL], [])
            self.assertIn("no model here", daemon.error)
            self.assertEqual(daemon.summary()["errors"], 1)

    def test_engine_exception_is_counted_not_raised(self):
        with tempfile.TemporaryDirectory() as d:
            engine = FakeEngine(fail=RuntimeError("boom"))
            pcm = pcm_silence(120) + pcm_tone(450) + pcm_silence(600)
            _, daemon, _ = run_wav(Path(d), pcm, engine)
            self.assertIn("boom", daemon.error)
            self.assertEqual(daemon.summary()["errors"], 1)

    def test_partial_then_final(self):
        # Partials need the worker to run while audio streams in, so this one
        # plays in real time (about a second of wall clock).
        with tempfile.TemporaryDirectory() as d:
            engine = FakeEngine(fn=lambda p: f"words so far {len(p)}")
            pcm = pcm_silence(150) + pcm_tone(600) + pcm_silence(600)
            path = write_wav(Path(d) / "p.wav", pcm)
            capture = WavCapture(path, realtime=True)
            daemon = AudioDaemon(engine=engine, capture=capture,
                                 segmenter=EnergySegmenter(threshold=1000.0, adaptive=False),
                                 partial_ms=100.0)
            daemon.start()
            changes = drain(daemon, timeout=10.0)
            partials = [c for c in changes if c.kind == KIND_PARTIAL]
            finals = [c for c in changes if c.kind == KIND_FINAL]
            self.assertGreaterEqual(len(partials), 2)
            self.assertEqual(len(finals), 1)
            for p in partials:
                self.assertFalse(p.detail["is_final"])
                self.assertEqual(p.source, AUDIO_SOURCE)
                self.assertLessEqual(p.detail["emitted_at"], finals[0].detail["emitted_at"])
                self.assertGreaterEqual(p.detail["latency_ms"], 0.0)
            self.assertTrue(finals[0].detail["is_final"])
            sizes = [p.detail["audio_ms"] for p in partials]
            self.assertEqual(sizes, sorted(sizes))
            s = daemon.summary()
            self.assertEqual(s["partials"], len(partials))
            self.assertEqual(s["partials"], s["partial_latency_ms"]["n"])

    def test_audio_events_merge_into_a_composite_source(self):
        with tempfile.TemporaryDirectory() as d:
            engine = FakeEngine("click save")
            pcm = pcm_silence(120) + pcm_tone(450) + pcm_silence(600)
            changes, _, _ = run_wav(Path(d), pcm, engine)
            other = ListSource([Change(at=0.0, source="ax", kind="AXValueChanged")])
            merged = CompositeSource(other, ListSource(changes)).poll()
            self.assertEqual(merged[0].source, "ax")
            self.assertEqual(merged, sorted(merged, key=lambda c: c.at))
            self.assertIn(KIND_FINAL, [c.kind for c in merged])


class ScriptedCaptureTests(unittest.TestCase):
    """MicCapture against a fake helper: JSON control lines on stderr, PCM on stdout."""

    def helper(self, pcm: bytes, *, error: str | None = None):
        ready = json.dumps({"type": "ready", "rate": RATE, "frame_ms": FRAME_MS, "mic": "authorized"})
        stats = json.dumps({"type": "stats", "samples": len(pcm) // 2, "frames": 1})
        code = f"""
import sys
sys.stderr.write({ready!r} + "\\n"); sys.stderr.flush()
"""
        if error:
            code += f"sys.stderr.write({json.dumps({'type': 'error', 'message': error})!r} + '\\n'); sys.stderr.flush()\nsys.exit(2)\n"
        else:
            code += f"sys.stdout.buffer.write({pcm!r}); sys.stdout.buffer.flush()\nsys.stderr.write({stats!r} + '\\n'); sys.stderr.flush()\n"
        return [sys.executable, "-c", code]

    def test_frames_arrive_with_timestamps_and_ready_message(self):
        pcm = pcm_tone(150, amp=3000)
        cap = MicCapture(command=self.helper(pcm))
        cap.start()
        got = list(cap.frames())
        cap.stop()
        self.assertEqual(cap.ready.get("mic"), "authorized")
        self.assertEqual(cap.error_msg, None)
        self.assertGreaterEqual(len(got), 1)
        self.assertEqual(b"".join(f for f, _ in got), pcm)
        stamps = [t for _, t in got]
        self.assertEqual(stamps, sorted(stamps))
        self.assertEqual(cap.stats.get("samples"), len(pcm) // 2)

    def test_helper_error_surfaces_on_the_daemon(self):
        cap = MicCapture(command=self.helper(b"", error="start timed out; permission pending"))
        engine = FakeEngine()
        daemon = AudioDaemon(engine=engine, capture=cap)
        daemon.start()
        deadline = time.time() + 5.0
        while not daemon.done and time.time() < deadline:
            time.sleep(0.01)
        daemon.stop()
        self.assertIn("permission pending", daemon.error or "")
        self.assertEqual(daemon.poll(), [])

    def test_helper_script_feeds_the_daemon_end_to_end(self):
        pcm = pcm_silence(120) + pcm_tone(450, amp=3000) + pcm_silence(600)
        cap = MicCapture(command=self.helper(pcm))
        engine = FakeEngine("open notes")
        daemon = AudioDaemon(engine=engine, capture=cap,
                             segmenter=EnergySegmenter(threshold=1000.0, adaptive=False))
        daemon.start()
        changes = drain(daemon, timeout=8.0)
        finals = [c for c in changes if c.kind == KIND_FINAL]
        self.assertEqual(len(finals), 1)
        self.assertEqual(finals[0].detail["text"], "open notes")
        self.assertEqual(finals[0].source, AUDIO_SOURCE)


# ------------------------------------------------------------------ engines


class EngineTests(unittest.TestCase):
    def test_clean_whisper_text_strips_markers_and_noise(self):
        raw = "\n [BLANK_AUDIO]\n Open the Notes app.\nwhisper_print_timings: load time\n"
        self.assertEqual(_clean_whisper_text(raw), "Open the Notes app.")
        self.assertEqual(_clean_whisper_text("[BLANK_AUDIO]\n"), "")

    def test_whisper_engine_runs_the_command_and_times_it(self):
        script = [sys.executable, "-c",
                  "import sys; args = sys.argv[1:]; "
                  "assert '-nt' in args and '-np' in args and '-m' in args, args; "
                  "assert args[args.index('-f') + 1].endswith('.wav') and __import__('os').path.exists(args[args.index('-f') + 1]); "
                  "print('click the save button')"]
        engine = WhisperCppEngine(model="fake.bin", command=script)
        ok, why = engine.available()
        self.assertTrue(ok, why)
        res = engine.transcribe(pcm_tone(200, amp=3000))
        self.assertEqual(res.text, "click the save button")
        self.assertEqual(res.engine, "whisper.cpp")
        self.assertGreater(res.stt_ms, 0.0)
        self.assertGreaterEqual(res.cpu_ms, 0.0)
        self.assertEqual(engine.calls, 1)

    def test_whisper_engine_nonzero_exit_is_stt_unavailable(self):
        script = [sys.executable, "-c",
                  "import sys; sys.stderr.write('model load failed\\n'); sys.exit(1)"]
        engine = WhisperCppEngine(model="fake.bin", command=script)
        with self.assertRaises(STTUnavailable) as ctx:
            engine.transcribe(pcm_tone(100))
        self.assertIn("model load failed", str(ctx.exception))

    def test_mlx_engine_decodes_pcm_and_calls_transcribe_in_process(self):
        from unittest import mock
        seen = {}

        class FakeArray(list):
            def astype(self, _dtype):
                return FakeArray(float(v) for v in self)

            def __truediv__(self, k):
                return FakeArray(v / k for v in self)

        class FakeNumpy:
            @staticmethod
            def frombuffer(pcm, dtype):
                a = array.array("h")
                a.frombytes(pcm)
                return FakeArray(a)

        def fake_transcribe(audio, **kwargs):
            seen["audio"] = audio
            seen["kwargs"] = kwargs
            return {"text": "\n Open the Notes app and create a new note.\n"}

        pcm = pcm_tone(100)
        engine = MlxWhisperEngine(transcribe=fake_transcribe)
        with mock.patch.dict(sys.modules, {"numpy": FakeNumpy}):
            res = engine.transcribe(pcm)
        self.assertEqual(res.text, "Open the Notes app and create a new note.")
        self.assertEqual(res.engine, "mlx-whisper")
        self.assertEqual(len(seen["audio"]), len(pcm) // 2)
        self.assertAlmostEqual(max(seen["audio"]), 4000 / 32768.0, places=3)
        self.assertEqual(seen["kwargs"]["path_or_hf_repo"], MlxWhisperEngine.DEFAULT_MODEL)
        self.assertGreater(res.stt_ms, 0.0)
        self.assertEqual(engine.calls, 1)

    def test_mlx_engine_unavailable_without_the_package(self):
        from unittest import mock
        with mock.patch.dict(sys.modules, {"mlx_whisper": None}):
            engine = MlxWhisperEngine()
            ok, why = engine.available()
            self.assertFalse(ok)
            self.assertIn("mlx_whisper", why)
            with self.assertRaises(STTUnavailable):
                engine.transcribe(pcm_tone(100))
            with mock.patch.dict(os.environ, {"SKYFALL_STT": "mlx"}):
                self.assertIsInstance(discover_engine(), StubEngine)

    def test_whisper_engine_without_model_is_unavailable(self):
        engine = WhisperCppEngine(model="/nonexistent/ggml-none.bin", cli="/bin/true")
        ok, why = engine.available()
        self.assertFalse(ok)
        self.assertIn("model", why)
        with self.assertRaises(STTUnavailable):
            engine.transcribe(pcm_tone(100))

    def test_model_discovery_prefers_base_en_and_skips_test_models(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "ggml-base.en.bin").write_bytes(b"x" * 1_100_000)
            (root / "ggml-tiny.bin").write_bytes(b"x" * 1_100_000)
            (root / "for-tests-ggml-tiny.bin").write_bytes(b"x" * 1_100_000)
            found = find_whisper_model(dirs=[root])
            self.assertEqual(found.name, "ggml-base.en.bin")
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "for-tests-ggml-tiny.bin").write_bytes(b"x" * 1_100_000)
            (root / "tiny.bin").write_bytes(b"x" * 100)
            self.assertIsNone(find_whisper_model(dirs=[root]))
            self.assertIsNone(find_whisper_model(dirs=[root / "missing"]))

    def test_discover_engine_falls_back_to_stub(self):
        from unittest import mock
        with mock.patch("harness.skyfall_audio.find_whisper_cli", return_value=None), \
                mock.patch("harness.skyfall_audio.find_whisper_model", return_value=None):
            engine = discover_engine()
        self.assertIsInstance(engine, StubEngine)
        ok, why = engine.available()
        self.assertFalse(ok)
        self.assertIn("no local STT", why)


# ------------------------------------------------------------------- bench


class BenchTests(unittest.TestCase):
    def test_bench_reports_direct_and_stream_results(self):
        with tempfile.TemporaryDirectory() as d:
            pcm = pcm_silence(150) + pcm_tone(600) + pcm_silence(600)
            path = write_wav(Path(d) / "u.wav", pcm)
            engine = FakeEngine("open the notes app")
            out = bench(engine, path, ref="open the notes app", repeat=2, realtime=False)
            self.assertEqual(out["engine"], "fake")
            self.assertEqual(len(out["direct"]), 2)
            self.assertEqual(out["direct"][0]["wer"], 0.0)
            s = out["stream"]
            self.assertEqual(s["speech_starts"], 1)
            self.assertEqual(len(s["finals"]), 1)
            self.assertEqual(s["finals"][0]["text"], "open the notes app")
            self.assertEqual(s["summary"]["finals"], 1)
            self.assertGreater(out["audio_ms"], 1000.0)


# -------------------------------------------------------------------- probe


class ProbeTests(unittest.TestCase):
    def test_probe_returns_machine_capabilities(self):
        out = probe(mic_seconds=0.0)
        for key in ("engine", "stt_available", "why", "whisper_cli", "model", "capture",
                    "apple_speech_pyobjc", "python"):
            self.assertIn(key, out)
        self.assertIsInstance(out["stt_available"], bool)
        self.assertIn("mic_status", out["capture"])
        self.assertIsInstance(out["apple_speech_pyobjc"], dict)
        json.dumps(out)   # JSON-ready

    def test_helper_is_compiled_from_source(self):
        binary = ensure_helper()
        self.assertTrue(binary.exists())
        self.assertGreater(binary.stat().st_size, 1000)


# --------------------------------------------------------------------- loop


class LoopIntegrationTests(unittest.TestCase):
    """An audio transcript is a change like any other: it drives the loop's
    decide -> act -> verify path, with `react_ms` measured from speech end."""

    def test_transcript_event_drives_the_loop(self):
        with tempfile.TemporaryDirectory() as d:
            clock = FakeClock(0.0)
            engine = FakeEngine("click the save button", clock=clock, delay_s=0.4)
            pcm = pcm_silence(150) + pcm_tone(450) + pcm_silence(600)
            changes, _, clock = run_wav(Path(d), pcm, engine, clock=clock)
            final = [c for c in changes if c.kind == KIND_FINAL][0]
            self.assertAlmostEqual(final.at, final.detail["ended_at"])
            self.assertEqual(final.detail["stt_ms"], 400.0)
            self.assertGreaterEqual(final.detail["latency_ms"], 400.0)

            target = Element("button", "Save", 500, 300, 80, 30, "code")
            panel = Element("text", "Notes", 0, 0, 300, 20, "code")
            loop_clock = FakeClock(final.detail["emitted_at"])
            seen = {"actions": [], "observes": 0}
            trees = [[panel, target], [panel]]

            def observe():
                loop_clock.advance(0.012)
                seen["observes"] += 1
                return trees[min(seen["observes"], len(trees)) - 1]

            def act(action):
                loop_clock.advance(0.002)
                seen["actions"].append(action.element.label)
                return {"did": "click"}

            class Policy:
                def choose(self, query, elements):
                    for el in elements:
                        if el.label == "Save":
                            return Choice(el, "pruner", ms=0.2)
                    return Choice(None, "none", 0.0)

            source = QueueSource()
            source.push(final)
            loop = SkyfallLoop("click the save button", source=source, observe=observe,
                               policy=Policy(), act=act, verify=tree_verify, clock=loop_clock)
            records = loop.run_once()
            self.assertEqual(len(records), 1)
            rec = records[0]
            self.assertEqual(rec.outcome, "verified")
            self.assertEqual(rec.event_at, final.at)
            self.assertEqual(seen["actions"], ["Save"])
            # react_ms counts from speech end, so it contains the 400 ms STT call
            self.assertGreaterEqual(rec.react_ms, 400.0)

if __name__ == "__main__":
    unittest.main()
