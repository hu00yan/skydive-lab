"""Pins are the measuring stick, so they get the most adversarial tests."""

from __future__ import annotations

import unittest

from harness.pins import Node, Pin, Selector, build, resolve


def node(path, role, label, x, y, w=20, h=20, actions=()):
    return Node(tuple(path), role, label, x, y, w, h, len(path), list(actions))


TREE = [
    node((0,), "window", "doc", 100, 50, 600, 400),
    node((0, 0), "editor", "hello", 100, 120, 600, 300),
    node((0, 1), "checkbox", "bold", 110, 90, 20, 20, ["AXPress"]),
    node((0, 2), "checkbox", "italic", 140, 90, 20, 20, ["AXPress"]),
    node((0, 3), "button", "text color", 300, 90, 22, 22, ["AXPress"]),
    node((0, 4), "button", "font size", 340, 90, 19, 13, ["AXPress"]),
    node((0, 5), "menubutton", "document actions", 380, 90, 12, 18, ["AXPress"]),
]

SPEC = {"id": "second", "app": "TextEdit", "window": "doc",
        "selector": Selector(role="checkbox", order="left", index=1)}


class PinBuild(unittest.TestCase):
    def test_builds_the_second_checkbox_from_the_left(self):
        pin, why = build(SPEC, TREE)
        self.assertEqual(why, "")
        self.assertEqual(pin.label, "italic")
        self.assertEqual(pin.path, (0, 2))
        self.assertEqual(pin.twins, 1)

    def test_smallest_button_ignores_menubuttons(self):
        spec = dict(SPEC, id="small", selector=Selector(role="button", order="area",
                                                       index=0, require_unique=True))
        pin, _ = build(spec, TREE)
        self.assertEqual(pin.label, "font size")

    def test_smallest_button_read_the_loose_way_is_a_different_node(self):
        # The reading that cost a run: "button" including menubuttons names
        # `document actions` (12x18) instead of `font size` (19x13).
        spec = dict(SPEC, id="loose", selector=Selector(role=None, order="area",
                                                        index=0, require_unique=True))
        pin, _ = build(spec, TREE)
        self.assertEqual(pin.label, "document actions")

    def test_an_area_tie_is_refused_not_broken(self):
        trees = TREE + [node((0, 6), "button", "twin", 400, 90, 19, 13)]
        spec = dict(SPEC, id="tie", selector=Selector(role="button", order="area",
                                                      index=0, require_unique=True))
        pin, why = build(spec, trees)
        self.assertIsNone(pin)
        self.assertIn("tie", why)

    def test_a_missing_role_is_refused(self):
        pin, why = build(dict(SPEC, selector=Selector(role="slider")), TREE)
        self.assertIsNone(pin)
        self.assertIn("no node", why)


class PinResolve(unittest.TestCase):
    def setUp(self):
        self.pin, _ = build(SPEC, TREE)

    def test_same_tree_is_the_path(self):
        check = resolve(self.pin, TREE)
        self.assertTrue(check["ok"])
        self.assertEqual(check["mode"], "path")

    def test_window_move_is_moved_not_stale(self):
        moved = [Node(n.path, n.role, n.label, n.x, n.y + 40, n.w, n.h, n.depth)
                 for n in TREE]
        check = resolve(self.pin, moved)
        self.assertTrue(check["ok"])
        self.assertEqual(check["mode"], "moved")
        self.assertEqual(check["dy"], 40)

    def test_inserted_control_is_shifted_when_identity_is_unique(self):
        shifted = [Node((0, 0, 0), "editor", "hello", 100, 120, 600, 300, 3)] + [
            Node(n.path + (0,), n.role, n.label, n.x, n.y, n.w, n.h, n.depth)
            for n in TREE[2:]]
        check = resolve(self.pin, shifted)
        self.assertTrue(check["ok"])
        self.assertEqual(check["mode"], "shifted")

    def test_the_rule_moving_is_stale(self):
        # The pinned node still exists under a new path, but it is no longer
        # what "the second checkbox from the left" names: the sentence and the
        # node disagree, so the step is dropped instead of quietly re-pointed.
        rebuilt = [TREE[0], TREE[1],
                   node((0, 10), "checkbox", "italic", 100, 90),
                   node((0, 11), "checkbox", "bold", 170, 90)]
        check = resolve(self.pin, rebuilt)
        self.assertFalse(check["ok"])
        self.assertEqual(check["mode"], "stale")
        self.assertIn("instead of", check["why"])

    def test_two_nodes_with_the_label_and_no_path_is_ambiguous(self):
        twins = TREE + [node((0, 9), "checkbox", "italic", 500, 90)]
        gone = [Node((7, i), n.role, n.label, n.x, n.y, n.w, n.h, n.depth)
                for i, n in enumerate(twins)]
        check = resolve(self.pin, gone)
        self.assertFalse(check["ok"])
        self.assertEqual(check["mode"], "ambiguous")

    def test_missing_is_missing_not_wrong(self):
        check = resolve(self.pin, [TREE[0], TREE[1]])
        self.assertFalse(check["ok"])
        self.assertEqual(check["mode"], "missing")

    def test_an_editor_pin_ignores_its_label(self):
        spec = {"id": "focus", "app": "TextEdit", "window": "doc",
                "selector": Selector(role="editor")}
        pin, _ = build(spec, TREE)
        pin.ignore_label = True
        typed = [Node(n.path, n.role, "hello skydive-lab" if n.role == "editor" else n.label,
                      n.x, n.y, n.w, n.h, n.depth) for n in TREE]
        check = resolve(pin, typed)
        self.assertTrue(check["ok"])

    def test_a_pin_round_trips_through_json(self):
        again = Pin.from_dict(self.pin.as_dict())
        self.assertEqual(again.path, self.pin.path)
        self.assertEqual(again.selector.as_dict(), self.pin.selector.as_dict())


if __name__ == "__main__":
    unittest.main()
