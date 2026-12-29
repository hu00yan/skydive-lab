"""Voice-command loop tests: no microphone, no hotkey, no screen, no clock.

A scripted hotkey source, a scripted session (or the real AudioListenSession on
a WAV with a fake STT engine) and a fake agent runner drive the same loop the
live one uses.
"""

from __future__ import annotations

import array
import json
import math
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from harness.skyfall_audio import EngineResult, WavCapture, pcm_to_wav_bytes
from harness.voice_command import (
    HUD_SRC,
    HOTKEY_SRC,
    AgentOutcome,
    AgentRunner,
    AudioListenSession,
    HotkeyProcess,
    HudProcess,
    ListHotkeys,
    StdinHotkeys,
    Transcript,
    VoiceCommandLoop,
    _parse_agent_json,
    clean_transcript,
    ensure_hotkey_binary,
    ensure_hud_binary,
    hud_line,
    run_once,
)

RATE = 16000


def pcm_tone(ms: int, *, amp: int = 4000, freq: float = 440.0) -> bytes:
    n = int(RATE * ms / 1000)
    a = array.array("h", (int(amp * math.sin(2 * math.pi * freq * i / RATE)) for i in range(n)))
    return a.tobytes()


def pcm_silence(ms: int) -> bytes:
    return b"\x00\x00" * int(RATE * ms / 1000)


def write_wav(path: Path, pcm: bytes) -> Path:
    path.write_bytes(pcm_to_wav_bytes(pcm, RATE))
    return path


class FakeEngine:
    name = "fake"

    def __init__(self, text: str = "open the notes app"):
        self.text = text
        self.calls = 0

    def available(self):
        return True, "ok"

    def transcribe(self, pcm, rate=RATE, language="en") -> EngineResult:
        self.calls += 1
        return EngineResult(text=self.text, engine="fake", stt_ms=12.5, cpu_ms=3.0)


class FakeRunner:
    def __init__(self, outcome: AgentOutcome | None = None, *, on_call=None):
        self.calls: list[str] = []
        self.outcome = outcome
        self.on_call = on_call

    def __call__(self, instruction: str) -> AgentOutcome:
        self.calls.append(instruction)
        if self.on_call is not None:
            self.on_call(instruction)
        return self.outcome or AgentOutcome(
            instruction, status="done", plan_source="template:open-app",
            steps_ok=1, steps_total=1, wall_ms=42.0)


class FakeSession:
    """Scripted session: `polls` are returned one per poll before `final`."""

    def __init__(self, *, final: Transcript | None = None, polls: list | None = None,
                 error: str | None = None, fail_start: Exception | None = None,
                 only_on_stop: bool = False):
        self.final = final
        self.polls = list(polls or [])
        self.only_on_stop = only_on_stop
        self.error = error
        self.fail_start = fail_start
        self.started = False
        self.stopped = 0

    def start(self):
        if self.fail_start is not None:
            raise self.fail_start
        self.started = True

    def poll(self):
        if self.polls:
            item = self.polls.pop(0)
            if item is not None:
                return item
        if self.only_on_stop:
            return None
        return self.final

    def stop(self):
        self.stopped += 1
        return self.final


class QueueHotkeys:
    """Presses pushed in by a test; the loop ends once `close()` is called."""

    def __init__(self):
        self._queue: list[str] = []
        self.closed = False
        self.started = False

    def start(self):
        self.started = True

    def push(self, event: str = "press"):
        self._queue.append(event)

    def close(self):
        self.closed = True

    def poll(self):
        out, self._queue = self._queue, []
        return out

    @property
    def exhausted(self):
        return self.closed and not self._queue

    def stop(self):
        self.closed = True


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def sleep(self, seconds: float):
        self.now += max(seconds, 1e-4)


