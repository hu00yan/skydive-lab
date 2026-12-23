"""Scoping is the fix for the 51-id ceiling, so its edges get tested too."""

from __future__ import annotations

import unittest

from harness.candidates import Candidates, on_screen, relevance, select, as_elements
from harness.pins import Node


def node(path, role, label, x, y, w=20, h=20):
    return Node(tuple(path), role, label, x, y, w, h, len(path))


TREE = [node((0,), "window", "doc", 100, 50, 1000, 400),
        node((1,), "text", "Recents", 280, 121, 113, 18),
        node((2,), "checkbox", "bold", 110, 90),
        node((3,), "checkbox", "italic", 140, 90),
        node((4,), "button", "Share", 1012, 62, 36, 52),
        node((5,), "text", "Offscreen", 300, 900)]


class Scopes(unittest.TestCase):
    def test_global_and_focus_differ_when_the_app_has_other_windows(self):
        wide = TREE + [node((9,), "button", "elsewhere", 0, 0)]
        self.assertEqual(len(select(TREE, wide, "global", "x")), len(wide))
        self.assertEqual(len(select(TREE, wide, "focus", "x")), len(TREE))

    def test_visible_clips_to_frame_and_screen(self):
        kept = on_screen(TREE, (100, 50, 1000, 400), (1440, 900))
        labels = {n.label for n in kept}
        self.assertIn("Share", labels)          # outside the frame, on screen
        self.assertNotIn("Offscreen", labels)   # off the display

    def test_relevance_puts_the_named_thing_first(self):
        # A bag of words, no stemming: "share" is in the label, "shares" is not,
        # and that limit is real -- it is why `relevance` is measured as a scope
        # rather than assumed to be the fix.
        ordered = relevance(TREE, "click the Share button")
        self.assertEqual(ordered[0].label, "Share")

    def test_relevance_does_not_stem(self):
        ordered = relevance(TREE, "click the button that shares the selected item")
        self.assertNotEqual(ordered[0].label, "Share")

    def test_truncation_reports_itself(self):
        cand = Candidates(TREE, "focus", "tree")
        self.assertEqual(len(cand.truncate(3)), 3)
        self.assertIn("truncated", cand.truncate(3).note)
        self.assertIs(cand.truncate(99), cand)

    def test_narrowed_puts_pruner_scores_first_and_keeps_everything(self):
        scores = {(3,): 5.0, (4,): 1.0}
        cand = select(TREE, TREE, "narrowed", "x", pruner_scores=scores)
        self.assertEqual(cand.nodes[0].path, (3,))
        self.assertEqual(cand.nodes[1].path, (4,))
        self.assertEqual(len(cand), len(TREE))

    def test_narrowed_with_no_scores_is_the_tree_unchanged(self):
        cand = select(TREE, TREE, "narrowed", "x", pruner_scores=None)
        self.assertEqual([n.path for n in cand.nodes], [n.path for n in TREE])
        self.assertIn("pruner scored nothing", cand.note)

    def test_unknown_scope_raises(self):
        with self.assertRaises(ValueError):
            select(TREE, TREE, "telepathy", "x")

    def test_nodes_become_elements_with_their_path(self):
        elements = as_elements(TREE[:2])
        self.assertEqual(elements[0].meta["path"], (0,))


class BlockScoring(unittest.TestCase):
    """`decide_blocks` compares margins, so it must be testable without a model."""

    def test_best_margin_across_blocks_wins(self):
        from harness.skyfall import SkyfallModel

        class Fake(SkyfallModel):
            def __init__(self):
                pass

            def _score(self, prefix, suffix, targets, kind):
                peak = next((line.split()[0] for line in prefix.splitlines()
                             if line.endswith('"peak"')), None)
                return [5.0 if t == peak else 0.0 for t in targets]

        from harness.elements import Element
        els = [Element("button", "peak" if i == 51 else f"b{i}", 0, 0, 10, 10, "ax")
               for i in range(60)]
        # the second block starts at index 51: the peak lives there, not in 1
        decision = Fake().decide_blocks("task", els)
        self.assertEqual(decision.index, 51)
        self.assertEqual(decision.calls, 2)
        self.assertGreater(decision.margin, 0)

    def test_a_block_full_of_nones_returns_none(self):
        from harness.elements import Element
        from harness.skyfall import SkyfallModel

        class Nothing(SkyfallModel):
            def __init__(self):
                pass

            def _score(self, prefix, suffix, targets, kind):
                return [0.0 if t != "none" else 1.0 for t in targets]

        els = [Element("button", f"b{i}", 0, 0, 10, 10, "ax") for i in range(5)]
        decision = Nothing().decide_blocks("task", els)
        self.assertIsNone(decision.index)
        self.assertEqual(decision.calls, 1)


if __name__ == "__main__":
    unittest.main()
