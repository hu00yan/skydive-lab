"""Tests for the relational pruner: the text says which, the tree decides.

Every case here is a sentence a person would actually type at a desktop, plus
the tree that sentence has to be resolved against. The cases the pruner must
*refuse* are in here with equal weight: an ambiguous instruction resolved to
something is a wrong click with a good story attached.
"""

import unittest

from harness.elements import Element
from harness.loop import AgentLoop
from harness.planners import History, ScriptedPlanner, Step
from harness.prune import explain, parse, rank, resolve_instruction

RED = {"fill": "#e5484d"}


def red(role, x, y, w, h, label=""):
    return Element(role, label, x, y, w, h, "scene", meta=dict(RED))


# scene_d from experiments/make_frames.sh: 98x96 next to 150x50, so "smaller"
# by area is the wide short one -- the case that started all of this.
TWO_RED = [red("button", 198, 200, 98, 96), red("button", 898, 598, 150, 50),
           Element("separator", "", 120, 383, 760, 14, "scene")]
# The same question with an answer: smaller in width, height and area at once.
DECIDABLE = [red("button", 300, 240, 90, 40), red("button", 820, 520, 180, 64)]
ROW = [red("button", 400, 300, 120, 40, "Approve"), red("button", 560, 300, 120, 40, "Reject"),
       red("button", 720, 300, 120, 40, "Delete")]
DIALOG = [Element("button", "Save", 800, 40, 90, 32, "ax"),
          Element("button", "Cancel", 900, 40, 110, 32, "ax"),
          Element("button", "Delete", 1020, 40, 60, 32, "ax"),
          Element("field", "Search", 120, 40, 300, 28, "ax")]
# Asymmetric both ways: uneven spacing so "second from the right" and
# "second from the left" cannot both land on the same middle element.
ROW4 = [Element("button", "A", 100, 300, 80, 40, "ax"),
        Element("button", "B", 230, 300, 80, 40, "ax"),
        Element("button", "C", 420, 300, 80, 40, "ax"),
        Element("button", "D", 700, 300, 80, 40, "ax")]
COLUMN = [Element("button", "A", 300, 100, 80, 40, "ax"),
          Element("button", "B", 300, 200, 80, 40, "ax"),
          Element("button", "C", 300, 340, 80, 40, "ax"),
          Element("button", "D", 300, 520, 80, 40, "ax")]
TOOLBAR = [Element("button", "OK", 100, 100, 50, 24, "ax"),
           Element("button", "Save and close", 160, 100, 140, 24, "ax"),
           Element("button", "Cancel", 310, 100, 90, 24, "ax"),
           Element("button", "Apply", 410, 100, 150, 24, "ax")]


class ComparativeTests(unittest.TestCase):
    def test_smaller_of_two_is_the_one_smaller_in_every_dimension(self):
        self.assertEqual(resolve_instruction("Click the smaller of the two red buttons.", DECIDABLE),
                         DECIDABLE[0])
        self.assertEqual(rank("Click the smaller of the two red buttons.", DECIDABLE).confidence,
                         "certain")

    def test_larger_of_two(self):
        self.assertEqual(resolve_instruction("Click the larger red button.", DECIDABLE),
                         DECIDABLE[1])

    def test_positional_comparatives(self):
        self.assertIs(resolve_instruction("Click the left red button.", DECIDABLE), DECIDABLE[0])
        self.assertIs(resolve_instruction("Click the right red button.", DECIDABLE), DECIDABLE[1])
        self.assertIs(resolve_instruction("Click the top red button.", DECIDABLE), DECIDABLE[0])
        self.assertIs(resolve_instruction("Click the bottom red button.", DECIDABLE), DECIDABLE[1])
        self.assertIs(resolve_instruction("Click the left-most button.", ROW), ROW[0])

    def test_nearest_uses_the_pointer(self):
        self.assertIs(resolve_instruction("Click the button nearest the cursor.", TWO_RED,
                                          pointer=(900, 600)), TWO_RED[1])
        self.assertIs(resolve_instruction("Click the button nearest the cursor.", TWO_RED,
                                          pointer=(150, 150)), TWO_RED[0])

    def test_nearest_without_a_reference_point_is_refused(self):
        pruned = rank("Click the red button nearest the cursor.", TWO_RED)
        self.assertFalse(pruned.resolved)
        self.assertIn("nearest to what", pruned.reason)

    def test_nearest_to_a_named_element(self):
        self.assertIs(resolve_instruction("Click the button nearest the Search field.", DIALOG),
                      DIALOG[0])

    def test_nearest_to_another_relation(self):
        self.assertIs(resolve_instruction("Click the red button nearest the big one.", DECIDABLE),
                      DECIDABLE[1])


