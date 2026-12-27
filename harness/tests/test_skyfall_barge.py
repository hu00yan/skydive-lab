"""Barge-in listener tests: matcher, chunked VAD lane, loop halt. No mic, no model."""

from __future__ import annotations

import array
import math
import tempfile
import time
import unittest
from pathlib import Path

from harness.skyfall_agent import SkyfallAgent
from harness.skyfall_barge import (KIND_BARGE, STOP_WORDS, BargeListener, barge_enabled,
                                   match_stop_words)
from harness.skyfall_loop import Change, FakeClock, ListSource, SkyfallLoop
from harness.skyfall_audio import (AudioError, EngineResult, WavCapture, pcm_to_wav_bytes)
from harness.tests.test_skyfall_audio import FakeEngine, pcm_silence, pcm_tone, write_wav

RATE = 16000


def wait_done(listener: BargeListener, timeout: float = 5.0) -> list[Change]:
    deadline = time.time() + timeout
    changes: list[Change] = []
    while time.time() < deadline:
        changes.extend(listener.poll())
        if listener.done:
            break
        time.sleep(0.005)
    listener.stop()
    changes.extend(listener.poll())
    return changes


class MatcherTests(unittest.TestCase):
    def test_english_words_match_as_whole_words_only(self):
        self.assertEqual(match_stop_words("Stop!"), ["stop"])
        self.assertEqual(match_stop_words("please wait a second"), ["wait"])
        self.assertEqual(match_stop_words("cancel the task"), ["cancel"])
        self.assertEqual(match_stop_words("stopwatch waiting cancellation stopped"),
                         [])

    def test_cjk_words_match_as_substrings(self):
        self.assertEqual(match_stop_words("等等"), ["等等"])
        self.assertEqual(match_stop_words("停一下"), ["停"])
        self.assertEqual(match_stop_words("不对不对"), ["不对"])
        self.assertEqual(match_stop_words("不對"), ["不對"])
        self.assertEqual(match_stop_words("好的"), [])

    def test_order_and_dedup(self):
        self.assertEqual(match_stop_words("wait stop wait cancel stop"),
                         ["wait", "stop", "cancel"])
        self.assertEqual(match_stop_words("stop，停"), ["stop", "停"])

    def test_empty_and_case(self):
        self.assertEqual(match_stop_words(""), [])
        self.assertEqual(match_stop_words(None), [])
        self.assertEqual(match_stop_words("STOP"), ["stop"])

    def test_flag_defaults_off(self):
        import os
        old = os.environ.pop("SKYFALL_BARGE", None)
        try:
            self.assertFalse(barge_enabled())
            os.environ["SKYFALL_BARGE"] = "1"
            self.assertTrue(barge_enabled())
        finally:
            if old is None:
                os.environ.pop("SKYFALL_BARGE", None)
            else:
                os.environ["SKYFALL_BARGE"] = old


class ListenerTests(unittest.TestCase):
    def run_listener(self, pcm: bytes, engine, **kwargs) -> tuple[list[Change], BargeListener]:
        with tempfile.TemporaryDirectory() as d:
            path = write_wav(Path(d) / "speech.wav", pcm)
            listener = BargeListener(
                engine=engine, capture_factory=lambda: WavCapture(path, realtime=False),
                blocking=True, **kwargs)
            listener.start()
            changes = wait_done(listener)
        return changes, listener

    def test_stop_word_fires_one_barge_event(self):
        engine = FakeEngine("stop")
        pcm = pcm_silence(150) + pcm_tone(900) + pcm_silence(500)
        changes, listener = self.run_listener(pcm, engine, threshold=1000.0, adaptive=False)
        barges = [c for c in changes if c.kind == KIND_BARGE]
        self.assertEqual(len(barges), 1)
        c = barges[0]
        self.assertEqual(c.source, "audio")
        self.assertEqual(c.detail["keyword"], "stop")
        self.assertEqual(c.detail["text"], "stop")
        self.assertTrue(listener.hit)
        self.assertEqual(listener.summary()["hits"], 1)
        self.assertGreaterEqual(listener.summary()["chunks"], 1)

    def test_ordinary_speech_does_not_fire(self):
        engine = FakeEngine("open the notes app")
        pcm = pcm_silence(150) + pcm_tone(1200) + pcm_silence(500)
        changes, listener = self.run_listener(pcm, engine, threshold=1000.0, adaptive=False)
        self.assertEqual([c for c in changes if c.kind == KIND_BARGE], [])
        self.assertFalse(listener.hit)
        self.assertGreater(listener.summary()["chunks"], 0)

    def test_silence_runs_no_stt_chunks(self):
        engine = FakeEngine("stop")
        pcm = pcm_silence(1500)
        changes, listener = self.run_listener(pcm, engine, threshold=1000.0, adaptive=False)
        self.assertEqual(engine.calls, [])
        self.assertEqual(listener.summary()["chunks"], 0)
        self.assertEqual([c for c in changes if c.kind == KIND_BARGE], [])

    def test_two_utterances_each_fire(self):
        engine = FakeEngine(fn=lambda p: "等等" if len(p) > 0 else "")
        pcm = (pcm_silence(150) + pcm_tone(500) + pcm_silence(500)
               + pcm_tone(500) + pcm_silence(500))
        changes, listener = self.run_listener(pcm, engine, threshold=1000.0, adaptive=False)
        barges = [c for c in changes if c.kind == KIND_BARGE]
        self.assertEqual(len(barges), 2)
        self.assertEqual(barges[0].detail["seq"], 1)
        self.assertEqual(barges[1].detail["seq"], 2)

    def test_reset_allows_a_new_hit_on_the_same_utterance_seq(self):
        engine = FakeEngine("wait")
        pcm = pcm_silence(150) + pcm_tone(700) + pcm_silence(500)
        changes, listener = self.run_listener(pcm, engine, threshold=1000.0, adaptive=False)
        self.assertEqual(len([c for c in changes if c.kind == KIND_BARGE]), 1)
        self.assertTrue(listener.hit)
        listener.reset()
        self.assertFalse(listener.hit)

    def test_waiting_does_not_fire(self):
        engine = FakeEngine("I am waiting for the bus")
        pcm = pcm_silence(150) + pcm_tone(900) + pcm_silence(500)
        changes, listener = self.run_listener(pcm, engine, threshold=1000.0, adaptive=False)
        self.assertEqual([c for c in changes if c.kind == KIND_BARGE], [])

    def test_chunk_window_is_capped(self):
        engine = FakeEngine("nothing")
        pcm = pcm_silence(150) + pcm_tone(2500) + pcm_silence(500)
        _, listener = self.run_listener(pcm, engine, threshold=1000.0, adaptive=False,
                                        window_ms=600.0)
        sizes = listener.summary()["chunk_audio_ms_p50"]
        self.assertLessEqual(sizes, 600.0 + 30.0)


