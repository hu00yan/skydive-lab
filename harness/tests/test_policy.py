"""The policy backend: order of authority, and that it never invents an element.

No model here: a fake stands in for the on-device policy so the contract can be
tested on a machine without the .litertlm bundle.
"""

from __future__ import annotations

import unittest

from harness.elements import Element
from harness.policy import Choice, Policy, evaluate, hybrid_choice, model_choice, pruner_choice
from harness.skyfall import Decision


def el(role: str, label: str, x: int, y: int, w: int, h: int) -> Element:
    return Element(role, label, x, y, w, h, "code")


class FakeModel:
    """Answers with a fixed index, or `none`, and counts how often it is asked."""

    def __init__(self, index: int | None = 0, p: float = 1.0):
        self.index = index
        self.p = p
        self.seen: list[list[str]] = []

    def decide(self, task: str, elements: list[Element]) -> Decision:
        self.seen.append([e.label for e in elements])
        return Decision(index=self.index, p=self.p, ms=1.0, scores=[])


TREE = [
    el("button", "Alpha button", 300, 240, 90, 40),
    el("button", "Beta button", 820, 520, 180, 64),
    el("text", "Inbox", 24, 18, 180, 20),
]


class PrunerChoice(unittest.TestCase):
    def test_geometry_is_answered_without_a_model(self):
        choice = pruner_choice("Click the smaller of the two buttons.", TREE)
        self.assertEqual(choice.by, "pruner")
        self.assertEqual(choice.element.label, "Alpha button")
        self.assertEqual(choice.calls, 0)

    def test_a_vocabulary_gap_is_a_refusal_not_a_guess(self):
        choice = pruner_choice("Click the button that goes back.", TREE)
        self.assertIsNone(choice.element)
        self.assertEqual(choice.by, "none")

    def test_assumed_confidence_is_declined_when_the_caller_insists_on_certain(self):
        tree = [el("button", "Submit", 10, 10, 100, 40), el("button", "Cancel", 200, 10, 100, 40)]
        strict = pruner_choice("Click the red Submit button.", tree, min_confidence="certain")
        loose = pruner_choice("Click the red Submit button.", tree, min_confidence="assumed")
        self.assertIsNone(strict.element)
        self.assertIsNotNone(loose.element)


class ModelChoice(unittest.TestCase):
    def test_none_is_a_real_answer(self):
        choice = model_choice(FakeModel(index=None, p=0.79), "Click the smaller button.", TREE)
        self.assertIsNone(choice.element)
        self.assertEqual(choice.calls, 1)
        self.assertIn("none", choice.detail)

    def test_min_p_can_reject_a_shaky_pick(self):
        choice = model_choice(FakeModel(index=0, p=0.41), "Click it.", TREE, min_p=0.8)
        self.assertIsNone(choice.element)

    def test_the_pick_is_one_of_the_elements_it_was_shown(self):
        choice = model_choice(FakeModel(index=1), "Click Beta.", TREE)
        self.assertIs(TREE[1], choice.element)


class Hybrid(unittest.TestCase):
    def test_geometry_wins_and_the_model_is_not_asked(self):
        model = FakeModel()
        choice = hybrid_choice(model, "Click the smaller of the two buttons.", TREE)
        self.assertEqual(choice.by, "pruner")
        self.assertEqual(model.seen, [])
        self.assertEqual(choice.calls, 0)

    def test_the_model_is_asked_only_after_a_refusal(self):
        model = FakeModel(index=1)
        choice = hybrid_choice(model, "Click the button that goes back.", TREE)
        self.assertEqual(choice.by, "model")
        self.assertEqual(model.seen, [[e.label for e in TREE]])

    def test_the_model_gets_the_pruned_pool_not_the_whole_tree(self):
        # Two same-size buttons: the pruner cannot pick one, but it does narrow
        # the pool, and the model should not be shown the Inbox label at all.
        tree = [el("button", "Alpha", 10, 10, 100, 40),
                el("button", "Beta", 200, 10, 100, 40),
                el("text", "Inbox", 24, 18, 180, 20)]
        model = FakeModel(index=0)
        hybrid_choice(model, "Click the button.", tree)
        self.assertTrue(model.seen)
        self.assertFalse(any("Inbox" in labels for labels in model.seen))

    def test_hybrid_never_returns_an_element_it_was_not_given(self):
        choice = hybrid_choice(FakeModel(index=2), "Click the button that goes back.", TREE)
        self.assertIn(choice.element, TREE)


class Wiring(unittest.TestCase):
    def test_a_model_mode_needs_a_model(self):
        with self.assertRaises(ValueError):
            Policy("model")
        with self.assertRaises(ValueError):
            Policy("pruner", None).__class__("nonsense")

    def test_choices_are_kept_for_the_summary(self):
        policy = Policy("hybrid", FakeModel(index=0))
        policy.choose("Click the smaller of the two buttons.", TREE)
        policy.choose("Click the button that goes back.", TREE)
        summary = policy.summary()
        self.assertEqual(summary["steps"], 2)
        self.assertEqual(summary["by_pruner"], 1)
        self.assertEqual(summary["by_model"], 1)
        self.assertEqual(summary["model_calls"], 1)

    def test_evaluate_zero_means_it_chose_the_truth_element(self):
        payload = evaluate(Policy("pruner"), "Click the smaller of the two buttons.", TREE, TREE[0])
        self.assertTrue(payload["correct"])
        self.assertEqual(payload["err_px"], 0.0)

    def test_evaluate_reports_the_distance_between_two_boxes(self):
        payload = evaluate(Policy("pruner"), "Click the smaller of the two buttons.", TREE, TREE[1])
        self.assertFalse(payload["correct"])
        self.assertGreater(payload["err_px"], 0.0)


if __name__ == "__main__":
    unittest.main()
