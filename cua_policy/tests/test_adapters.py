"""Adapter mapping tests: pure data in, canonical TreeNode out."""

import unittest

from cua_policy import (MacAXAdapter, Rect, TreeNode, WindowsUiaAdapter, choose,
                        normalise_ax_role, normalise_uia_role)


class AxAdapterTests(unittest.TestCase):
    def test_role_normalisation(self):
        self.assertEqual(normalise_ax_role("AXButton"), "button")
        self.assertEqual(normalise_ax_role("AXTextArea"), "editor")
        self.assertEqual(normalise_ax_role("AXPopUpButton"), "popup")
        self.assertEqual(normalise_ax_role("AXMenuButton"), "menubutton")
        self.assertEqual(normalise_ax_role("AXStaticText"), "text")
        self.assertEqual(normalise_ax_role("AXSomeCustomThing"), "somecustomthing")

    def test_flat_records_keep_paths_and_rects(self):
        raw = [
            {"AXRole": "AXWindow", "AXTitle": "rich.rtf",
             "AXPosition": ["point", 100, 100], "AXSize": ["size", 700, 400],
             "path": [0]},
            {"AXRole": "AXCheckBox", "AXTitle": "bold",
             "AXPosition": ["point", 160, 81], "AXSize": ["size", 24, 20],
             "AXEnabled": True, "AXActions": ["AXPress"], "path": [0, 0]},
            {"AXRole": "AXRadioButton", "AXDescription": "list view",
             "AXPosition": ["point", 500, 40], "AXSize": ["size", 40, 24],
             "path": [0, 1]},
        ]
        nodes = MacAXAdapter().adapt(raw)
        self.assertEqual([n.role for n in nodes], ["window", "checkbox", "radio"])
        self.assertEqual(nodes[1].path, (0, 0))
        self.assertEqual(nodes[1].rect, Rect(160, 81, 24, 20))
        self.assertEqual(nodes[2].label, "list view")
        self.assertTrue(nodes[1].state["enabled"])

    def test_nested_children_get_paths_and_synthetic_labels(self):
        raw = {"AXRole": "AXWindow", "AXTitle": "Notes",
               "AXPosition": {"x": 10, "y": 20}, "AXSize": {"w": 300, "h": 200},
               "children": [
                   {"AXRole": "AXTextArea", "AXPosition": [10, 30], "AXSize": [300, 150]},
                   {"AXRole": "AXButton", "AXTitle": "Save",
                    "AXPosition": [10, 190], "AXSize": [80, 30]},
               ]}
        nodes = MacAXAdapter().adapt(raw)
        self.assertEqual(nodes[1].role, "editor")
        self.assertEqual(nodes[1].label, "editable area")
        self.assertEqual(nodes[1].path, (0,))
        self.assertEqual(nodes[2].path, (1,))
        self.assertEqual(nodes[2].label, "Save")

    def test_hidden_and_zero_area_nodes_are_dropped(self):
        raw = [
            {"AXRole": "AXButton", "AXTitle": "shown",
             "AXPosition": [0, 0], "AXSize": [50, 20]},
            {"AXRole": "AXButton", "AXTitle": "hidden",
             "AXPosition": [0, 0], "AXSize": [50, 20], "AXVisible": False},
            {"AXRole": "AXButton", "AXTitle": "empty",
             "AXPosition": [0, 0], "AXSize": [0, 20]},
        ]
        self.assertEqual([n.label for n in MacAXAdapter().adapt(raw)], ["shown"])
        kept = MacAXAdapter(include_hidden=True).adapt(raw)
        self.assertEqual([n.label for n in kept], ["shown", "hidden"])

    def test_choose_over_adapted_ax_tree(self):
        raw = [
            {"AXRole": "AXCheckBox", "AXTitle": "bold",
             "AXPosition": [160, 81], "AXSize": [24, 20], "path": [0, 0]},
            {"AXRole": "AXCheckBox", "AXTitle": "italic",
             "AXPosition": [181, 81], "AXSize": [24, 20], "path": [0, 1]},
            {"AXRole": "AXCheckBox", "AXTitle": "underline",
             "AXPosition": [203, 81], "AXSize": [24, 20], "path": [0, 2]},
        ]
        d = choose("Click the second checkbox from the left.", raw,
                   adapter=MacAXAdapter())
        self.assertTrue(d.ok)
        self.assertEqual(d.label, "italic")


