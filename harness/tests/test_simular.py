import json
import unittest

from harness.elements import Element
from harness.planners import History, McpPlanner
from harness.simular import parse_body, parse_observation
from harness.target import resolve

REPORT = '''Windows (frontmost first):
- pid=1294 window_id=12582915 Xfce4-panel "xfce4-panel" at (0,0) 1024x22
- pid=1371 window_id=33554435 Mousepad "*Untitled 1 - Mousepad" at (1,41) 512x384

Elements of pid=1371 (center = screenshot pixels):
        [0] menu "File" center=(16,51)
        [5] push button "Save"
        [9] push button "Save As..."
        [10] push button "Revert" disabled
          [22] text "draft" value="draft" center=(257,243)
          [23] scroll bar "" value="0.0"
'''



class ParseBodyTests(unittest.TestCase):
    def test_plain_json_body(self):
        d = parse_body('{"jsonrpc":"2.0","id":1,"result":{"ok":true}}')
        self.assertEqual(d["result"], {"ok": True})

    def test_single_sse_event(self):
        raw = ('event: message\n'
               'data: {"jsonrpc":"2.0","id":6,"result":{"content":[{"type":"text","text":"hi"}]}}\n\n')
        self.assertEqual(parse_body(raw)["result"]["content"][0]["text"], "hi")

    def test_last_sse_event_wins_when_several_arrive(self):
        raw = ('event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"n":1}}\n\n'
               'event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{"n":2}}\n\n')
        self.assertEqual(parse_body(raw)["result"]["n"], 2)

    def test_empty_body_is_an_error_not_an_empty_result(self):
        with self.assertRaises(ValueError):
            parse_body("")


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.elements, self.windows = parse_observation(REPORT)

    def test_windows_are_parsed_with_geometry(self):
        self.assertEqual([w["app"] for w in self.windows], ["Xfce4-panel", "Mousepad"])
        self.assertEqual(self.windows[1]["w"], 512)

    def test_multi_word_role_and_centerless_button(self):
        save_as = [e for e in self.elements if e.label == "Save As..."][0]
        self.assertEqual(save_as.role, "push button")
        self.assertEqual(save_as.meta["index"], 9)
        self.assertFalse(save_as.meta["center"])

    def test_state_flags_and_values_survive_parsing(self):
        revert = [e for e in self.elements if e.label == "Revert"][0]
        self.assertTrue(revert.meta["disabled"])
        text = [e for e in self.elements if e.role == "text"][0]
        self.assertEqual(text.meta["value"], "draft")
        self.assertEqual((text.x, text.y), (257, 243))

    def test_exact_label_wins_over_prefix_on_a_real_report(self):
        self.assertEqual(resolve("Save", self.elements).element.label, "Save")
        self.assertEqual(resolve("Save As...", self.elements).element.meta["index"], 9)


class FakeClient:
    ready = True

    def __init__(self):
        self.calls = []

    def call(self, name, **arguments):
        self.calls.append((name, arguments))
        if name == "gui_plan":
            return {"ok": True, "done": len(arguments["steps"]), "ms": 1034,
                    "trace": [{"i": 0, "op": "app", "ms": 244}]}
        return {"windows": [], "elements": []}


class McpPlannerTests(unittest.TestCase):
    def test_plan_runs_in_one_call(self):
        client = FakeClient()
        out = McpPlanner(client=client).plan([{"app": "mousepad"}, {"type": "hi"}])
        self.assertTrue(out["ok"])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0][0], "gui_plan")

    def test_save_is_only_sent_when_named(self):
        client = FakeClient()
        McpPlanner(client=client).plan([{"app": "mousepad"}])
        McpPlanner(client=client).plan([{"app": "mousepad"}], save="mousepad-open")
        self.assertNotIn("save", client.calls[0][1])
        self.assertEqual(client.calls[1][1]["save"], "mousepad-open")

    def test_missing_token_fails_loudly(self):
        planner = McpPlanner(client=type("C", (), {"ready": False})())
        with self.assertRaises(RuntimeError):
            planner.plan([{"app": "mousepad"}])

    def test_ticking_a_loop_is_refused_rather_than_faked(self):
        with self.assertRaises(NotImplementedError):
            McpPlanner(client=FakeClient()).next_step("click save", History())


if __name__ == "__main__":
    unittest.main()


class BoxHandsTests(unittest.TestCase):
    class Client:
        ready = True

        def __init__(self):
            self.calls = []

        def state(self):
            return {"text": REPORT, "image_sha": "abc"}

        def call(self, name, **arguments):
            self.calls.append((name, arguments))
            return {}

    def test_one_observe_is_one_frame_and_an_accessible_element_list(self):
        from harness.box import BoxHands
        hands = BoxHands(self.Client())
        elements, digest = hands.observe()
        self.assertEqual(digest, "abc")
        self.assertEqual(hands.frames, 1)
        self.assertEqual(hands.cost()["frame_tokens"], 874)
        self.assertTrue(any(e.label == "Save As..." for e in elements))

    def test_act_addresses_the_element_by_index_not_by_coordinates(self):
        from harness.box import BoxHands
        hands = BoxHands(self.Client())
        elements, _ = hands.observe()
        save_as = [e for e in elements if e.label == "Save As..."][0]
        hands.act("click", save_as)
        name, args = hands.client.calls[-1]
        self.assertEqual(name, "computer_act")
        self.assertEqual(args["element"], 9)
        self.assertNotIn("x", args)


class BoxJudgeTests(unittest.TestCase):
    def test_menu_item_and_dialog_are_judged_from_the_observation(self):
        from harness.box_baseline import judge
        wrap = [Element("menu item", "Word Wrap", 1, 1, 1, 1, "ax")]
        cancel = [Element("push button", "Cancel", 1, 1, 1, 1, "ax")]
        self.assertTrue(judge("b1-open-menu", wrap, []))
        self.assertTrue(judge("b2-save-as", cancel, []))
        self.assertFalse(judge("b3-open-cancel", cancel, []))

    def test_a_leftover_save_window_fails_the_cancel_task(self):
        from harness.box_baseline import judge
        windows = [{"title": "Save As", "app": "Mousepad"}]
        self.assertFalse(judge("b3-open-cancel", [], windows))