class SuperlativeTests(unittest.TestCase):
    def test_smallest_and_widest(self):
        self.assertIs(resolve_instruction("Click the smallest button.", DIALOG), DIALOG[2])
        self.assertIs(resolve_instruction("Click the widest button.", TOOLBAR), TOOLBAR[3])

    def test_longest_label_is_not_the_widest_button(self):
        self.assertIs(resolve_instruction("Click the button with the longest label.", TOOLBAR),
                      TOOLBAR[1])

    def test_smallest_button_does_not_include_a_menubutton(self):
        # TextEdit's rich.rtf toolbar: `document actions` is a menubutton
        # (12x18, 216 px^2) and really is smaller than the `font size` button
        # (19x13, 247 px^2). Matching "button" as a substring of "menubutton"
        # put it in the pool; the role word names the role, not a syllable.
        mixed = [Element("button", "font size", 498, 83, 19, 13, "ax"),
                 Element("button", "text color", 249, 79, 22, 22, "ax"),
                 Element("menubutton", "document actions", 301, 47, 12, 18, "ax")]
        pruned = rank("Click the smallest button.", mixed)
        self.assertTrue(pruned.resolved)
        self.assertEqual(pruned.target.label, "font size")
        self.assertEqual(pruned.confidence, "certain")

    def test_shared_attribute_tie_is_refused(self):
        twin = [red("button", 100, 100, 50, 50), red("button", 300, 300, 50, 50)]
        pruned = rank("Click the smaller red button.", twin)
        self.assertFalse(pruned.resolved)
        self.assertIn("tie", pruned.reason)


class NegationTests(unittest.TestCase):
    def test_exclusion_by_label(self):
        pair = [Element("button", "Save", 800, 40, 90, 32, "ax"),
                Element("button", "Cancel", 900, 40, 90, 32, "ax")]
        self.assertIs(resolve_instruction("Click the button that is not Cancel.", pair), pair[0])

    def test_exclusion_by_relation(self):
        pruned = rank("Click the red button that is not the smaller one.", DECIDABLE)
        self.assertIs(pruned.target, DECIDABLE[1])

    def test_exclusion_that_leaves_two_is_refused(self):
        pruned = rank("Click any button except Approve.", ROW)
        self.assertFalse(pruned.resolved)
        self.assertIn("does not say which", pruned.reason)

    def test_unverifiable_exclusion_is_refused_not_ignored(self):
        # No colour anywhere in the tree, so "not the red one" cannot be checked.
        # Dropping it would silently click the button the person ruled out.
        pair = [Element("button", "Save", 800, 40, 90, 32, "ax"),
                Element("button", "Cancel", 900, 40, 90, 32, "ax")]
        pruned = rank("Click the button that is not the red one.", pair)
        self.assertFalse(pruned.resolved)
        self.assertIn("cannot verify the exclusion", pruned.reason)


