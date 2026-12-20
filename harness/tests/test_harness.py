import unittest

from harness.elements import Element
from harness.loop import AgentLoop, guarded_click_from_model
from harness.planners import History, ScriptedPlanner, Step
from harness.target import accept_model_point, resolve
from harness.verify import verify

ELEMENTS = [
    Element("button", "Save", 800, 40, 90, 32, "ax"),
    Element("button", "Save as...", 900, 40, 110, 32, "ax"),
    Element("text", "Email", 200, 200, 60, 20, "ocr", 0.92),
    Element("button", "Delete", 500, 400, 80, 32, "ocr", 0.8),
]


class TargetTests(unittest.TestCase):
    def test_exact_label_beats_prefix(self):
        r = resolve("Save", ELEMENTS)
        self.assertTrue(r.ok)
        self.assertEqual(r.element.label, "Save")
        self.assertIn(r.why, ("exact", "prefix"))

    def test_ax_beats_ocr_on_equal_label(self):
        els = [Element("button", "Delete", 0, 0, 10, 10, "ocr"),
               Element("button", "Delete", 50, 50, 10, 10, "ax")]
        self.assertEqual(resolve("Delete", els).element.source, "ax")

    def test_no_match_below_threshold(self):
        self.assertFalse(resolve("Quantum flux capacitor", ELEMENTS).ok)

    def test_model_point_must_land_inside_a_known_box(self):
        self.assertIsNone(guarded_click_from_model(10, 10, ELEMENTS))
        hit = guarded_click_from_model(820, 50, ELEMENTS)
        self.assertIsNotNone(hit)
        self.assertEqual(hit.label, "Save")

    def test_smallest_containing_box_wins(self):
        els = [Element("panel", "Settings", 0, 0, 400, 400, "ax"),
               Element("button", "OK", 100, 100, 40, 20, "ax")]
        self.assertEqual(accept_model_point(110, 110, els).label, "OK")


class VerifyTests(unittest.TestCase):
    def test_same_shot_without_expected_text_is_unverified(self):
        self.assertFalse(verify("a.png", "a.png").changed)

    def test_expected_text_present_counts_as_change(self):
        v = verify("a.png", "a.png", expect_text="Saved", elements=[Element("text", "Saved", 1, 1, 9, 9, "ocr")])
        self.assertTrue(v.changed)


class LoopTests(unittest.TestCase):
    def run_loop(self, steps, elements=None, dry_run=True):
        els = elements or ELEMENTS
        log: list[str] = []

        def observe():
            log.append("observe")
            return els, "shot.png"

        planner = ScriptedPlanner(steps)
        return AgentLoop(observe, planner, dry_run=dry_run).run("task"), log

    def test_resolves_and_reports_dry_run(self):
        result, _ = self.run_loop([Step("Save"), Step("Email")])
        self.assertTrue(result.done)
        self.assertEqual(result.failures, 0)
        self.assertTrue(any("dry-run click" in line for line in result.log))

    def test_unresolved_target_is_counted_and_stops(self):
        result, _ = self.run_loop([Step("Nope"), Step("Nope")])
        self.assertGreaterEqual(result.failures, 2)
        self.assertTrue(any("no deterministic match" in line for line in result.log))

    def test_failure_budget_stops_the_loop(self):
        result, _ = self.run_loop([Step("Nope"), Step("Save"), Step("Nope"), Step("Nope")])
        self.assertTrue(any("escalation budget exhausted" in line or "stopping for a human" in line
                            for line in result.log))


if __name__ == "__main__":
    unittest.main()