class LoopHaltTests(unittest.TestCase):
    def rig(self, barge):
        from harness.elements import Element
        from harness.policy import Choice
        from harness.verify import Verdict

        el = Element("button", "Run", 10, 10, 80, 30, "code")
        tree = [el]
        acted: list[str] = []

        class Policy:
            def choose(self, query, elements):
                return Choice(element=el, by="pruner", ms=0.1)

        source = ListSource([])
        loop = SkyfallLoop("click run", source=source, observe=lambda: tree,
                           policy=Policy(), act=lambda a: acted.append(a.kind),
                           verify=lambda b, a, c: Verdict(True, "changed", 0.9),
                           barge=barge)
        return loop, source, acted

    def test_barge_event_halts_the_loop_instead_of_starting_an_attempt(self):
        loop, source, acted = self.rig(lambda c: c.kind == KIND_BARGE)
        source.emit(Change(1.0, "audio", KIND_BARGE, {"keyword": "stop"}))
        made = loop.run_once()
        self.assertTrue(loop.halted)
        self.assertEqual(acted, [])
        self.assertEqual(len(made), 1)
        self.assertEqual(made[0].outcome, "cancelled")
        self.assertTrue(made[0].barge_in)
        self.assertIn("barge-in: stop", made[0].reason)
        self.assertEqual(loop.run_once(), [])
        before = len(loop.records)
        loop.run(seconds=1.0)
        self.assertEqual(len(loop.records), before)

    def test_without_a_barge_predicate_nothing_changes(self):
        loop, source, acted = self.rig(None)
        source.emit(Change(1.0, "audio", KIND_BARGE, {"keyword": "stop"}))
        loop.run_once()
        self.assertFalse(loop.halted)
        self.assertEqual(acted, ["click"])

    def test_barge_during_decide_cancels_then_halts(self):
        from harness.elements import Element
        from harness.policy import Choice
        from harness.verify import Verdict

        el = Element("button", "Run", 10, 10, 80, 30, "code")
        acted: list[str] = []
        clock = FakeClock(0.0)
        source = ListSource([], clock=clock)

        class Policy:
            def choose(self, query, elements):
                clock.advance(0.2)
                source.emit(Change(clock.now(), "audio", KIND_BARGE, {"keyword": "等等"}))
                return Choice(element=el, by="pruner", ms=0.1)

        loop = SkyfallLoop("click run", source=source, observe=lambda: [el],
                           policy=Policy(), act=lambda a: acted.append(a.kind),
                           verify=lambda b, a, c: Verdict(True, "changed", 0.9),
                           clock=clock, barge=lambda c: c.kind == KIND_BARGE)
        source.emit(Change(0.0, "fake", "show"))
        loop.run_once()
        self.assertTrue(loop.halted)
        self.assertEqual(acted, [])
        self.assertTrue(any(r.barge_in and r.outcome == "cancelled" for r in loop.records))
        self.assertEqual(loop.records[-1].reason, "barge-in: 等等")


class AgentAbortTests(unittest.TestCase):
    def test_abort_between_steps_stops_the_task(self):
        from harness.elements import Element

        class Device:
            def __init__(self):
                self.acts = 0

            def observe(self):
                label = "New" if self.acts == 0 else "Done"
                return [Element("button", label, 10, 10, 80, 30, "code")]

            def act(self, action, element=None, text=""):
                self.acts += 1
                return {"ok": True}

            def activate(self, app):
                self.acts += 1
                return {"ok": True}

            def frontmost(self):
                return "Demo"

        class Planner:
            def plan(self, instruction, prefix=""):
                from harness.skyfall_agent import Plan, PlanStep
                return Plan(source="test", steps=[
                    PlanStep(action="click", target="New"),
                    PlanStep(action="click", target="New"),
                ])

            def replan(self, instruction, plan, index, failure):
                return None

        device = Device()
        calls = {"n": 0}

        def abort():
            calls["n"] += 1
            return calls["n"] > 1       # first step runs, then abort

        agent = SkyfallAgent(device, planner=Planner(), abort=abort)
        result = agent.run("click new twice")
        self.assertEqual(result.status, "cancelled")
        self.assertIn("barge-in", result.reason)
        self.assertEqual(len(result.steps), 1)


if __name__ == "__main__":
    unittest.main()