class CountingTests(unittest.TestCase):
    def test_ordinals_in_reading_order(self):
        self.assertIs(resolve_instruction("Click the third button.", ROW), ROW[2])
        self.assertIs(resolve_instruction("Click the first button.", ROW), ROW[0])
        self.assertIs(resolve_instruction("Click the last button.", ROW), ROW[2])

    def test_ordinal_on_a_named_axis(self):
        self.assertIs(resolve_instruction("Click the second button from the left.", ROW), ROW[1])
        self.assertIs(resolve_instruction("Click the second button from the left.", ROW4),
                      ROW4[1])
        self.assertIs(resolve_instruction("Click the second button from the right.", ROW4),
                      ROW4[2])

    def test_second_from_the_right_te_textedit_geometry(self):
        # rich.rtf: eight checkboxes in two groups; second from the right is
        # align right (x=574), not italic (x=181).
        boxes = [Element("checkbox", label, x, 81, 24, 20, "ax") for label, x in (
            ("bold", 160), ("italic", 181), ("underline", 203), ("strikethrough", 225),
            ("align left", 525), ("align center", 550), ("align right", 574),
            ("fully justify", 599))]
        self.assertIs(resolve_instruction("Click the second checkbox from the right.",
                                          boxes), boxes[6])

    def test_second_from_the_bottom_and_lowest(self):
        self.assertIs(resolve_instruction("Click the second button from the bottom.", COLUMN),
                      COLUMN[2])
        self.assertIs(resolve_instruction("Click the lowest button.", COLUMN), COLUMN[3])
        self.assertIs(resolve_instruction("Click the bottommost button.", COLUMN), COLUMN[3])
        self.assertIs(resolve_instruction("Click the highest button.", COLUMN), COLUMN[0])

    def test_last_from_the_right_is_the_leftmost(self):
        self.assertIs(resolve_instruction("Click the last button from the right.", ROW4),
                      ROW4[0])
        self.assertIs(resolve_instruction("Click the last button.", ROW4), ROW4[3])

    def test_rightmost_is_the_rightmost(self):
        self.assertIs(resolve_instruction("Click the rightmost button.", ROW4), ROW4[3])
        self.assertIs(resolve_instruction("Click the rightmost button.", ROW), ROW[2])

    def test_unknown_direction_is_refused(self):
        pruned = rank("Click the second button from the middle.", ROW4)
        self.assertFalse(pruned.resolved)
        self.assertEqual(pruned.confidence, "none")

    def test_ordinal_out_of_range_is_refused(self):
        pruned = rank("Click the fifth button.", ROW)
        self.assertFalse(pruned.resolved)
        self.assertIn("number 5 of 3", pruned.reason)

    def test_ordinal_over_a_superlative(self):
        form = [Element("field", "Name", 100, 200, 240, 28, "ax"),
                Element("field", "Email", 100, 240, 200, 28, "ax"),
                Element("field", "Phone", 100, 280, 260, 28, "ax")]
        self.assertIs(resolve_instruction("Click the second smallest field.", form), form[0])


class ColourTests(unittest.TestCase):
    def test_colour_separates_two_buttons(self):
        tree = [red("button", 100, 100, 100, 40, "Go"),
                Element("button", "Stop", 300, 100, 100, 40, "scene",
                        meta={"fill": "#2563eb"})]
        self.assertIs(resolve_instruction("Click the red button.", tree), tree[0])
        self.assertIs(resolve_instruction("Click the blue button.", tree), tree[1])

    def test_hex_is_matched_to_the_nearest_name(self):
        tree = [Element("button", "", 0, 0, 10, 10, "scene", meta={"fill": "#e5484d"})]
        self.assertIs(resolve_instruction("Click the red button.", tree), tree[0])

    def test_colour_the_tree_cannot_report_is_dropped_and_declared(self):
        bare = [Element("button", "", 300, 240, 90, 40, "ax"),
                Element("button", "", 820, 520, 180, 64, "ax")]
        pruned = rank("Click the smaller of the two red buttons.", bare)
        self.assertIs(pruned.target, bare[0])
        self.assertEqual(pruned.confidence, "assumed")
        self.assertTrue(any("not in the tree" in note for note in pruned.query.notes))


class AmbiguityTests(unittest.TestCase):
    def test_two_candidates_and_no_relation_is_refused(self):
        pruned = rank("Click the red button.", DECIDABLE)
        self.assertFalse(pruned.resolved)
        self.assertIn("does not say which", pruned.reason)
        self.assertEqual(pruned.confidence, "none")

    def test_one_candidate_needs_no_relation(self):
        single = [red("button", 1032, 92, 148, 48),
                  Element("separator", "", 120, 300, 920, 18, "scene")]
        pruned = rank("Click the red button.", single)
        self.assertTrue(pruned.resolved)
        self.assertEqual(pruned.confidence, "certain")

    def test_area_and_width_disagreeing_is_declared(self):
        # scene_d exactly: area says the 150x50 is smaller, width says the
        # 98x96 one is. The pruner still answers, but it says why you might not
        # want to believe it.
        pruned = rank("Click the smaller of the two red buttons.", TWO_RED)
        self.assertEqual(pruned.target, TWO_RED[1])
        self.assertEqual(pruned.confidence, "assumed")
        self.assertTrue(any("two readings" in note for note in pruned.query.notes))

    def test_missing_label_match_is_refused_with_the_pool(self):
        pruned = rank("Click the blue button.", DECIDABLE)
        self.assertFalse(pruned.resolved)
        self.assertIn("no button matches", pruned.reason)

    def test_empty_tree(self):
        pruned = rank("Click the smaller button.", [])
        self.assertFalse(pruned.resolved)
        self.assertEqual(pruned.reason, "the tree is empty")