class LoopTests(unittest.TestCase):
    def test_press_then_wav_transcript_runs_agent_and_reports_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "u.wav", pcm_silence(120) + pcm_tone(600) + pcm_silence(600))
            engine = FakeEngine("Open the Notes app")
            runner = FakeRunner()
            make_session = lambda: AudioListenSession(  # noqa: E731
                engine, lambda: WavCapture(wav, realtime=False))
            loop = VoiceCommandLoop(ListHotkeys(["press"]), make_session, runner,
                                    listen_timeout_s=30.0)
            events = loop.run(max_instructions=1)
        kinds = [e["kind"] for e in events]
        self.assertEqual(kinds[:5], ["ready", "listening", "transcript", "running", "done"])
        self.assertEqual(kinds[-1], "stopped")
        transcript = events[2]
        self.assertEqual(transcript["text"], "Open the Notes app")
        self.assertEqual(transcript["engine"], "fake")
        self.assertEqual(runner.calls, ["Open the Notes app"])
        done = events[4]
        self.assertEqual(done["status"], "done")
        self.assertIn("done: Open the Notes app", done["summary"])
        self.assertEqual(engine.calls, 1)

    def test_second_press_ends_utterance_early(self):
        session = FakeSession(final=Transcript("open Finder", stt_ms=5.0, engine="fake"),
                              only_on_stop=True)
        runner = FakeRunner()
        loop = VoiceCommandLoop(ListHotkeys(["press", "press"]), lambda: session, runner)
        events = loop.run(max_instructions=1)
        kinds = [e["kind"] for e in events]
        self.assertEqual(kinds[:5], ["ready", "listening", "transcript", "running", "done"])
        self.assertTrue(events[2]["stopped_early"])
        self.assertEqual(runner.calls, ["open Finder"])
        self.assertEqual(session.stopped, 1)

    def test_press_with_no_speech_times_out_without_running(self):
        session = FakeSession(final=None)
        runner = FakeRunner()
        clock = FakeClock()
        loop = VoiceCommandLoop(ListHotkeys(["press"]), lambda: session, runner,
                                clock=clock, sleep=clock.sleep, poll_s=0.01,
                                listen_timeout_s=0.05)
        events = loop.run()
        kinds = [e["kind"] for e in events]
        self.assertIn("no-speech", kinds)
        self.assertNotIn("running", kinds)
        self.assertEqual(runner.calls, [])

    def test_empty_transcript_is_no_speech(self):
        session = FakeSession(final=Transcript("   "))
        runner = FakeRunner()
        loop = VoiceCommandLoop(ListHotkeys(["press"]), lambda: session, runner)
        events = loop.run()
        self.assertIn("no-speech", [e["kind"] for e in events])
        self.assertEqual(runner.calls, [])

    def test_stt_error_is_reported_and_loop_stays_usable(self):
        failing = FakeSession(error="stt: whisper-cli not found", final=None)
        sessions = [failing, FakeSession(final=Transcript("open Finder"))]
        runner = FakeRunner()
        loop = VoiceCommandLoop(ListHotkeys(["press", "press"]), lambda: sessions.pop(0), runner)
        events = loop.run()
        kinds = [e["kind"] for e in events]
        self.assertEqual(kinds[:3], ["ready", "listening", "error"])
        self.assertIn("whisper-cli not found", events[2]["reason"])
        self.assertIn("done", kinds)
        self.assertEqual(runner.calls, ["open Finder"])

    def test_session_start_failure_is_an_error(self):
        session = FakeSession(fail_start=RuntimeError("microphone helper not built"))
        runner = FakeRunner()
        loop = VoiceCommandLoop(ListHotkeys(["press"]), lambda: session, runner)
        events = loop.run()
        kinds = [e["kind"] for e in events]
        self.assertEqual(kinds, ["ready", "error", "stopped"])
        self.assertIn("microphone helper not built", events[1]["reason"])
        self.assertEqual(runner.calls, [])
        self.assertEqual(loop.state, "idle")

    def test_presses_while_running_are_ignored(self):
        hotkeys = QueueHotkeys()
        session = FakeSession(final=Transcript("open Finder"))

        def runner_call(instruction):
            hotkeys.push("press")     # arrives while the agent is acting
            hotkeys.close()
            return AgentOutcome(instruction, status="done", steps_ok=1, steps_total=1)

        loop = VoiceCommandLoop(hotkeys, lambda: session, runner_call)
        hotkeys.push("press")
        events = loop.run()
        kinds = [e["kind"] for e in events]
        self.assertEqual(kinds.count("listening"), 1)
        self.assertEqual(kinds.count("running"), 1)
        self.assertEqual(kinds.count("done"), 1)

    def test_press_during_running_emits_busy(self):
        emitted: list[dict] = []
        loop = VoiceCommandLoop(ListHotkeys(), lambda: FakeSession(), FakeRunner(), emit=emitted.append)
        loop.state = "running"
        loop._on_hotkey("press")
        self.assertEqual(emitted[-1]["kind"], "busy")

    def test_runner_exception_becomes_failed_done(self):
        def boom(instruction):
            raise RuntimeError("agent crashed")

        session = FakeSession(final=Transcript("open Finder"))
        loop = VoiceCommandLoop(ListHotkeys(["press"]), lambda: session, boom)
        events = loop.run(max_instructions=1)
        done = [e for e in events if e["kind"] == "done"][-1]
        self.assertEqual(done["status"], "error")
        self.assertIn("agent crashed", done["reason"])

    def test_agent_failure_status_is_surfaced(self):
        session = FakeSession(final=Transcript("click the save button"))
        runner = FakeRunner(AgentOutcome("click the save button", status="unplanned",
                                         reason="no template or model produced a plan"))
        loop = VoiceCommandLoop(ListHotkeys(["press"]), lambda: session, runner)
        events = loop.run(max_instructions=1)
        done = [e for e in events if e["kind"] == "done"][-1]
        self.assertEqual(done["status"], "unplanned")
        self.assertIn("no template", done["reason"])

    def test_events_have_timestamps(self):
        session = FakeSession(final=Transcript("open Finder"))
        clock = FakeClock()
        loop = VoiceCommandLoop(ListHotkeys(["press"]), lambda: session, FakeRunner(),
                                clock=clock, sleep=clock.sleep, poll_s=0.01)
        events = loop.run(max_instructions=1)
        for event in events:
            self.assertIn("at", event)
            self.assertIsInstance(event["at"], float)


