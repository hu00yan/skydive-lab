import unittest

from harness.skyfall_notify import DEFAULT_NOTIFICATIONS, NotificationStream


def stream(**kw) -> NotificationStream:
    s = NotificationStream(1, **kw)
    s._t0 = 0.0
    return s


class BurstTests(unittest.TestCase):
    def test_close_callbacks_coalesce_into_one_change(self):
        s = stream(quiet_ms=5.0)
        for i, t in enumerate((1.0, 1.001, 1.002, 1.003)):
            s._ingest("AXValueChanged", now=t)
        self.assertEqual(len(s.changes), 0)
        change = s._close_if_quiet(1.01)
        self.assertIsNotNone(change)
        self.assertEqual(change.events, 4)
        self.assertEqual(change.stored, 4)
        self.assertAlmostEqual(change.span_ms, 3.0, places=3)
        self.assertEqual(change.names, {"AXValueChanged": 4})
        self.assertAlmostEqual(change.first, 1.0)

    def test_gap_above_quiet_opens_a_new_burst(self):
        s = stream(quiet_ms=5.0)
        s._ingest("AXValueChanged", now=1.0)
        s._ingest("AXWindowOpened", now=1.1)
        self.assertEqual(len(s.changes), 1)
        self.assertEqual(s.changes[0].events, 1)
        change = s._close_if_quiet(1.2)
        self.assertEqual(change.events, 1)
        self.assertEqual(list(change.names), ["AXWindowOpened"])

    def test_cap_drops_old_events_but_not_the_burst_count(self):
        s = stream(quiet_ms=5.0, cap=2)
        for i in range(5):
            s._ingest("AXValueChanged", now=1.0 + i * 0.0001)
        self.assertEqual(len(s.events), 2)
        self.assertEqual(s.dropped, 3)
        change = s._close_if_quiet(1.01)
        self.assertEqual(change.events, 5)
        self.assertEqual(change.stored, 2)
        self.assertEqual(s.raw, 5)

    def test_zero_cap_still_counts_the_burst(self):
        s = stream(quiet_ms=5.0, cap=0)
        for i in range(3):
            s._ingest("AXValueChanged", now=1.0 + i * 0.0001)
        self.assertEqual(len(s.events), 0)
        self.assertEqual(s.dropped, 3)
        change = s._close_if_quiet(1.01)
        self.assertEqual(change.events, 3)
        self.assertEqual(change.stored, 0)

    def test_on_change_fires_once_per_burst(self):
        seen = []
        s = stream(quiet_ms=5.0, on_change=seen.append)
        s._ingest("AXValueChanged", now=1.0)
        s._ingest("AXValueChanged", now=1.1)
        s._close_if_quiet(1.2)
        s._close_if_quiet(1.3)
        self.assertEqual(len(seen), 2)

    def test_default_notifications_cover_view_and_value_changes(self):
        self.assertIn("AXValueChanged", DEFAULT_NOTIFICATIONS)
        self.assertIn("AXLayoutChanged", DEFAULT_NOTIFICATIONS)
        self.assertIn("AXUIElementDestroyed", DEFAULT_NOTIFICATIONS)
        self.assertIn("AXSelectedChildrenChanged", DEFAULT_NOTIFICATIONS)

    def test_stats_shape(self):
        s = stream(quiet_ms=5.0, cap=8)
        s._ingest("AXValueChanged", now=1.0)
        s._ingest("AXValueChanged", now=1.001)
        s._close_if_quiet(1.01)
        st = s.stats()
        self.assertEqual(st["raw"], 2)
        self.assertEqual(st["bursts"], 1)
        self.assertEqual(st["max_burst"], 2)
        self.assertEqual(st["cap"], 8)


if __name__ == "__main__":
    unittest.main()