class ShapeTests(unittest.TestCase):
    def test_candidates_are_ordered_and_scored(self):
        pruned = rank("Click the smaller of the two red buttons.", DECIDABLE)
        scores = [c.score for c in pruned.candidates]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(pruned.candidates[0].element, pruned.target)
        self.assertGreaterEqual(scores[0], 60.0)

    def test_query_round_trip(self):
        q = parse("Click the second smallest red button from the top.")
        self.assertEqual(q.extreme, ("area", -1))
        self.assertEqual(q.ordinal, 2)
        self.assertEqual(q.axis, "y")
        self.assertEqual(q.role, "button")
        self.assertEqual(q.colors, ("red",))

    def test_explain_says_what_happened(self):
        self.assertIn("certain", explain(rank("Click the left red button.", DECIDABLE)))
        self.assertIn("unresolved", explain(rank("Click the red button.", DECIDABLE)))


POPUPS = [Element("popup", "typeface", 299, 79, 82, 22, "ax"),
          Element("popup", "style", 384, 79, 82, 22, "ax"),
          Element("popup", "line spacing", 676, 79, 53, 22, "ax")]

FILES = [Element("image", "clock", 253, 125, 22, 11, "ax"),
         Element("image", "alpha.txt", 461, 128, 64, 64, "ax",
                 meta={"actions": ["AXOpen", "AXShowMenu"]}),
         Element("image", "bravo.txt", 573, 128, 64, 64, "ax",
                 meta={"actions": ["AXOpen", "AXShowMenu"]}),
         Element("image", "charlie.txt", 685, 128, 64, 64, "ax",
                 meta={"actions": ["AXOpen", "AXShowMenu"]})]


class VocabularyTests(unittest.TestCase):
    def test_smallest_popup_is_a_popup(self):
        pruned = rank("Click the smallest popup.", POPUPS)
        self.assertTrue(pruned.resolved)
        self.assertEqual(pruned.confidence, "certain")
        self.assertEqual(pruned.target.label, "line spacing")

    def test_tied_popups_are_refused(self):
        pruned = rank("Click the largest popup.", POPUPS)
        self.assertFalse(pruned.resolved)
        self.assertIn("tie", pruned.reason)

    def test_second_file_counts_openable_images_only(self):
        pruned = rank("Click the second file from the left.", FILES)
        self.assertTrue(pruned.resolved)
        self.assertEqual(pruned.target.label, "bravo.txt")

    def test_file_query_refuses_when_nothing_is_openable(self):
        sidebar = [e for e in FILES if e.label == "clock"]
        pruned = rank("Click the second file from the left.", sidebar)
        self.assertFalse(pruned.resolved)
        self.assertIn("no element has role 'file'", pruned.reason)


class LoopIntegrationTests(unittest.TestCase):
    """The flag is the only difference between the two arms."""

    def run_loop(self, steps, prune=False, planner=None):
        planner = planner or ScriptedPlanner(steps)

        def observe():
            return DECIDABLE, "shot.png"

        loop = AgentLoop(observe, planner, dry_run=True, prune=prune)
        return loop.run("task")

    def test_flag_off_keeps_the_old_path(self):
        class Wrong:
            """A planner that picks the first label, like a model that did not compare."""

            def next_step(self, task, history):
                return Step("Click the smaller of the two red buttons.", action="click")

            def choose(self, query, candidates):
                return candidates[0]

        result = self.run_loop([], planner=Wrong())
        self.assertTrue(any("planner choice" in line for line in result.log))

    def test_gate_takes_the_decision_from_the_tree_and_does_not_ask(self):
        class Asked:
            def __init__(self):
                self.calls = 0

            def next_step(self, task, history):
                if history.steps:
                    return None
                return Step("Click the smaller of the two red buttons.", action="click")

            def choose(self, query, candidates):
                self.calls += 1
                return candidates[0]

        planner = Asked()
        result = self.run_loop([], prune=True, planner=planner)
        self.assertEqual(planner.calls, 0)
        self.assertTrue(any("pruner certain" in line for line in result.log))

    def test_gate_falls_back_when_the_pruner_cannot_decide(self):
        class Asked:
            def __init__(self):
                self.calls = 0

            def next_step(self, task, history):
                if history.steps:
                    return None
                return Step("Click the red button.", action="click")

            def choose(self, query, candidates):
                self.calls += 1
                return candidates[0]

        planner = Asked()
        result = self.run_loop([], prune=True, planner=planner)
        self.assertEqual(planner.calls, 1)
        self.assertTrue(any("asking the planner" in line for line in result.log))


