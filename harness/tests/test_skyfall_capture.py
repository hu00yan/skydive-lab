"""Capture stream parsing tests against a fake helper (no ScreenCaptureKit)."""

from __future__ import annotations

import sys
import unittest

from harness.skyfall_capture import CaptureError, CaptureStream

READY = ('{"type":"ready","display_w":3024,"display_h":1964,"cols":95,"rows":62,'
         '"total_tiles":5890,"tile":32,"threshold":12,"fps":60,"min_ratio":0,'
         '"region":[0,0,3024,1964],"probe_rect":[160,290,960,640]}')
FRAME = ('{"type":"f","seq":1,"idle":false,"capture_ms":0.12,"diff_ms":0.6,'
         '"changed":0,"ratio":0.0}')
EVENT = ('{"type":"event","seq":2,"event":1,"t_wall":100.25,"changed_tiles":630,'
         '"total_tiles":5890,"ratio":0.107,"bbox":[160,288,1120,960],'
         '"capture_ms":0.2,"diff_ms":0.7,"since_pts_ms":3.5}')
STATS = ('{"type":"stats","frames":3,"events":1,"wall_s":1.0,"cpu_pct":4.2}')

HELPER = f"""
for line in {[READY, FRAME, EVENT, STATS]!r}:
    print(line, flush=True)
"""

ERROR_HELPER = """
import sys
print('{"type":"error","message":"no display"}', flush=True)
"""


def script_command(source: str) -> list[str]:
    return [sys.executable, "-c", source]


class CaptureStreamParsing(unittest.TestCase):
    def test_events_are_emitted_with_timestamp_and_bbox(self):
        with CaptureStream(command=script_command(HELPER)) as stream:
            events = list(stream.events())
            ready = stream.ready
            stats = stream.stats
        self.assertEqual(len(events), 1)
        ev = events[0]
        self.assertAlmostEqual(ev.t_wall, 100.25)
        self.assertEqual(ev.changed_tiles, 630)
        self.assertEqual(ev.total_tiles, 5890)
        self.assertEqual(ev.bbox, (160, 288, 1120, 960))
        self.assertAlmostEqual(ev.ratio, 0.107)
        self.assertAlmostEqual(ev.capture_ms, 0.2)
        self.assertAlmostEqual(ev.diff_ms, 0.7)
        self.assertEqual(ready["probe_rect"], [160, 290, 960, 640])
        self.assertEqual(stats["events"], 1)
        self.assertAlmostEqual(stats["cpu_pct"], 4.2)

    def test_helper_error_raises(self):
        with self.assertRaises(CaptureError) as ctx:
            with CaptureStream(command=script_command(ERROR_HELPER)) as stream:
                list(stream.messages())
        self.assertIn("no display", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
