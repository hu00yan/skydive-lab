"""Unit tests for harness.vdisplay: no display is created, no grant used."""

import io
import json
import unittest

from harness import vdisplay
from harness.vdisplay import Host, Need, VirtualDisplay, VirtualDisplayError, choose_mode


class FakeProc:
    def __init__(self, lines):
        self.stdout = io.StringIO("\n".join(json.dumps(x) for x in lines) + "\n")
        self.stderr = io.StringIO("")
        self.terminated = False
        self.killed = False
        self.rc = None

    def poll(self):
        return self.rc

    def terminate(self):
        self.terminated = True
        self.rc = 0

    def kill(self):
        self.killed = True
        self.rc = -9

    def wait(self, timeout=None):
        return self.rc


def created(display_id=2, applied=True):
    return {"event": "created", "display_id": display_id, "apply_rc": 1 if applied else 0,
            "applied": applied,
            "width": 1440, "height": 900, "hidpi": True, "name": "Skydive-VD"}


def online(display_id=2, n=2):
    return {"event": "online", "display_id": display_id, "online_count": n}


class VirtualDisplayTests(unittest.TestCase):
    def test_context_manager_parses_created_and_online_then_terminates(self):
        proc = FakeProc([created(), online()])
        vd = VirtualDisplay(popen=lambda args: proc)
        with vd as info:
            self.assertEqual(info.display_id, 2)
            self.assertTrue(info.applied)
            self.assertTrue(info.online)
            self.assertEqual(info.online_count, 2)
            self.assertGreaterEqual(info.creation_ms, 0)
        self.assertTrue(proc.terminated)

    def test_apply_failure_is_reported_not_hidden(self):
        proc = FakeProc([created(applied=False)])
        vd = VirtualDisplay(popen=lambda args: proc)
        with vd as info:
            self.assertEqual(info.apply_rc, 0)
            self.assertFalse(info.applied)
            self.assertFalse(info.online)

    def test_error_line_raises(self):
        proc = FakeProc([{"event": "error", "message": "classes unavailable"}])
        vd = VirtualDisplay(popen=lambda args: proc)
        with self.assertRaises(VirtualDisplayError):
            with vd:
                pass
        self.assertTrue(proc.terminated)

    def test_hold_args_carry_geometry(self):
        vd = VirtualDisplay(width=1920, height=1080, hidpi=False, name="X")
        joined = " ".join(vd.args)
        for piece in ("--width 1920", "--height 1080", "--hidpi 0", "--name X"):
            self.assertIn(piece, joined)


class ChooseModeTests(unittest.TestCase):
    def test_ax_only_task_runs_in_background(self):
        mode, why = choose_mode(Need(ax_actions=True), Host())
        self.assertEqual(mode, "background")
        self.assertIn("AX", why)

    def test_pointer_task_prefers_virtual_display(self):
        mode, _ = choose_mode(Need(ax_actions=False, pointer=True), Host())
        self.assertEqual(mode, "virtual_display")

    def test_key_combo_task_prefers_virtual_display(self):
        mode, _ = choose_mode(Need(ax_actions=True, key_combos=True), Host())
        self.assertEqual(mode, "virtual_display")

    def test_falls_back_to_exclusive_when_no_virtual_head(self):
        mode, _ = choose_mode(Need(pointer=True), Host(vdisplay_ok=False))
        self.assertEqual(mode, "exclusive")

    def test_closed_gate_without_virtual_head_stays_background(self):
        mode, why = choose_mode(Need(pointer=True),
                                Host(vdisplay_ok=False, exclusive_allowed=False))
        self.assertEqual(mode, "background")
        self.assertIn("closed", why)

    def test_ax_only_task_does_not_pay_for_a_virtual_head(self):
        mode, _ = choose_mode(Need(ax_actions=True), Host(vdisplay_ok=True))
        self.assertEqual(mode, "background")

    def test_no_accessibility_trust_is_never_background(self):
        mode, _ = choose_mode(Need(ax_actions=True), Host(ax_trusted=False))
        self.assertEqual(mode, "exclusive")


if __name__ == "__main__":
    unittest.main()
