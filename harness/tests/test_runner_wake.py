"""The live-eval runner's post-sleep wake guard, without touching a display."""

import importlib.util
import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]


def load_runner():
    path = ROOT / "results" / "skyfall-live-eval" / "run_live_eval.py"
    spec = importlib.util.spec_from_file_location("skyfall_run_live_eval", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def tick_clock(step: float = 0.1):
    now = [0.0]

    def tick() -> float:
        now[0] += step
        return now[0]

    return tick


class WakeDisplayTests(unittest.TestCase):
    def setUp(self):
        self.runner = load_runner()

    def test_waits_until_a_tree_read_succeeds(self):
        with mock.patch.object(self.runner.subprocess, "run") as run, \
                mock.patch.object(self.runner, "session_readable",
                                  side_effect=[False, False, True]) as read, \
                mock.patch.object(self.runner.time, "sleep"), \
                mock.patch.object(self.runner.time, "time", side_effect=tick_clock()):
            self.assertTrue(self.runner.wake_display(timeout=5.0))
        self.assertEqual(read.call_count, 3)
        self.assertEqual(run.call_args[0][0], ["caffeinate", "-u", "-t", "1"])

    def test_gives_up_after_the_bounded_wait(self):
        with mock.patch.object(self.runner.subprocess, "run"), \
                mock.patch.object(self.runner, "session_readable", return_value=False) as read, \
                mock.patch.object(self.runner.time, "sleep"), \
                mock.patch.object(self.runner.time, "time", side_effect=tick_clock()):
            self.assertFalse(self.runner.wake_display(timeout=0.5))
        self.assertGreaterEqual(read.call_count, 2)
        self.assertLessEqual(read.call_count, 7)

    def test_an_unreadable_session_stops_the_pass_before_the_first_task(self):
        main = self.runner.main
        with mock.patch.object(self.runner, "wake_display", return_value=False) as wake, \
                mock.patch.object(self.runner, "prepare_start_state") as prepare, \
                mock.patch.object(self.runner, "frontmost") as front:
            rc = main()
        self.assertEqual(rc, 2)
        wake.assert_called_once()
        prepare.assert_not_called()
        front.assert_not_called()

    def test_session_readable_needs_a_real_ax_read(self):
        front_pid = mock.Mock(return_value=None)
        with mock.patch("harness.driver_macos.CtypesAX") as ax_cls:
            ax_cls.return_value.front_pid = front_pid
            self.assertFalse(self.runner.session_readable())
        ax_cls.return_value.front_pid = mock.Mock(return_value=42)
        ax_cls.return_value.app = mock.Mock(return_value="element")
        ax_cls.return_value.attr = mock.Mock(return_value="TextEdit")
        self.assertTrue(self.runner.session_readable())


if __name__ == "__main__":
    unittest.main()