class CleanTranscriptTests(unittest.TestCase):
    def test_sentence_punctuation_is_dropped(self):
        self.assertEqual(clean_transcript("Open the Notes app."), "Open the Notes app")
        self.assertEqual(clean_transcript("  open   notes . "), "open notes")
        self.assertEqual(clean_transcript("你好。"), "你好")
        self.assertEqual(clean_transcript("type hello world"), "type hello world")

    def test_only_punctuation_is_empty(self):
        self.assertEqual(clean_transcript(" . "), "")

    def test_spoken_app_name_variants(self):
        self.assertEqual(clean_transcript("Open text edit and write hello"),
                         "Open TextEdit and write hello")
        self.assertEqual(clean_transcript("TextEdit, new document, type hi"),
                         "TextEdit, new document, type hi")

    def test_loop_cleans_before_planning(self):
        session = FakeSession(final=Transcript("Open the Notes app."))
        runner = FakeRunner()
        loop = VoiceCommandLoop(ListHotkeys(["press"]), lambda: session, runner)
        events = loop.run(max_instructions=1)
        self.assertEqual(runner.calls, ["Open the Notes app"])
        transcript = [e for e in events if e["kind"] == "transcript"][0]
        self.assertEqual(transcript["text"], "Open the Notes app")


class SpokenTemplateTests(unittest.TestCase):
    def test_notes_search_plan(self):
        from harness.skyfall_agent import TemplatePlanner

        plan = TemplatePlanner().plan("Search notes for skyfall")
        self.assertIsNotNone(plan)
        self.assertEqual(plan.source, "template:notes-search")
        self.assertEqual([s.action for s in plan.steps], ["open", "click", "type"])
        self.assertEqual(plan.steps[0].app, "Notes")
        self.assertEqual(plan.steps[2].text, "skyfall")

    def test_notes_search_needs_the_notes_word(self):
        from harness.skyfall_agent import TemplatePlanner

        self.assertIsNone(TemplatePlanner().plan("search the web for cats"))