class UiaAdapterTests(unittest.TestCase):
    def test_control_type_names_and_ids(self):
        self.assertEqual(normalise_uia_role("Button"), "button")
        self.assertEqual(normalise_uia_role("CheckBox"), "checkbox")
        self.assertEqual(normalise_uia_role("RadioButton"), "radio")
        self.assertEqual(normalise_uia_role("Edit"), "field")
        self.assertEqual(normalise_uia_role("Document"), "editor")
        self.assertEqual(normalise_uia_role("SplitButton"), "menubutton")
        self.assertEqual(normalise_uia_role("ListItem"), "item")
        self.assertEqual(normalise_uia_role(50000), "button")
        self.assertEqual(normalise_uia_role(50002), "checkbox")
        self.assertEqual(normalise_uia_role("UIA_ButtonControlTypeId"), "button")

    def test_ltrb_bounding_rectangle(self):
        raw = [
            {"ControlType": "Button", "Name": "Back",
             "BoundingRectangle": [10, 20, 50, 50], "IsEnabled": True,
             "path": [0, 0]},
            {"ControlType": 50011, "Name": "Save",
             "BoundingRectangle": {"left": 100, "top": 20, "right": 170, "bottom": 50},
             "path": [0, 1]},
        ]
        nodes = WindowsUiaAdapter().adapt(raw)
        self.assertEqual(nodes[0].rect, Rect(10, 20, 40, 30))
        self.assertEqual(nodes[1].rect, Rect(100, 20, 70, 30))
        self.assertEqual(nodes[1].role, "menuitem")

    def test_offscreen_is_dropped_by_default(self):
        raw = [
            {"ControlType": "Button", "Name": "visible",
             "BoundingRectangle": [0, 0, 40, 20]},
            {"ControlType": "Button", "Name": "below",
             "BoundingRectangle": [0, 500, 40, 520], "IsOffscreen": True},
        ]
        self.assertEqual([n.label for n in WindowsUiaAdapter().adapt(raw)], ["visible"])

    def test_label_fallbacks(self):
        raw = [
            {"ControlType": "Edit", "Name": "", "Value": "hello",
             "BoundingRectangle": [0, 0, 100, 24]},
            {"ControlType": "Edit", "Name": "",
             "BoundingRectangle": [0, 30, 100, 54]},
            {"ControlType": "Button", "Name": "",
             "AutomationId": "submitBtn", "BoundingRectangle": [0, 60, 80, 84]},
        ]
        nodes = WindowsUiaAdapter().adapt(raw)
        self.assertEqual(nodes[0].label, "hello")
        self.assertEqual(nodes[1].label, "text field")
        self.assertEqual(nodes[2].label, "submitBtn")

    def test_choose_over_adapted_uia_tree(self):
        raw = [
            {"ControlType": "CheckBox", "Name": "bold",
             "BoundingRectangle": [160, 81, 184, 101], "path": [0, 0]},
            {"ControlType": "CheckBox", "Name": "italic",
             "BoundingRectangle": [181, 81, 205, 101], "path": [0, 1]},
            {"ControlType": "CheckBox", "Name": "underline",
             "BoundingRectangle": [203, 81, 227, 101], "path": [0, 2]},
            {"ControlType": "CheckBox", "Name": "strikethrough",
             "BoundingRectangle": [225, 81, 249, 101], "path": [0, 3]},
        ]
        d = choose("Click the second checkbox from the right.", raw,
                   adapter=WindowsUiaAdapter())
        self.assertTrue(d.ok)
        self.assertEqual(d.label, "underline")

    def test_uia_splitbutton_matches_menu_button_phrase(self):
        raw = [
            {"ControlType": "SplitButton", "Name": "Group",
             "BoundingRectangle": [0, 0, 60, 24]},
            {"ControlType": "Button", "Name": "Search",
             "BoundingRectangle": [70, 0, 120, 24]},
        ]
        d = choose("Click the Group menu button.", raw, adapter=WindowsUiaAdapter())
        self.assertTrue(d.ok)
        self.assertEqual(d.label, "Group")


if __name__ == "__main__":
    unittest.main()
