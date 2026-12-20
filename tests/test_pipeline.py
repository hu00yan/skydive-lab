"""Tests for the sampling, budgeting, and streaming-DSL core.

Run: python3 -m unittest discover -s tests -v
"""

import unittest

from agentpipeline.budget import TileBudgetScaler, pixels_for_tokens, tokens_for
from agentpipeline.dsl import Interpreter, StreamParser
from agentpipeline.frames import Frame, SyntheticScene
from agentpipeline.sampler import TileDiffSampler

SCRIPT = "begin s9\nact click 800 600\nact type hello\nready s9\n"


def static_frame(width=640, height=360, fill=200):
    return Frame(width, height, bytes([fill]) * (width * height * 3), 0)


class SamplerTests(unittest.TestCase):
    def test_first_frame_is_keyframe(self):
        s = TileDiffSampler(640, 360)
        report = s.observe(static_frame())
        self.assertTrue(report.keyframe)
        self.assertEqual(report.reason, "first frame")

    def test_identical_frames_are_idle(self):
        s = TileDiffSampler(640, 360)
        s.observe(static_frame())
        report = s.observe(static_frame())
        self.assertFalse(report.should_send)
        self.assertEqual(report.reason, "idle")
        self.assertEqual(report.changed_tiles, 0)

    def test_moving_content_is_detected_with_bbox(self):
        s = TileDiffSampler(640, 360)
        s.observe(static_frame())
        scene = SyntheticScene(width=640, height=360)
        scene.capture()
        frame = scene.capture()
        report = s.observe(frame)
        self.assertTrue(report.should_send)
        self.assertGreater(report.ratio, 0.0)
        x0, y0, x1, y1 = report.bbox
        self.assertLess(x0, x1)
        self.assertLess(y0, y1)

    def test_action_receipt_forces_keyframe(self):
        s = TileDiffSampler(640, 360)
        s.observe(static_frame())
        report = s.observe(static_frame(), action_receipt=True)
        self.assertTrue(report.keyframe)
        self.assertEqual(report.reason, "action receipt")

    def test_sub_tile_noise_is_ignored(self):
        s = TileDiffSampler(320, 320, threshold=12, min_ratio=0.02)
        s.observe(static_frame(320, 320, fill=200))
        frame = Frame(320, 320, bytes([202]) * (320 * 320 * 3), 0)
        self.assertFalse(s.observe(frame).should_send)


class BudgetTests(unittest.TestCase):
    def test_token_math_matches_32px_grid(self):
        self.assertEqual(tokens_for(2560, 1440), 80 * 45)
        w, h = pixels_for_tokens(768, 2560 / 1440)
        self.assertLessEqual(tokens_for(w, h), 800)

    def test_cruise_fits_budget_and_keeps_aspect(self):
        scaler = TileBudgetScaler(2560, 1440)
        plan = scaler.cruise()
        self.assertLessEqual(plan.tokens, scaler.cruise_tokens + 96)
        self.assertAlmostEqual(plan.width / plan.height, 2560 / 1440, delta=0.12)

    def test_inspect_is_larger_than_region_cruise(self):
        scaler = TileBudgetScaler(2560, 1440)
        region = (0, 0, 1600, 1200)
        cruise = scaler.cruise(region)
        inspect = scaler.inspect(region)
        self.assertGreater(inspect.tokens, cruise.tokens)
        self.assertLessEqual(inspect.tokens, scaler.hard_cap)


class DslTests(unittest.TestCase):
    def test_commands_stream_out_before_the_stream_ends(self):
        parser = StreamParser()
        first = parser.feed("begin s9\nact cli")
        self.assertEqual(first, [])
        second = parser.feed("ck 800 600\nact ty")
        self.assertEqual([c.verb for c in second], ["click"])
        self.assertEqual(second[0].args, ["800", "600"])
        rest = parser.feed("pe hello\nready s9\n")
        self.assertEqual([c.verb for c in rest], ["type", "ready"])

    def test_quoted_type_payload_stays_one_arg(self):
        parser = StreamParser()
        cmds = parser.feed('begin s1\nact type "hello world"\nready s1\n')
        self.assertEqual(cmds[0].args, ["hello world"])

    def test_unterminated_line_is_flushed_on_close(self):
        parser = StreamParser()
        parser.feed("begin s1\nact click 10 10")
        cmds = parser.close()
        self.assertEqual(cmds[0].verb, "click")

    def test_unknown_verb_is_recorded_not_raised(self):
        parser = StreamParser()
        parser.feed("begin s1\nact teleport 1 2\n")
        self.assertEqual(len(parser.errors), 1)
        self.assertEqual(parser.errors[0], "unknown verb 'teleport'")

    def test_stale_context_guards_against_old_frames(self):
        interp = Interpreter(stale_after_ms=0)
        interp.new_frame()
        parser = StreamParser()
        cmds = parser.feed(SCRIPT)
        outcomes = [interp.apply(c) for c in cmds]
        self.assertEqual(outcomes[:2], ["nack", "nack"])
        self.assertEqual(interp.nacks, 2)

    def test_click_pacing_coalesces_bursts(self):
        interp = Interpreter(min_click_gap_ms=1000)
        parser = StreamParser()
        cmds = parser.feed("begin s1\nact click 1 1\nact click 2 2\nready s1\n")
        outcomes = [interp.apply(c) for c in cmds]
        self.assertEqual(outcomes[0], "paced")
        self.assertEqual(outcomes[1], "coalesced")


if __name__ == "__main__":
    unittest.main()