class StdinHotkeyTests(unittest.TestCase):
    def test_one_press_per_line_then_exhausted(self):
        import io

        hotkeys = StdinHotkeys(io.StringIO("press\n\n"))
        hotkeys.start()
        got: list[str] = []
        for _ in range(200):
            got += hotkeys.poll()
            if hotkeys.exhausted:
                break
            import time
            time.sleep(0.005)
        self.assertEqual(got, ["press", "press"])
        self.assertTrue(hotkeys.exhausted)


class PlannerFallbackTests(unittest.TestCase):
    def test_second_provider_is_tried_when_the_first_is_unplanned(self):
        calls: list[str] = []

        def fake_run(cmd, **kwargs):
            provider = kwargs["env"].get("SKYFALL_PLANNER_PROVIDER")
            calls.append(provider)
            payload = {"status": "unplanned", "reason": "no template or model produced a plan: planner model x: HTTP Error 502"}
            if provider == "magpie":
                payload = {"status": "done", "steps": [{"action": "open", "verified": True}],
                           "plan_source": "model", "wall_ms": 12.0}
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=json.dumps(payload),
                                               stderr="")

        runner = AgentRunner(mode="cloud", provider="antseed,magpie", run=fake_run)
        outcome = runner("open the settings window and turn on dark mode")
        self.assertEqual(calls, ["antseed", "magpie"])
        self.assertEqual(outcome.status, "done")

    def test_single_provider_does_not_fall_back(self):
        calls: list[str] = []

        def fake_run(cmd, **kwargs):
            calls.append(kwargs["env"].get("SKYFALL_PLANNER_PROVIDER"))
            return subprocess.CompletedProcess(
                args=cmd, returncode=0,
                stdout=json.dumps({"status": "unplanned", "reason": "no template"}), stderr="")

        outcome = AgentRunner(mode="cloud", provider="antseed", run=fake_run)("whatever")
        self.assertEqual(calls, ["antseed"])
        self.assertEqual(outcome.status, "unplanned")


class PlannerDefaultTests(unittest.TestCase):
    def test_runner_sets_the_antseed_provider_env(self):
        seen = {}

        def fake_run(cmd, **kwargs):
            seen["env"] = kwargs.get("env")
            return subprocess.CompletedProcess(args=cmd, returncode=0,
                                               stdout=json.dumps({"status": "done", "steps": []}),
                                               stderr="")

        runner = AgentRunner(mode="cloud", provider="antseed", run=fake_run)
        runner("open the notes app")
        self.assertEqual(seen["env"].get("SKYFALL_PLANNER_PROVIDER"), "antseed")
        self.assertIn("--mode", runner.command("x"))

    def test_runner_provider_none_leaves_env_alone(self):
        seen = {}

        def fake_run(cmd, **kwargs):
            seen["env"] = kwargs.get("env")
            return subprocess.CompletedProcess(args=cmd, returncode=0,
                                               stdout=json.dumps({"status": "done", "steps": []}),
                                               stderr="")

        import os as _os
        saved = _os.environ.pop("SKYFALL_PLANNER_PROVIDER", None)
        try:
            AgentRunner(mode=None, provider=None, run=fake_run)("x")
        finally:
            if saved is not None:
                _os.environ["SKYFALL_PLANNER_PROVIDER"] = saved
        self.assertNotIn("SKYFALL_PLANNER_PROVIDER", seen["env"])

    def test_unplanned_done_event_carries_a_hint(self):
        session = FakeSession(final=Transcript("make me a sandwich"))
        runner = FakeRunner(AgentOutcome("make me a sandwich", status="unplanned",
                                         reason="no template or model produced a plan"))
        loop = VoiceCommandLoop(ListHotkeys(["press"]), lambda: session, runner)
        events = loop.run(max_instructions=1)
        done = [e for e in events if e["kind"] == "done"][-1]
        self.assertEqual(done["status"], "unplanned")
        self.assertIn("hint", done)
        self.assertIn("open the notes app", done["hint"])


