"""Headless tests for the Skyfall policy seam: no model, no venv, no GUI.

The runtime is imported lazily inside `SkyfallModel`, so everything that is
ours — the prompt strings, the id alphabet, the softmax, the reply parser —
can be pinned here without the 3.2 GB bundle.
"""

from __future__ import annotations

import math
import unittest

from harness.elements import Element
from harness.skyfall import (ROUTE_LETTERS, ROUTE_ORDER, SkyfallPolicy, _step_from_reply,
                             model_ids, prefix_lines, prefix_text, route_prompt,
                             router_prefix_text, router_summary, softmax_best, suffix_text)


class IdAlphabet(unittest.TestCase):
    def test_51_ids_letters_without_n(self):
        ids = model_ids()
        self.assertEqual(len(ids), 51)
        self.assertEqual(ids[0], "A")
        self.assertIn("a", ids)
        self.assertNotIn("n", ids)
        self.assertEqual(len(set(ids)), 51)

    def test_prompt_rows_follow_their_format(self):
        rows = prefix_lines([("A", "button", "Save"), ("B", "field", "Search")])
        self.assertEqual(rows, 'A button "Save"\nB field "Search"')
        self.assertTrue(prefix_text(rows).endswith("<|turn>user\n"))
        self.assertTrue(prefix_text(rows).startswith("<|turn>system\n"))
        self.assertEqual(suffix_text("Click Save"), "Click Save<turn|>\n<|turn>model\n")


class Softmax(unittest.TestCase):
    def test_best_is_argmax_and_probabilities_sum_to_one(self):
        best, p = softmax_best([-1.0, -0.5, -3.0])
        self.assertEqual(best, 1)
        self.assertAlmostEqual(p, math.exp(-0.5) / (math.exp(-1.0) + math.exp(-0.5) + math.exp(-3.0)))

    def test_zero_scores_are_uniform(self):
        _, p = softmax_best([0.0] * 4)
        self.assertAlmostEqual(p, 0.25)


class Router(unittest.TestCase):
    def test_eight_routes_and_letters(self):
        self.assertEqual(len(ROUTE_ORDER), 8)
        self.assertEqual(len(ROUTE_LETTERS), 8)
        text = router_prefix_text("Safari", 'button "Save"; field "Search"', True)
        self.assertIn("Frontmost app: Safari", text)
        self.assertIn("A = click", text)
        self.assertIn("H = ask", text)

    def test_summary_is_bounded(self):
        elements = [Element("button", "x" * 90, 0, 0, 10, 10, "ax") for _ in range(80)]
        summary = router_summary(elements)
        self.assertLessEqual(len(summary.split("; ")), 48)
        self.assertLessEqual(len(summary), 1400 + 60 * 2)

    def test_route_prompt_names_the_argument(self):
        self.assertIn("press <keys>", route_prompt("press", "reload", ""))
        self.assertIn("type <text>", route_prompt("type", "type hi", ""))


class ReplyParsing(unittest.TestCase):
    def test_type_text(self):
        step = _step_from_reply("type", 'type "skydive"', "Type 'skydive' into the field")
        self.assertEqual((step.action, step.text), ("type", "skydive"))

    def test_press_keys(self):
        step = _step_from_reply("press", "press cmd+t", "new tab")
        self.assertEqual((step.action, step.text), ("key", "cmd+t"))

    def test_unknown_and_empty(self):
        self.assertIsNone(_step_from_reply("type", "", "x"))
        self.assertIsNone(_step_from_reply("answer", "Paris", "capital?"))


class PolicyContract(unittest.TestCase):
    """The planner contract: only labels, never coordinates."""

    class Stub:
        def __init__(self, index):
            self.index = index
            self.calls = 0

        def decide(self, task, elements, shortlist=None):
            self.calls += 1

            class D:
                pass

            d = D()
            d.index = self.index
            d.p = 0.9
            d.ms = 1.0
            return d

        def route(self, task, elements, app_name=None):
            return "click", 0.95, 1.0

    def test_choose_returns_a_candidate_and_none_means_none(self):
        candidates = [Element("button", "Save", 0, 0, 10, 10, "ax")]
        stub = self.Stub(0)
        policy = SkyfallPolicy(stub, elements=candidates)
        self.assertIs(policy.choose("Save", candidates), candidates[0])
        stub.index = None
        self.assertIsNone(SkyfallPolicy(stub, elements=candidates).choose("Save", candidates))

    def test_click_step_carries_the_label_not_the_centre(self):
        candidates = [Element("button", "File menu", 20, 20, 70, 24, "ax")]
        stub = self.Stub(0)
        policy = SkyfallPolicy(stub, elements=candidates)
        step = policy.next_step("Open the File menu", history=None)
        self.assertEqual(step.target, "File menu")
        self.assertEqual(step.action, "click")


if __name__ == "__main__":
    unittest.main()
