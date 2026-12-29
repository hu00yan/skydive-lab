"""The human-press log row: press -> speech end -> transcript -> first action."""

from __future__ import annotations

import unittest

from experiments.voice_human_check import summarize_events


class SummarizeEventsTests(unittest.TestCase):
    def test_row_from_press_and_events(self):
        pressed = [100.0]
        events = [
            {"kind": "listening", "at": 100.01},
            {"kind": "transcript", "at": 103.0, "text": "open the notes app",
             "stt_ms": 480.0, "latency_ms": 720.0},
            {"kind": "done", "at": 105.0, "elapsed_ms": 1200.0, "status": "done",
             "plan_source": "template:open-app", "summary": "done: open the notes app (1/1 steps)"},
        ]
        row = summarize_events(pressed, events, reference="open the notes app",
                               engine="groq-whisper", combo="ctrl+alt+space")
        self.assertTrue(row["pressed"])
        self.assertEqual(row["heard"], "open the notes app")
        self.assertEqual(row["speech_end_to_transcript_ms"], 720.0)
        self.assertEqual(row["press_to_speech_end_ms"], 2280.0)
        self.assertEqual(row["press_to_transcript_ms"], 3000.0)
        self.assertEqual(row["transcript_to_first_action_ms"], 1200.0)
        self.assertEqual(row["press_to_done_ms"], 5000.0)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["source"], "human")

    def test_row_without_a_press(self):
        row = summarize_events([], [], reference="x", engine="e", combo="c")
        self.assertFalse(row["pressed"])
        self.assertIsNone(row["status"])
        self.assertNotIn("press_to_done_ms", row)


if __name__ == "__main__":
    unittest.main()