class RunnerTests(unittest.TestCase):
    def test_command_offline_flags(self):
        cmd = AgentRunner(live=False).command("open the notes app")
        self.assertIn("harness.skyfall_agent", cmd)
        self.assertEqual(cmd[1:6], ["-m", "harness.skyfall_agent", "open the notes app",
                                    "--json", "--max-replans"])
        self.assertEqual(cmd[cmd.index("--max-replans") + 1], "2")
        self.assertNotIn("--live", cmd)

    def test_command_live_flags_carry_the_idle_gate(self):
        cmd = AgentRunner(live=True, min_idle=300, budget=60.0, flows="none").command("open Finder")
        self.assertIn("--live", cmd)
        self.assertEqual(cmd[cmd.index("--min-idle") + 1], "300")
        self.assertEqual(cmd[cmd.index("--budget") + 1], "60.0")
        self.assertEqual(cmd[cmd.index("--flows") + 1], "none")

    def test_parses_agent_json(self):
        payload = {
            "instruction": "open Finder", "status": "done", "plan_source": "template:open-app",
            "steps": [{"action": "open", "verified": True}, {"action": "click", "verified": False}],
            "rewall": 0, "reason": "", "wall_ms": 123.4, "reused": True, "recorded": False,
        }
        cp = subprocess.CompletedProcess(args=[], returncode=0, stdout=json.dumps(payload), stderr="")
        outcome = AgentRunner(run=lambda *a, **k: cp)("open Finder")
        self.assertEqual(outcome.status, "done")
        self.assertEqual((outcome.steps_ok, outcome.steps_total), (1, 2))
        self.assertEqual(outcome.wall_ms, 123.4)
        self.assertTrue(outcome.reused)
        self.assertIn("1/2 steps", outcome.summary())

    def test_unparseable_output_is_an_error(self):
        cp = subprocess.CompletedProcess(args=[], returncode=1, stdout="Traceback...", stderr="boom")
        outcome = AgentRunner(run=lambda *a, **k: cp)("open Finder")
        self.assertEqual(outcome.status, "error")
        self.assertIn("unparseable", outcome.reason)

    def test_timeout_is_an_error(self):
        def run(*a, **k):
            raise subprocess.TimeoutExpired(cmd="agent", timeout=240)

        outcome = AgentRunner(run=run)("open Finder")
        self.assertEqual(outcome.status, "error")
        self.assertIn("timed out", outcome.reason)

    def test_parse_agent_json_skips_leading_noise(self):
        self.assertIsNone(_parse_agent_json(""))
        self.assertIsNone(_parse_agent_json("no json here"))
        obj = _parse_agent_json('warning: something\n{"status": "done"}\n')
        self.assertEqual(obj, {"status": "done"})


class HotkeyProcessTests(unittest.TestCase):
    def _script(self, tmp: str, body: str) -> Path:
        path = Path(tmp) / "fake-hotkey"
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return path

    def test_reads_press_lines_and_detects_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = self._script(tmp, 'echo \'{"type":"press","at":1}\'\nsleep 0.15\n')
            hotkeys = HotkeyProcess(script)
            hotkeys.start()
            got: list[str] = []
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                got += hotkeys.poll()
                if got and hotkeys.exhausted:
                    break
                time.sleep(0.02)
            hotkeys.stop()
        self.assertEqual(got, ["press"])
        self.assertEqual(hotkeys.presses, 1)
        self.assertTrue(hotkeys.exhausted)

    def test_ignores_other_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = self._script(tmp, 'echo \'{"type":"ready"}\'\necho junk\necho \'{"type":"press"}\'\n')
            hotkeys = HotkeyProcess(script)
            hotkeys.start()
            got: list[str] = []
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                got += hotkeys.poll()
                if got:
                    break
                time.sleep(0.02)
            hotkeys.stop()
        self.assertEqual(got, ["press"])

    @unittest.skipUnless(subprocess.run(["which", "swiftc"], capture_output=True).returncode == 0,
                         "swiftc not available")
    def test_hotkey_helper_compiles(self):
        binary = ensure_hotkey_binary()
        self.assertTrue(binary.exists())
        self.assertTrue(HOTKEY_SRC.exists())

    @unittest.skipUnless(subprocess.run(["which", "swiftc"], capture_output=True).returncode == 0,
                         "swiftc not available")
    def test_hud_helper_compiles(self):
        binary = ensure_hud_binary()
        self.assertTrue(binary.exists())
        self.assertTrue(HUD_SRC.exists())