class VocabularyExtensionTests(unittest.TestCase):
    """The 2026-12-25 pre-registered extensions: vocabulary, not semantics."""

    TEXTEDIT = [Element("window", "rich.rtf", 0, 0, 800, 600, "ax"),
                Element("editor", "hello", 50, 50, 700, 400, "ax"),
                Element("button", "text color", 300, 20, 100, 28, "ax"),
                Element("button", "text background color", 410, 20, 160, 28, "ax"),
                Element("checkbox", "align left", 100, 20, 20, 20, "ax"),
                Element("checkbox", "align center", 160, 20, 20, 20, "ax"),
                Element("checkbox", "align right", 220, 20, 20, 20, "ax"),
                Element("checkbox", "fully justify", 280, 20, 20, 20, "ax")]
    FINDER = [Element("menubutton", "Group", 500, 10, 60, 24, "ax"),
              Element("button", "back", 10, 10, 30, 24, "ax"),
              Element("button", "forward", 45, 10, 30, 24, "ax"),
              Element("button", "Share", 80, 10, 50, 24, "ax"),
              Element("radio", "list view", 60, 700, 24, 24, "ax"),
              Element("radio", "column view", 120, 700, 24, 24, "ax"),
              Element("radio", "gallery view", 180, 700, 24, 24, "ax"),
              Element("text", "Google Drive", 40, 200, 100, 20, "ax"),
              Element("text", "tmp", 40, 30, 40, 20, "ax"),
              Element("image", "alpha.txt", 200, 100, 60, 60, "ax",
                      meta={"actions": ["AXOpen"]}),
              Element("image", "bravo.txt", 300, 100, 60, 60, "ax",
                      meta={"actions": ["AXOpen"]})]

    def test_editor_role_and_typing_payload(self):
        for ask in ("Focus the text editor.", "Type skydive-lab into the text editor."):
            pruned = rank(ask, self.TEXTEDIT)
            self.assertTrue(pruned.resolved, ask)
            self.assertEqual(pruned.target.role, "editor")

    def test_file_named_drops_the_filler(self):
        pruned = rank("Click the file named alpha.txt.", self.FINDER)
        self.assertTrue(pruned.resolved)
        self.assertEqual(pruned.target.label, "alpha.txt")

    def test_navigation_buttons_by_described_verb(self):
        for ask, label in (("Click the button that goes back to the previous folder.", "back"),
                           ("Click the button that goes forward to the next folder.", "forward"),
                           ("Click the button that shares the selected item.", "Share")):
            pruned = rank(ask, self.FINDER)
            self.assertTrue(pruned.resolved, ask)
            self.assertEqual(pruned.target.label, label)

    def test_view_mode_stem_and_scope_fallback(self):
        for ask, label in (("Click the radio button that shows the files as a list.", "list view"),
                           ("Click the radio button that shows the files in columns.", "column view")):
            pruned = rank(ask, self.FINDER)
            self.assertTrue(pruned.resolved, ask)
            self.assertEqual(pruned.target.label, label)

    def test_alignment_stem_then_ordinal(self):
        pruned = rank("Click the second alignment checkbox from the left.", self.TEXTEDIT)
        self.assertTrue(pruned.resolved)
        self.assertEqual(pruned.target.label, "align center")

    def test_exact_label_phrase_breaks_the_tie_only_when_unique(self):
        got = rank("Click the text color button.", self.TEXTEDIT)
        self.assertTrue(got.resolved)
        self.assertEqual(got.target.label, "text color")
        vague = rank("Click the color button.", self.TEXTEDIT)
        self.assertFalse(vague.resolved)

    def test_menubutton_role_beats_the_menu_item_alias(self):
        pruned = rank("Click the Group menu button.", self.FINDER)
        self.assertTrue(pruned.resolved)
        self.assertEqual((pruned.target.role, pruned.target.label), ("menubutton", "Group"))

    def test_static_sidebar_text_is_a_candidate_when_no_role_is_named(self):
        for ask, label in (("Click Google Drive in the sidebar.", "Google Drive"),
                           ("Click tmp in the path bar.", "tmp")):
            pruned = rank(ask, self.FINDER)
            self.assertTrue(pruned.resolved, ask)
            self.assertEqual(pruned.target.label, label)


if __name__ == "__main__":
    unittest.main()