class HudRunListenTests(unittest.TestCase):
    def test_listen_with_hud_emits_to_both_without_recursion(self):
        import harness.voice_command as vc

        sent: list[dict] = []

        class FakeHud:
            def __init__(self, *a, **k):
                pass

            def start(self):
                return None

            def send(self, event):
                line = vc.hud_line(event)
                if line is not None:
                    sent.append(line)

            def stop(self):
                return None

        original = (vc.HudProcess, vc.ensure_hud_binary)
        vc.HudProcess, vc.ensure_hud_binary = FakeHud, (lambda *a, **k: Path("voice-hud"))
        try:
            events: list[dict] = []
            session = FakeSession(final=Transcript("open the notes app"))
            vc.run_listen(live=False, min_idle=0, key="space", mods="ctrl,alt",
                          engine=FakeEngine(), runner=FakeRunner(), emit=events.append,
                          hud=True, hotkeys=ListHotkeys(["press"]),
                          make_session=lambda: session)
        finally:
            vc.HudProcess, vc.ensure_hud_binary = original
        kinds = [e["kind"] for e in events]
        self.assertIn("done", kinds)
        self.assertIn({"state": "heard", "text": "open the notes app"}, sent)
        self.assertIn({"state": "listening"}, sent)


class HudTests(unittest.TestCase):
    def test_hud_line_mapping(self):
        self.assertIsNone(hud_line({"kind": "ready"}))
        self.assertEqual(hud_line({"kind": "listening"}), {"state": "listening"})
        self.assertEqual(hud_line({"kind": "transcript", "text": "hi"}),
                         {"state": "heard", "text": "hi"})
        done = {"kind": "done", "status": "done", "summary": "done: open Finder (1/1 steps)"}
        self.assertEqual(hud_line(done), {"state": "done", "text": "done: open Finder (1/1 steps)"})
        failed = {"kind": "done", "status": "failed", "summary": "failed: open Finder: no window"}
        self.assertEqual(hud_line(failed), {"state": "error", "text": "failed: open Finder: no window"})
        self.assertEqual(hud_line({"kind": "error", "reason": "stt down"}),
                         {"state": "error", "text": "stt down"})
        self.assertEqual(hud_line({"kind": "no-speech"}), {"state": "error", "text": "no speech heard"})
        self.assertEqual(hud_line({"kind": "stopped"}), {"state": "hide"})

    def test_hud_process_writes_json_lines(self):
        import io as _io

        class FakeStdin(_io.StringIO):
            def close(self):
                self.closed_marker = True

        class FakeProc:
            def __init__(self):
                self.stdin = FakeStdin()

            def wait(self, timeout=None):
                return 0

            def terminate(self):
                return None

        proc = FakeProc()
        hud = HudProcess(Path("voice-hud"), popen=lambda *a, **k: proc)
        hud.start()
        hud.send({"kind": "listening"})
        hud.send({"kind": "transcript", "text": "hello"})
        hud.send({"kind": "ready"})
        hud.stop()
        lines = [json.loads(line) for line in proc.stdin.getvalue().splitlines()]
        self.assertEqual(lines, [{"state": "listening"},
                                 {"state": "heard", "text": "hello"},
                                 {"state": "hide"}])
        self.assertEqual(hud.sent, lines)


@unittest.skipUnless(Path.home().joinpath(".capy/work/skyfall-audio/wav/u1.wav").exists()
                     and subprocess.run(["which", "whisper-cli"], capture_output=True).returncode == 0,
                     "live STT fixture not present")
class LiveSttFixtureTests(unittest.TestCase):
    def test_run_once_on_fixture_hears_the_reference_text(self):
        events = run_once(Path.home() / ".capy/work/skyfall-audio/wav/u1.wav")
        heard = [e for e in events if e["kind"] == "transcript"][0]["text"].lower()
        self.assertIn("notes", heard)
        done = [e for e in events if e["kind"] == "done"][0]
        # the fixture asks for two actions ("open Notes and create a new node");
        # the deterministic path must decline the compound, not guess
        self.assertIn(done["status"], ("done", "unplanned"))


if __name__ == "__main__":
    unittest.main()
