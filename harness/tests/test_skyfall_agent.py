"""The agent on a fake event stream: instruction -> plan -> verified flow.

No screen, no model server, no GUI. Every targeted step runs through the real
`SkyfallLoop` and the real `cua_policy.Policy` (via `ElementPolicy`), against a
synthetic Finder/TextEdit device and an in-memory fake clock.
"""

from __future__ import annotations

import fcntl
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from harness.elements import Element
from harness.skyfall_agent import (AgentChoice, AgentResult, CompositePlanner, DemoDevice,
                                  DriverDevice, parse_window_bindings,
                                   ElementPolicy, JsonlFlowLibrary,
                                   MemoryLayerBridge, ModelPlanner, Plan,
                                   PlanStep, ScriptPlanner, SkyfallAgent,
                                   SkyfallMemoryLibrary, TemplatePlanner,
                                   flow_name, load_script_plan,
                                   normalize_instruction, open_library,
                                   plan_step_from_dict, screen_lock)
from harness.skyfall_loop import Change, FakeClock

ROOT = Path(__file__).resolve().parents[2]


# ----------------------------------------------------------- fake devices


class SparseFinder(DemoDevice):
    """Finder with a sidebar that has no Downloads row: the policy must refuse."""

    SIDEBAR = ("最近使用", "桌面")


class StubbornDownloadFinder(DemoDevice):
    """Clicking 下载 does nothing; every other click behaves normally."""

    def act(self, action, element=None, text=""):
        if action == "click" and self.app == "Finder" and element is not None \
                and element.label == "下载":
            self.actions.append({"action": "click", "target": element.label, "text": text})
            return {"did": "clicked", "label": element.label}
        return super().act(action, element, text)


class FrozenFinder(DemoDevice):
    """Clicks are delivered but Finder's tree never changes."""

    def act(self, action, element=None, text=""):
        if action == "click" and self.app == "Finder":
            self.actions.append({"action": "click",
                                 "target": None if element is None else element.label,
                                 "text": text})
            return {"did": "clicked"}
        return super().act(action, element, text)


class RenameSheetFinder(DemoDevice):
    """Finder's new-folder sheet: no readable editor, only Return shows the name.

    Typing leaves the tree unchanged (the sheet's field is not in AX); the
    following Return commits the rename, and the folder label appears in the
    tree. With `commits=False` the label never shows and the step must refuse.
    """

    def __init__(self, *, commits: bool = True):
        super().__init__()
        self.app = "Finder"
        self.folders = ["alpha.txt"]
        self.sheet = False
        self.pending = ""
        self.commits = commits

    def _finder_elements(self):
        out = [Element("window", "skyfall-eval", 0, 0, 400, 24, "code")]
        for index, name in enumerate(self.folders):
            out.append(Element("cell", name, 220, 40 + index * 28, 240, 24, "code"))
        if self.sheet:
            out.append(Element("text", "untitled folder", 40, 100, 200, 20, "code"))
        return out

    def act(self, action, element=None, text=""):
        self.actions.append({"action": action,
                             "target": None if element is None else element.label,
                             "text": text})
        if action == "key" and text.lower() == "cmd+shift+n":
            self.sheet = True
            self.pending = "untitled folder"
            return {"did": "key", "combo": text}
        if action == "type":
            self.pending = text
            return {"did": "typed", "landed": True}
        if action == "key" and text.lower() == "return":
            if self.sheet:
                self.sheet = False
                if self.commits:
                    self.folders.append(self.pending)
            return {"did": "key", "combo": text}
        return {"did": action}


class DeafEditor(DemoDevice):
    """Keystrokes are posted but never land in the editor."""

    def act(self, action, element=None, text=""):
        if action == "type":
            self.actions.append({"action": "type", "target": None, "text": text})
            return {"did": "typed", "landed": False}
        return super().act(action, element, text)


class SilentEditor(DemoDevice):
    """TextEdit whose AXValue read-back is unavailable, but the tree shows the text."""

    def verify_typed(self, element, expected):
        from harness.driver import Unsupported
        raise Unsupported("'editable area' exposes no readable AXValue")


class BoundWindowCloser(DemoDevice):
    """Finder whose bound window closes on cmd+w; observing it then refuses."""

    def __init__(self, still_open: bool = False):
        super().__init__()
        self.closed = False
        self.still_open = still_open

    def _binding_for(self, app):
        return "skyfall-eval"

    def observe(self):
        if self.closed:
            from harness.driver_macos import WindowMismatch
            raise WindowMismatch(
                "bound window 'skyfall-eval' is not open in 'Finder'; open windows are ['']")
        return super().observe()

    def act(self, action, element=None, text=""):
        receipt = super().act(action, element, text)
        if action == "key" and text == "cmd+w":
            self.closed = True
        return receipt

    def bound_window_open(self, app):
        return True if self.still_open else not self.closed


class CheckboxPanelFinder(DemoDevice):
    """Finder with a View Options sheet holding Show item info.

    With `toggles=False` the click is delivered but the checkbox value does
    not flip: the step must be unverified and the open sheet closed with escape.
    """

    def __init__(self, *, toggles: bool = True):
        super().__init__()
        self.app = "Finder"
        self.toggles = toggles
        self.checked = 0.0
        self.panel_open = True
        self.escaped = False

    def _finder_elements(self):
        out = super()._finder_elements()
        if self.panel_open:
            out.append(Element("sheet", "View Options", 300, 100, 260, 200, "code"))
            out.append(Element("checkbox", "Show item info", 320, 140, 18, 18, "code",
                               meta={"value": self.checked,
                                     "actions": ["AXPress"]}))
        return out

    def act(self, action, element=None, text=""):
        if (action == "click" and element is not None
                and element.label == "Show item info"):
            self.actions.append({"action": "click", "target": element.label, "text": text})
            if self.toggles:
                self.checked = 1.0 if self.checked == 0.0 else 0.0
            return {"did": "clicked", "label": element.label}
        if action == "key" and text == "escape":
            self.actions.append({"action": "key", "target": None, "text": text})
            self.escaped = True
            self.panel_open = False
            return {"did": "key", "combo": text}
        return super().act(action, element, text)


class RadioToolbarFinder(DemoDevice):
    """Finder with the four view-mode radios in its toolbar.

    With `swallowed=True` the pointer click is eaten by an overlay (the radio
    keeps its value) and only the AXPress fallback flips the view.
    """

    def __init__(self, *, swallowed: bool = False):
        super().__init__()
        self.app = "Finder"
        self.swallowed = swallowed
        self.view = "icon view"

    def _finder_elements(self):
        out = super()._finder_elements()
        for index, name in enumerate(("icon view", "list view", "column view", "gallery view")):
            out.append(Element("radio", name, 850 + index * 40, 148, 40, 36, "code",
                               meta={"value": 1.0 if name == self.view else 0.0,
                                     "actions": ["AXPress"]}))
        return out

    def act(self, action, element=None, text=""):
        if (element is not None and element.role == "radio"
                and action in ("click", "press")):
            self.actions.append({"action": action, "target": element.label, "text": text})
            if action == "press" or not self.swallowed:
                self.view = element.label
            return {"did": action, "label": element.label}
        return super().act(action, element, text)


class DroppingReturnFinder(DemoDevice):
    """Finder whose first Return is dropped while its sheet is still coming up."""

    def __init__(self):
        super().__init__()
        self.app = "Finder"
        self.returns = 0

    def _finder_elements(self):
        out = super()._finder_elements()
        out.append(Element("sheet", "Go to the Folder", 200, 100, 300, 60, "code"))
        if self.returns < 2:
            out.append(Element("text", "Go to the Folder", 220, 130, 260, 20, "code"))
        return out

    def act(self, action, element=None, text=""):
        if action == "key":
            self.actions.append({"action": "key", "target": None, "text": text})
            self.returns += 1
            return {"did": "key", "combo": text}
        return super().act(action, element, text)


class FocusedSearchFieldFinder(DemoDevice):
    """A Safari window whose smart search field already holds the focus."""

    def observe(self):
        return [Element("window", "Skyfall Safari Lab", 0, 0, 400, 24, "code"),
                Element("field", "smart search field", 862, 93, 426, 31, "code",
                        meta={"value": "file:///index.html", "focused": True})]

    def act(self, action, element=None, text=""):
        self.actions.append({"action": action,
                             "target": None if element is None else element.label,
                             "text": text})
        return {"did": action}


class ClippedRowFinder(DemoDevice):
    """Finder whose tag row sits below the fold until the window is scrolled."""

    def __init__(self):
        super().__init__()
        self.app = "Finder"
        self.scrolled = False
        self.selected = False

    def _finder_elements(self):
        out = super()._finder_elements()
        if self.scrolled:
            out.append(Element("text", "绿色", 399, 300, 60, 18, "code"))
        if self.selected:
            out.append(Element("text", "selected: 绿色", 399, 330, 120, 18, "code"))
        return out

    def observe_unclipped(self):
        return self.observe() + [Element("text", "绿色", 399, 864, 60, 18, "code")]

    def scroll_into_view(self, element):
        self.actions.append({"action": "scroll", "target": element.label, "text": ""})
        self.scrolled = True
        return True

    def act(self, action, element=None, text=""):
        if action == "click" and element is not None and element.label == "绿色":
            self.actions.append({"action": "click", "target": element.label, "text": text})
            self.selected = True
            return {"did": "clicked", "label": element.label}
        return super().act(action, element, text)


class DeadClickFinder(DemoDevice):
    """Finder whose pointer click on the button does nothing; AXPress does."""

    def __init__(self, *, press_works: bool = True):
        super().__init__()
        self.app = "Finder"
        self.opened = False
        self.press_works = press_works

    def _finder_elements(self):
        out = super()._finder_elements()
        out.append(Element("button", "Show details", 300, 80, 100, 24, "code",
                           meta={"actions": []}))
        if self.opened:
            out.append(Element("text", "Details shown", 300, 120, 120, 20, "code"))
        return out

    def act(self, action, element=None, text=""):
        if (element is not None and element.label == "Show details"
                and action == "press" and self.press_works):
            self.actions.append({"action": "press", "target": element.label, "text": text})
            self.opened = True
            return {"did": "pressed"}
        return super().act(action, element, text)


class BurstSource:
    """Delivers one list item per poll: the trigger, then a newer event."""

    def __init__(self, changes):
        self.pending = list(changes)

    def poll(self):
        return [self.pending.pop(0)] if self.pending else []


class ReplanPlanner(TemplatePlanner):
    """After the first failure, replaces the step with a different target."""

    def __init__(self, replacement: PlanStep):
        self.replacement = replacement
        self.replans = 0

    def replan(self, instruction, plan, index, failure):
        self.replans += 1
        return Plan([self.replacement], source="test:replan")


class FakeLaneOne:
    """A memory-layer object that uses lane-1 style method names."""

    def __init__(self):
        self.saved = []

    def save_flow(self, flow):
        stored = {**flow, "id": f"lane1-{len(self.saved) + 1}"}
        self.saved.append(stored)
        return stored

    def find_flow(self, instruction):
        found = None
        for flow in self.saved:
            if flow.get("instruction") == instruction:
                found = flow
        return found


def _library(tmp: str) -> JsonlFlowLibrary:
    return JsonlFlowLibrary(Path(tmp) / "flows.jsonl")


# --------------------------------------------------------------- templates


class TemplateTests(unittest.TestCase):
    def test_chinese_finder_downloads_template(self):
        plan = TemplatePlanner().plan("打开 Finder 的下载文件夹")
        self.assertIsNotNone(plan)
        self.assertEqual(plan.source, "template:finder-folder")
        self.assertEqual([s.action for s in plan.steps], ["open", "click"])
        self.assertEqual(plan.steps[0].app, "Finder")
        self.assertEqual(plan.steps[1].target, "下载")
        self.assertEqual(plan.steps[1].alternatives, ["Downloads"])

    def test_english_finder_template_prefers_the_english_label(self):
        plan = TemplatePlanner().plan("open the documents folder in Finder")
        self.assertEqual(plan.steps[1].target, "Documents")
        self.assertEqual(plan.steps[1].alternatives, ["文稿"])

    def test_open_app_template_and_alias(self):
        self.assertEqual(TemplatePlanner().plan("打开备忘录").steps[0].app, "Notes")
        self.assertEqual(TemplatePlanner().plan("open Calculator").steps[0].app,
                         "Calculator")

    def test_textedit_new_document_template(self):
        plan = TemplatePlanner().plan("在 TextEdit 新建文稿并输入 hello world")
        self.assertEqual([s.action for s in plan.steps], ["open", "click", "focus", "type"])
        self.assertEqual(plan.steps[1].target, "新建文稿")
        self.assertEqual(plan.steps[3].text, "hello world")
        self.assertEqual(plan.steps[3].expect, "hello world")

    def test_textedit_without_new_document_skips_the_click(self):
        plan = TemplatePlanner().plan("在 TextEdit 中输入 你好")
        self.assertEqual([s.action for s in plan.steps], ["open", "focus", "type"])
        self.assertEqual(plan.steps[-1].text, "你好")

    def test_unknown_instruction_is_unplanned(self):
        self.assertIsNone(TemplatePlanner().plan("explain quantum mechanics"))


# --------------------------------------------------------------- planning


class PlannerTests(unittest.TestCase):
    def test_model_planner_parses_json(self):
        reply = json.dumps({"steps": [{"action": "open", "app": "Finder"},
                                      {"action": "click", "target": "下载"}]})
        planner = ModelPlanner(lambda prompt: reply)
        plan = planner.plan("去下载目录")
        self.assertEqual(plan.source, "model")
        self.assertEqual([s.action for s in plan.steps], ["open", "click"])

    def test_model_planner_rejects_coordinates(self):
        reply = json.dumps({"steps": [{"action": "click", "target": "x", "x": 10, "y": 20}]})
        planner = ModelPlanner(lambda prompt: reply)
        self.assertIsNone(planner.plan("click there"))
        self.assertIn("coordinates", planner.errors[-1])

    def test_model_planner_rejects_garbage_and_bad_verbs(self):
        planner = ModelPlanner(lambda prompt: "I would click the button")
        self.assertIsNone(planner.plan("do something"))
        planner = ModelPlanner(lambda prompt: json.dumps(
            {"steps": [{"action": "teleport", "target": "x"}]}))
        self.assertIsNone(planner.plan("do something"))

    def test_step_validation(self):
        with self.assertRaises(ValueError):
            plan_step_from_dict({"action": "click", "px": 4})
        with self.assertRaises(ValueError):
            plan_step_from_dict({"action": "type"})
        with self.assertRaises(ValueError):
            plan_step_from_dict({"action": "open"})
        ok = plan_step_from_dict({"action": "click", "target": "下载"})
        self.assertEqual(ok.queries()[0], "下载")
        self.assertIn("Downloads", ok.queries())

    def test_composite_prefers_template_then_model(self):
        model = ModelPlanner(lambda prompt: json.dumps(
            {"steps": [{"action": "open", "app": "Finder"},
                       {"action": "click", "target": "下载"}]}))
        planner = CompositePlanner(TemplatePlanner(), model)
        templated = planner.plan("打开 Finder 的下载文件夹")
        self.assertEqual(templated.source, "template:finder-folder")
        modelled = planner.plan("去下载目录")
        self.assertEqual(modelled.source, "model")

    def test_script_plan_is_frozen_and_runs_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text(json.dumps({"steps": [
                {"action": "open", "app": "Finder"},
                {"action": "click", "target": "下载"}]}), encoding="utf-8")
            plan = load_script_plan(path)
            self.assertEqual(plan.source, "script")
            agent = SkyfallAgent(DemoDevice(), planner=ScriptPlanner(plan),
                                 library=JsonlFlowLibrary(Path(tmp) / "flows.jsonl"))
            result = agent.run("scripted instruction")
            self.assertEqual(result.status, "done")
            self.assertEqual(result.plan_source, "script")
            self.assertEqual([s["action"] for s in result.steps], ["open", "click"])
            self.assertIsNone(ScriptPlanner(plan).replan("x", plan, 0, {}))
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"steps": [{"action": "click", "target": "x",
                                                  "x": 1}]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_script_plan(bad)


# ------------------------------------------------------------- offline run


class AgentRunTests(unittest.TestCase):
    def test_finder_flow_verifies_through_the_loop_and_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = _library(tmp)
            device = DemoDevice()
            agent = SkyfallAgent(device, library=library)
            result = agent.run("打开 Finder 的下载文件夹")
            self.assertEqual(result.status, "done")
            self.assertEqual(result.plan_source, "template:finder-folder")
            self.assertEqual(len(result.steps), 2)
            self.assertTrue(all(s["verified"] for s in result.steps))
            self.assertEqual(result.steps[1]["by"], "pruner")
            self.assertEqual(result.calls, 0)
            self.assertTrue(result.recorded)
            self.assertIsNotNone(result.flow_id)
            self.assertEqual(device.folder, "下载")
            flows = library.flows()
            self.assertEqual(len(flows), 1)
            flow = flows[0]
            self.assertEqual(flow["outcome"], "verified")
            self.assertEqual(flow["normalized"],
                             normalize_instruction("打开 Finder 的下载文件夹"))
            self.assertEqual(flow["model_calls"], 0)
            self.assertEqual(flow["by"]["pruner"], 1)
            self.assertEqual(flow["apps"], ["Finder"])
            self.assertEqual(len(flow["plan"]), 2)

    def test_textedit_flow_focuses_then_types_and_reads_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = DemoDevice()
            agent = SkyfallAgent(device, library=_library(tmp))
            result = agent.run("在 TextEdit 新建文稿并输入 hello")
            self.assertEqual(result.status, "done")
            self.assertEqual([s["action"] for s in result.steps],
                             ["open", "click", "focus", "type"])
            self.assertEqual(device.editor_text, "hello")
            self.assertIn("hello", result.steps[-1]["reason"])

    def test_second_run_reuses_the_recorded_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = _library(tmp)
            first = SkyfallAgent(DemoDevice(), library=library).run("打开 Finder 的下载文件夹")
            self.assertTrue(first.recorded)

            class ExplodingPlanner:
                def plan(self, instruction):
                    raise AssertionError("the planner must not be called on a flow hit")

            second = SkyfallAgent(DemoDevice(), planner=ExplodingPlanner(),
                                  library=library).run("打开 Finder 的下载文件夹")
            self.assertEqual(second.status, "done")
            self.assertTrue(second.reused)
            self.assertFalse(second.recorded)
            self.assertEqual(second.flow_id, first.flow_id)
            self.assertEqual(second.plan_source, "memory")
            self.assertEqual(len(library.flows()), 1)

    def test_policy_refusal_is_a_failure_with_no_click_and_no_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = _library(tmp)
            device = SparseFinder()
            agent = SkyfallAgent(device, library=library)
            result = agent.run("打开 Finder 的下载文件夹")
            self.assertEqual(result.status, "failed")
            self.assertFalse(result.recorded)
            self.assertEqual(library.flows(), [])
            clicks = [a for a in device.actions if a["action"] == "click"]
            self.assertEqual(clicks, [])
            self.assertIn("click failed", result.reason)

    def test_action_that_does_not_change_the_tree_is_unverified(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = _library(tmp)
            agent = SkyfallAgent(FrozenFinder(), library=library)
            result = agent.run("打开 Finder 的下载文件夹")
            self.assertEqual(result.status, "failed")
            self.assertEqual(library.flows(), [])
            self.assertEqual(result.steps[0]["verified"], True)
            self.assertIn("failed", result.reason)

    def test_failed_step_replans_through_the_planner(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = _library(tmp)
            planner = ReplanPlanner(PlanStep("click", target="文稿",
                                             alternatives=["Documents"]))
            device = StubbornDownloadFinder()
            agent = SkyfallAgent(device, planner=planner, library=library)
            result = agent.run("打开 Finder 的下载文件夹")
            self.assertEqual(result.status, "done")
            self.assertEqual(result.replans, 1)
            self.assertEqual(planner.replans, 1)
            self.assertEqual(device.folder, "文稿")
            self.assertTrue(result.recorded)
            self.assertEqual(result.plan["steps"][-1]["target"], "文稿")

    def test_type_that_does_not_read_back_is_unverified(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = _library(tmp)
            agent = SkyfallAgent(DeafEditor(), library=library)
            result = agent.run("在 TextEdit 新建文稿并输入 hello")
            self.assertEqual(result.status, "failed")
            self.assertEqual(library.flows(), [])
            self.assertIn("type failed", result.reason)

    def test_checkbox_click_verifies_on_the_value_flip(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = CheckboxPanelFinder()
            planner = ScriptPlanner(Plan(
                source="script",
                steps=[PlanStep("click", target="Show item info")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("toggle Show item info")
            self.assertEqual(result.status, "done", result.reason)
            self.assertEqual(device.checked, 1.0)
            self.assertIn("value changed", result.steps[0]["reason"])

    def test_unverified_checkbox_fails_and_closes_the_stray_sheet(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = CheckboxPanelFinder(toggles=False)
            planner = ScriptPlanner(Plan(
                source="script",
                steps=[PlanStep("click", target="Show item info")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("toggle Show item info")
            self.assertEqual(result.status, "failed")
            self.assertIn("value unchanged", result.reason)
            self.assertTrue(device.escaped)
            self.assertFalse(device.panel_open)
            self.assertTrue(any("stray panel" in line for line in result.log))

    def test_radio_click_verifies_on_the_value_flip(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = RadioToolbarFinder()
            planner = ScriptPlanner(Plan(
                source="script", steps=[PlanStep("click", target="column view")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("switch to column view")
            self.assertEqual(result.status, "done", result.reason)
            self.assertEqual(device.view, "column view")
            self.assertIn("value changed", result.steps[0]["reason"])
            self.assertEqual([a["action"] for a in device.actions], ["click"])

    def test_swallowed_radio_click_falls_back_to_axpress(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = RadioToolbarFinder(swallowed=True)
            planner = ScriptPlanner(Plan(
                source="script",
                steps=[PlanStep("click", target="column view"),
                       PlanStep("click", target="icon view")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run(
                "switch the finder window to column view and back to icon view")
            self.assertEqual(result.status, "done", result.reason)
            self.assertEqual(device.view, "icon view")
            self.assertEqual([a["action"] for a in device.actions],
                             ["click", "press", "click", "press"])
            self.assertIn("AXPress verified", result.steps[0]["reason"])

    def test_a_dropped_key_is_pressed_once_more(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = DroppingReturnFinder()
            planner = ScriptPlanner(Plan(
                source="script", steps=[PlanStep("key", text="Return")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("confirm the go to folder sheet")
            self.assertEqual(result.status, "done", result.reason)
            self.assertEqual(device.returns, 2)
            self.assertIn("key retried once", result.steps[0]["reason"])

    def test_focus_shortcut_is_a_noop_when_the_field_already_has_focus(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = FocusedSearchFieldFinder()
            device.app = "Safari"
            planner = ScriptPlanner(Plan(
                source="script", steps=[PlanStep("key", text="cmd+l")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("focus the address bar")
            self.assertEqual(result.status, "done", result.reason)
            self.assertIn("already on", result.steps[0]["reason"])
            self.assertEqual([a["text"] for a in device.actions], ["cmd+l"])

    def test_a_row_below_the_fold_is_scrolled_into_view_then_clicked(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = ClippedRowFinder()
            planner = ScriptPlanner(Plan(
                source="script", steps=[PlanStep("click", target="绿色")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("show the green tag")
            self.assertEqual(result.status, "done", result.reason)
            self.assertEqual([a["action"] for a in device.actions], ["scroll", "click"])
            self.assertIn("scrolled into view", result.steps[0]["reason"])

    def test_recovery_plan_is_per_action_class(self):
        from harness import skyfall_recover as recover

        click = recover.plan_for("click", "tree re-read unchanged; button still present")
        self.assertIn(recover.AXPRESS, click.alternatives)
        self.assertIn(recover.ESCAPE, click.undo)
        self.assertIn(recover.MENU, click.alternatives)

        typed = recover.plan_for("type", "read back 'hello'")
        self.assertEqual(typed.undo, (recover.CLEAR_FIELD,))
        self.assertEqual(typed.alternatives, (recover.REFOCUS, recover.RETYPE))

        key = recover.plan_for("key", "tree unchanged after key")
        self.assertIn(recover.MENU, key.alternatives)
        self.assertEqual(recover.plan_for("scroll").alternatives, (recover.RETYPE,))
        self.assertEqual(recover.plan_for("unknown"), recover.Recovery())

    def test_a_click_that_does_nothing_is_recovered_by_axpress(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = DeadClickFinder()
            planner = ScriptPlanner(Plan(
                source="script", steps=[PlanStep("click", target="Show details")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("show the details")
            self.assertEqual(result.status, "done", result.reason)
            self.assertEqual(result.steps[0]["verified"], True)
            self.assertIn("[recovered: axpress]", result.steps[0]["reason"])
            self.assertTrue(device.opened)

    def test_recovery_gives_up_and_the_step_still_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = DeadClickFinder(press_works=False)
            planner = ScriptPlanner(Plan(
                source="script", steps=[PlanStep("click", target="Show details")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("show the details")
            self.assertEqual(result.status, "failed")
            self.assertTrue(any("recovery:" in line for line in result.log))
            self.assertFalse(device.opened)

    def test_typing_verifies_from_tree_text_when_ax_value_is_unreadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = SilentEditor()
            device.document = True
            planner = ScriptPlanner(Plan(source="script", steps=[
                PlanStep("focus", target="editable area"),
                PlanStep("type", text="wave4 line one")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("type into scratch")
            self.assertEqual(result.status, "done", result.reason)
            self.assertEqual(device.editor_text, "wave4 line one")
            self.assertIn("tree text", result.steps[1]["reason"])

    def test_typing_without_any_witness_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = DeafEditor()
            device.document = True
            device.verify_typed = lambda element, expected: (_ for _ in ()).throw(
                RuntimeError("unreadable"))
            planner = ScriptPlanner(Plan(source="script", steps=[
                PlanStep("focus", target="editable area"),
                PlanStep("type", text="hello")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("type into scratch")
            self.assertEqual(result.status, "failed")
            self.assertIn("not in the tree text", result.reason)

    def test_rename_sheet_without_an_editor_verifies_by_the_new_tree_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = RenameSheetFinder()
            planner = ScriptPlanner(Plan(source="script", steps=[
                PlanStep("key", text="cmd+shift+n"),
                PlanStep("type", text="wave4-scratch"),
                PlanStep("key", text="Return")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("create folder wave4-scratch")
            self.assertEqual(result.status, "done", result.reason)
            self.assertEqual(len(result.steps), 3)
            self.assertIn("wave4-scratch", device.folders)
            self.assertIn("the new tree shows 'wave4-scratch' as a label",
                          result.steps[1]["reason"])

    def test_rename_sheet_stays_refused_when_the_label_never_shows(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = RenameSheetFinder(commits=False)
            planner = ScriptPlanner(Plan(source="script", steps=[
                PlanStep("key", text="cmd+shift+n"),
                PlanStep("type", text="wave4-scratch"),
                PlanStep("key", text="Return")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("create folder wave4-scratch")
            self.assertEqual(result.status, "failed")
            self.assertIn("not in the tree text", result.reason)
            self.assertEqual(len(result.steps), 1)

    def test_key_that_closes_the_bound_window_verifies_when_the_window_is_gone(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = BoundWindowCloser()
            planner = ScriptPlanner(Plan(source="script", steps=[
                PlanStep("open", app="Finder"),
                PlanStep("key", text="cmd+w")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("close the Finder window")
            self.assertEqual(result.status, "done", result.reason)
            self.assertTrue(result.steps[1]["verified"])
            self.assertIn("bound window closed after key", result.steps[1]["reason"])
            self.assertTrue(device.closed)

    def test_key_refusal_stays_failed_when_the_bound_window_is_still_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = BoundWindowCloser(still_open=True)
            planner = ScriptPlanner(Plan(source="script", steps=[
                PlanStep("open", app="Finder"),
                PlanStep("key", text="cmd+w")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("close the Finder window")
            self.assertEqual(result.status, "failed")
            self.assertIn("WindowMismatch", result.reason)

    def test_barge_in_cancels_the_first_attempt_and_still_verifies_once(self):
        clock = FakeClock(0.0)

        def factory(trigger: Change) -> BurstSource:
            return BurstSource([trigger,
                                Change(trigger.at + 0.001, "probe", "changed")])

        device = DemoDevice()
        agent = SkyfallAgent(device, clock=clock, source_factory=factory)
        result = agent.run("打开 Finder 的下载文件夹")
        self.assertEqual(result.status, "done")
        clicks = [a for a in device.actions if a["action"] == "click"]
        self.assertEqual(len(clicks), 1)
        click_step = result.steps[1]
        self.assertTrue(click_step["verified"])
        self.assertEqual(click_step["cancelled"], 1)

    def test_stale_stored_flow_falls_back_to_a_fresh_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = _library(tmp)
            library.record({
                "instruction": "打开 Finder 的下载文件夹",
                "outcome": "verified",
                "plan": [{"action": "open", "app": "Finder"},
                         {"action": "click", "target": "不存在的地方"}],
                "steps": [],
            })
            device = DemoDevice()
            result = SkyfallAgent(device, library=library).run("打开 Finder 的下载文件夹")
            self.assertEqual(result.status, "done")
            self.assertFalse(result.reused)
            self.assertTrue(result.recorded)
            self.assertEqual(result.replans, 1)
            self.assertEqual(device.folder, "下载")

    def test_model_plan_runs_end_to_end(self):
        reply = json.dumps({"steps": [{"action": "open", "app": "Finder"},
                                      {"action": "click", "target": "下载"}]})
        planner = CompositePlanner(TemplatePlanner(), ModelPlanner(lambda prompt: reply))
        device = DemoDevice()
        result = SkyfallAgent(device, planner=planner).run("带我去看看下载")
        self.assertEqual(result.status, "done")
        self.assertEqual(result.plan_source, "model")
        self.assertEqual(device.folder, "下载")


# ------------------------------------------------------------- memory bridge


class MemoryBridgeTests(unittest.TestCase):
    def test_bridge_adapts_lane_one_method_names(self):
        backend = FakeLaneOne()
        bridge = MemoryLayerBridge(backend)
        agent = SkyfallAgent(DemoDevice(), library=bridge)
        first = agent.run("打开 Finder 的下载文件夹")
        self.assertEqual(first.status, "done")
        self.assertEqual(first.flow_id, "lane1-1")
        self.assertEqual(len(backend.saved), 1)
        second = agent.run("打开 Finder 的下载文件夹")
        self.assertTrue(second.reused)
        self.assertEqual(second.flow_id, "lane1-1")
        self.assertEqual(len(backend.saved), 1)

    def test_bridge_supports_canonical_lookup_and_record(self):
        class Canonical:
            def __init__(self):
                self.flows = {}

            def record(self, flow):
                self.flows[normalize_instruction(flow["instruction"])] = flow
                return {**flow, "id": "canon-1"}

            def lookup(self, instruction):
                return self.flows.get(normalize_instruction(instruction))

        backend = Canonical()
        bridge = MemoryLayerBridge(backend)
        stored = bridge.record({"instruction": "X", "plan": [], "outcome": "verified"})
        self.assertEqual(stored["id"], "canon-1")
        self.assertEqual(bridge.lookup(" x ")["instruction"], "X")

    def test_library_lookup_normalises_and_ignores_unverified(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = _library(tmp)
            library.record({"instruction": "Open   Finder", "outcome": "failed",
                            "plan": [{"action": "open", "app": "Finder"}]})
            self.assertIsNone(library.lookup("open finder"))
            library.record({"instruction": "Open   Finder", "outcome": "verified",
                            "plan": [{"action": "open", "app": "Finder"}]})
            self.assertIsNotNone(library.lookup("open finder"))

    def test_open_library_falls_back_to_jsonl(self):
        from harness.skyfall_agent import open_library
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "flows.jsonl"
            library = open_library(path)
            self.assertIsInstance(library, JsonlFlowLibrary)


class SkyfallMemoryTests(unittest.TestCase):
    """Lane 1's `harness.skyfall_memory.Memory` used as given (not edited)."""

    def _memory(self, tmp):
        from harness.skyfall_memory import Memory
        return Memory(Path(tmp) / "memory.sqlite3")

    def test_agent_records_a_state_machine_flow_through_lane_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = self._memory(tmp)
            library = SkyfallMemoryLibrary(memory)
            first = SkyfallAgent(DemoDevice(), library=library).run("打开 Finder 的下载文件夹")
            self.assertEqual(first.status, "done")
            self.assertTrue(first.recorded)
            self.assertEqual(first.flow_id, flow_name("打开 Finder 的下载文件夹"))

            flows = memory.recall_flow(name=flow_name("打开 Finder 的下载文件夹"), touch=False)
            self.assertEqual(len(flows), 1)
            flow = flows[0]
            self.assertEqual(flow.app, "Finder")
            self.assertEqual(flow.description, "打开 Finder 的下载文件夹")
            self.assertEqual(flow.states, ("s0", "s1", "s2"))
            self.assertEqual(len(flow.transitions), 2)
            self.assertEqual(flow.transitions[0].src, "s0")
            self.assertEqual(flow.transitions[0].dst, "s1")
            first_step = json.loads(flow.transitions[0].action)
            self.assertEqual(first_step, {"action": "open", "app": "Finder"})
            second_step = json.loads(flow.transitions[1].action)
            self.assertEqual(second_step["action"], "click")
            self.assertEqual(second_step["target"], "下载")
            self.assertIn("下载", flow.transitions[1].expect)
            self.assertEqual(flow.preconditions, ("app:Finder",))

    def test_second_run_replays_from_lane_one_and_reuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = self._memory(tmp)
            library = SkyfallMemoryLibrary(memory)
            first = SkyfallAgent(DemoDevice(), library=library).run("打开 Finder 的下载文件夹")
            self.assertTrue(first.recorded)
            second = SkyfallAgent(DemoDevice(), library=library).run("打开 Finder 的下载文件夹")
            self.assertEqual(second.status, "done")
            self.assertTrue(second.reused)
            self.assertFalse(second.recorded)
            self.assertEqual(second.plan_source, "memory")
            self.assertEqual(second.flow_id, first.flow_id)
            flow = memory.recall_flow(name=flow_name("打开 Finder 的下载文件夹"),
                                      touch=False)[0]
            self.assertEqual(flow.uses, 1)

    def test_open_library_defaults_to_the_memory_layer(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            previous = os.environ.get("SKYDIVE_MEMORY_DB")
            os.environ["SKYDIVE_MEMORY_DB"] = str(Path(tmp) / "memory.sqlite3")
            try:
                library = open_library()
                self.assertIsInstance(library, SkyfallMemoryLibrary)
            finally:
                if previous is None:
                    os.environ.pop("SKYDIVE_MEMORY_DB", None)
                else:
                    os.environ["SKYDIVE_MEMORY_DB"] = previous

    def test_replay_reuses_pins_and_reads_one_tree_less(self):
        plan = Plan([PlanStep("open", app="Finder"),
                     PlanStep("click", target="下载"),
                     PlanStep("click", target="文稿")], source="script")
        with tempfile.TemporaryDirectory() as tmp:
            memory = self._memory(tmp)
            library = SkyfallMemoryLibrary(memory)
            fresh = SkyfallAgent(DemoDevice(), planner=ScriptPlanner(plan),
                                 library=library).run("memory two clicks")
            self.assertEqual(fresh.status, "done")
            self.assertEqual(fresh.reads, 10)   # 4 + settle polls after each click
            self.assertEqual([s.get("by") for s in fresh.steps], ["direct", "pruner", "pruner"])
            self.assertEqual(fresh.pins_learned, 2)

            class ExplodingPlanner:
                def plan(self, instruction, prefix=""):
                    raise AssertionError("the planner must not be called on a flow hit")

            replay = SkyfallAgent(DemoDevice(), planner=ExplodingPlanner(),
                                  library=library).run("memory two clicks")
            self.assertEqual(replay.status, "done")
            self.assertTrue(replay.reused)
            self.assertEqual(replay.plan_source, "memory")
            self.assertEqual(replay.reads, 3)
            self.assertEqual(replay.pins_reused, 2)
            self.assertEqual([s.get("by") for s in replay.steps], ["direct", "pin", "pin"])
            self.assertTrue(all(s.get("verified") for s in replay.steps))

    def test_stale_pin_falls_back_to_the_loop_and_still_completes(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = self._memory(tmp)
            library = SkyfallMemoryLibrary(memory)
            first = SkyfallAgent(DemoDevice(), library=library).run("打开 Finder 的下载文件夹")
            self.assertEqual(first.status, "done")
            memory.remember_pin("Finder", "*", role="button", label="下载",
                                rect=(0, 0, 1, 1), ts=9_999_999_999.0)
            second = SkyfallAgent(DemoDevice(), library=library).run("打开 Finder 的下载文件夹")
            self.assertEqual(second.status, "done")
            self.assertTrue(second.reused)
            self.assertEqual(second.pins_reused, 0)
            self.assertEqual([s.get("by") for s in second.steps], ["direct", "pruner"])
            self.assertGreaterEqual(second.reads, 3)

    def test_session_summary_is_written_and_prefix_returned_next_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = self._memory(tmp)
            library = SkyfallMemoryLibrary(memory)
            first = SkyfallAgent(DemoDevice(), library=library).run("打开 Finder 的下载文件夹")
            second = SkyfallAgent(DemoDevice(), library=library).run("打开 Finder 的下载文件夹")
            summaries = memory.recall_summary(limit=5)
            self.assertEqual(len(summaries), 2)
            self.assertTrue(all(3 <= len(s.lines) <= 5 for s in summaries))
            self.assertEqual(first.summary_id, summaries[-1].session_id)
            self.assertEqual(second.summary_id, summaries[0].session_id)
            self.assertIn("## Recent sessions", second.memory_prefix)
            self.assertIn(first.summary_id, second.memory_prefix)
            self.assertIn("打开 Finder 的下载文件夹", second.memory_prefix)
            self.assertLessEqual(len(second.memory_prefix.encode()), 4096)

    def test_memory_prefix_reaches_the_model_prompt(self):
        prompts = []
        reply = json.dumps({"steps": [{"action": "open", "app": "Finder"}]})

        def complete(prompt):
            prompts.append(prompt)
            return reply

        with tempfile.TemporaryDirectory() as tmp:
            memory = self._memory(tmp)
            memory.remember_summary("sess-0", ["task: earlier task", "outcome: done"])
            agent = SkyfallAgent(DemoDevice(), planner=ModelPlanner(complete),
                                 library=SkyfallMemoryLibrary(memory))
            result = agent.run("open Finder")
        self.assertEqual(result.status, "done")
        self.assertIn("task: earlier task", prompts[0])
        self.assertIn("# Skydive memory", result.memory_prefix)

    def test_task_state_and_prefs_are_wired_into_the_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = self._memory(tmp)
            memory.set_pref("tone", "short answers", ts=1)
            library = SkyfallMemoryLibrary(memory)
            result = SkyfallAgent(DemoDevice(), library=library).run("打开 Finder 的下载文件夹")
            self.assertEqual(result.status, "done")
            task = memory.recall_task(result.summary_id)
            self.assertIsNotNone(task)
            self.assertEqual(task.goal, "打开 Finder 的下载文件夹")
            self.assertEqual(task.status, "done")
            self.assertEqual(task.committed_step, len(result.steps))
            self.assertEqual(task.created_at <= task.updated_at, True)
            self.assertIn("[global] tone: short answers", result.memory_prefix)

    def test_ambiguous_pin_is_not_clicked(self):
        tree = [Element("row", "下载", 10, 10, 40, 20, "code"),
                Element("row", "下载", 90, 90, 40, 20, "code")]
        pin = {"role": "row", "label": "下载", "path": (), "rect": (500, 500, 1, 1)}
        self.assertIsNone(SkyfallAgent._match_pin(pin, tree))
        pinned = {**pin, "rect": (90, 90, 40, 20)}
        self.assertEqual(SkyfallAgent._match_pin(pinned, tree).x, 90)

    def test_cross_session_new_process_sees_previous_summary(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "SKYDIVE_MEMORY_DB": str(Path(tmp) / "memory.sqlite3")}
            instr = "打开 Finder 的下载文件夹"
            runs = []
            for _ in range(2):
                proc = subprocess.run(
                    [sys.executable, "-m", "harness.skyfall_agent", instr, "--json"],
                    cwd=ROOT, capture_output=True, text=True, timeout=120, env=env)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                runs.append(json.loads(proc.stdout))
            self.assertFalse(runs[0]["reused"])
            self.assertTrue(runs[0]["recorded"])
            self.assertTrue(runs[1]["reused"])
            self.assertEqual(runs[1]["plan_source"], "memory")
            self.assertEqual(runs[1]["reads"], 2)
            self.assertEqual(runs[1]["pins_reused"], 1)
            self.assertIn("## Recent sessions", runs[1]["memory_prefix"])
            self.assertIn(runs[0]["summary_id"], runs[1]["memory_prefix"])
            self.assertIn(instr, runs[1]["memory_prefix"])
            self.assertNotEqual(runs[0]["summary_id"], runs[1]["summary_id"])


# ------------------------------------------------------------------ policy


class PolicyTests(unittest.TestCase):
    def test_element_policy_uses_cua_policy_first(self):
        tree = [Element("button", "Approve", 100, 300, 120, 40, "code"),
                Element("button", "Delete", 420, 300, 120, 40, "code")]
        choice = ElementPolicy().choose("Click the Delete button.", tree)
        self.assertIsNotNone(choice.element)
        self.assertEqual(choice.element.label, "Delete")
        self.assertEqual(choice.by, "pruner")
        self.assertEqual(choice.calls, 0)

    def test_cjk_label_is_resolved_by_the_pruner_and_ties_stay_refused(self):
        tree = [Element("row", "下载", 10, 124, 160, 24, "code"),
                Element("row", "文稿", 10, 152, 160, 24, "code")]
        choice = ElementPolicy().choose("下载", tree)
        self.assertEqual(choice.element.label, "下载")
        self.assertEqual(choice.by, "pruner")
        self.assertEqual(choice.calls, 0)
        self.assertIn("only candidate", choice.detail)

        tied = [Element("row", "下载", 10, 124, 160, 24, "code"),
                Element("row", "下载", 10, 152, 160, 24, "code")]
        picked = ElementPolicy().choose("下载", tied)
        self.assertEqual(picked.element.y, 124)
        self.assertIn("top-most", picked.detail)

        prefix_tie = [Element("row", "下载设置", 10, 124, 160, 24, "code"),
                      Element("row", "下载历史", 10, 152, 160, 24, "code")]
        refused = ElementPolicy().choose("下载", prefix_tie)
        self.assertIsNone(refused.element)
        self.assertIn("ambiguous", refused.detail)

        role_broken_tie = [Element("text", "下载", 10, 10, 160, 24, "code"),
                           Element("row", "下载", 10, 124, 160, 24, "code")]
        picked = ElementPolicy().choose("下载", role_broken_tie)
        self.assertEqual(picked.element.role, "row")

    def test_mirrored_label_in_two_windows_prefers_the_frontmost(self):
        tree = [
            Element("text", "绿色", 341, 806, 113, 18, "ax", 1.0,
                    {"window_index": 1, "path": (0, 0, 0, 18, 0, 0)}),
            Element("text", "绿色", 341, 806, 113, 18, "ax", 1.0,
                    {"window_index": 0, "path": (0, 0, 0, 18, 0, 0)}),
        ]
        choice = ElementPolicy().choose("绿色", tree)
        self.assertIsNotNone(choice.element)
        self.assertEqual(choice.element.meta["window_index"], 0)
        self.assertIn("frontmost", choice.detail)

    def test_identical_label_inside_one_window_takes_the_top_most_row(self):
        same_window = [
            Element("text", "绿色", 341, 806, 113, 18, "ax", 1.0,
                    {"window_index": 0, "path": (0, 0, 0, 18, 0, 0)}),
            Element("text", "绿色", 341, 900, 113, 18, "ax", 1.0,
                    {"window_index": 0, "path": (0, 0, 0, 19, 0, 0)}),
        ]
        choice = ElementPolicy().choose("绿色", same_window)
        self.assertIsNotNone(choice.element)
        self.assertEqual(choice.element.y, 806)
        self.assertIn("top-most", choice.detail)

        different_places = [
            Element("text", "绿色", 341, 806, 113, 18, "ax", 1.0,
                    {"window_index": 0, "path": (0, 0, 0, 18, 0, 0)}),
            Element("text", "绿色", 341, 806, 113, 18, "ax", 1.0,
                    {"window_index": 1, "path": (0, 0, 0, 3, 0, 7)}),
        ]
        choice = ElementPolicy().choose("绿色", different_places)
        self.assertIsNotNone(choice.element)
        self.assertEqual(choice.element.meta["window_index"], 0)

    def test_two_files_with_one_name_stay_refused(self):
        tree = [Element("image", "alpha.txt", 40, 80, 72, 72, "ax",
                        meta={"actions": ["AXOpen"]}),
                Element("image", "alpha.txt", 140, 80, 72, 72, "ax",
                        meta={"actions": ["AXOpen"]})]
        choice = ElementPolicy().choose("alpha.txt", tree)
        self.assertIsNone(choice.element)
        self.assertIn("ambiguous", choice.detail)

    def test_finder_file_icon_resolves_through_the_element_adapter(self):
        tree = [Element("window", "skyfall-eval", 0, 0, 900, 600, "code"),
                Element("image", "alpha.txt", 40, 80, 72, 72, "ax",
                        meta={"actions": ["AXOpen", "AXPress"]})]
        choice = ElementPolicy().choose("alpha.txt", tree)
        self.assertIsNotNone(choice.element)
        self.assertEqual(choice.element.label, "alpha.txt")
        self.assertEqual(choice.by, "pruner")

    def test_editable_area_tie_prefers_focus_then_frontmost_then_largest(self):
        tree = [Element("editor", "editable area", 40, 100, 600, 320, "code",
                        meta={"window_index": 1}),
                Element("editor", "editable area", 260, 100, 600, 320, "code",
                        meta={"window_index": 0})]
        choice = ElementPolicy().choose("focus editable area", tree)
        self.assertEqual(choice.element.x, 260)
        tree[1].meta["focused"] = True
        choice = ElementPolicy().choose("focus editable area", tree)
        self.assertEqual(choice.element.x, 260)
        both = [Element("editor", "editable area", 40, 100, 900, 500, "code",
                        meta={"window_index": 1, "focused": True}),
                Element("editor", "editable area", 260, 100, 300, 200, "code",
                        meta={"window_index": 0, "focused": True})]
        # Both focused is not decisive: the frontmost window still decides.
        choice = ElementPolicy().choose("focus editable area", both)
        self.assertEqual(choice.element.x, 260)

    def test_editable_area_without_a_tie_break_stays_refused(self):
        tree = [Element("editor", "editable area", 40, 100, 600, 320, "code"),
                Element("editor", "editable area", 40, 100, 600, 320, "code")]
        choice = ElementPolicy().choose("focus editable area", tree)
        self.assertIsNone(choice.element)
        self.assertIn("does not say which", choice.detail)

    def test_editable_area_resolves_by_role_when_the_editor_is_labelled_with_its_text(self):
        tree = [Element("editor", "Wave4 line one", 40, 100, 600, 320, "ax",
                        meta={"window_index": 0, "path": (0, 0, 1)}),
                Element("text", "Edited", 10, 10, 50, 20, "ax"),
                Element("text", "scratch.txt", 10, 30, 80, 20, "ax")]
        choice = ElementPolicy().choose("editable area", tree)
        self.assertIsNotNone(choice.element)
        self.assertEqual(choice.element.role, "editor")
        self.assertEqual(choice.element.label, "Wave4 line one")
        self.assertIn("by role", choice.detail)
        choice = ElementPolicy().choose("focus editable area", tree)
        self.assertEqual(choice.element.role, "editor")

    def test_editable_role_fallback_prefers_focus_then_frontmost_and_refuses_ties(self):
        same = Element("editor", "alpha", 40, 100, 600, 320, "ax",
                       meta={"window_index": 0})
        other = Element("editor", "beta", 260, 100, 600, 320, "ax",
                        meta={"window_index": 1, "focused": True})
        choice = ElementPolicy().choose("editable area", [same, other])
        self.assertEqual(choice.element.label, "beta")
        other.meta["focused"] = False
        choice = ElementPolicy().choose("editable area", [same, other])
        self.assertEqual(choice.element.label, "alpha")
        tied = [Element("editor", "alpha", 40, 100, 600, 320, "ax",
                        meta={"window_index": 0}),
                Element("editor", "beta", 40, 100, 600, 320, "ax",
                        meta={"window_index": 0})]
        refused = ElementPolicy().choose("editable area", tied)
        self.assertIsNone(refused.element)
        self.assertIn("ambiguous", refused.detail)

    def test_missing_label_refuses(self):
        tree = [Element("row", "桌面", 10, 124, 160, 24, "code"),
                Element("row", "文稿", 10, 152, 160, 24, "code")]
        choice = ElementPolicy().choose("下载", tree)
        self.assertIsNone(choice.element)


# --------------------------------------------------------------------- cli


class CliTests(unittest.TestCase):
    def test_cli_offline_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            flows = Path(tmp) / "flows.jsonl"
            proc = subprocess.run(
                [sys.executable, "-m", "harness.skyfall_agent",
                 "打开 Finder 的下载文件夹", "--json", "--flows", str(flows)],
                cwd=ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["status"], "done")
            self.assertTrue(payload["recorded"])
            self.assertEqual(len(payload["steps"]), 2)
            self.assertTrue(flows.exists())

    def test_cli_offline_unplanned_exits_nonzero(self):
        proc = subprocess.run(
            [sys.executable, "-m", "harness.skyfall_agent",
             "explain quantum mechanics", "--flows", "none"],
            cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("unplanned", proc.stdout)


# ------------------------------------------------------------- screen lock


class ScreenLockTests(unittest.TestCase):
    def test_lock_is_exclusive_and_released(self):
        import time
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "screen.lock"
            with screen_lock(path, timeout=1.0):
                other = path.open("a+")
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                other.close()
            with screen_lock(path, timeout=1.0):
                pass

    def test_lock_times_out_when_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "screen.lock"
            holder = path.open("a+")
            fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                with self.assertRaises(TimeoutError):
                    with screen_lock(path, timeout=0.1, poll=0.01):
                        pass
            finally:
                fcntl.flock(holder.fileno(), fcntl.LOCK_UN)
                holder.close()


# ------------------------------------------------------ window binding


class FakeBoundDriver:
    def __init__(self):
        self.front = "Finder"
        self.calls = []

    def frontmost(self):
        return self.front

    def elements(self, **kw):
        self.calls.append(("elements", kw))
        return [Element("button", "back", 1, 1, 10, 10, "ax")]

    def activate(self, app, **kw):
        self.calls.append(("activate", app, kw))
        return {"app": app, "frontmost": True}

    def act(self, action, element=None, text=""):
        return {"did": "executed", "action": action}


class MenuPreviewDevice(DemoDevice):
    """A Preview whose window tree has no markup control; only the View menu does."""

    def __init__(self):
        super().__init__()
        self.app = "Preview"
        self.markup = False

    def observe(self):
        out = [Element("window", "skyfall-preview-lab.png", 0, 0, 400, 30, "code"),
               Element("menubutton", "View", 10, 5, 40, 20, "code")]
        if self.markup:
            out.append(Element("button", "Sign", 60, 5, 30, 20, "code"))
        return out

    def menu_elements(self):
        return [Element("menuitem", "Show Markup Toolbar", 0, 0, 0, 0, "ax", 1.0,
                        {"menu": True})]

    def act(self, action, element=None, text=""):
        if action in ("click", "press") and element is not None \
                and element.label == "Show Markup Toolbar":
            self.markup = not self.markup
            self.actions.append({"action": action, "target": element.label, "text": text})
            return {"did": "executed", "action": action}
        return super().act(action, element, text)


class MenuFallbackTests(unittest.TestCase):
    def test_a_click_the_window_tree_cannot_answer_falls_back_to_the_menu_bar(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = MenuPreviewDevice()
            plan = Plan([PlanStep("click", "Markup",
                                  alternatives=["Show Markup Toolbar", "标记"])],
                        source="script")
            agent = SkyfallAgent(device, planner=ScriptPlanner(plan),
                                 library=JsonlFlowLibrary(Path(tmp) / "flows.jsonl"))
            result = agent.run("show the markup toolbar")
            self.assertEqual(result.status, "done", result.reason)
            self.assertEqual(result.steps[0]["target"]["role"], "menuitem")
            self.assertTrue(device.markup)
            self.assertEqual(device.actions[-1]["target"], "Show Markup Toolbar")

    def test_preferences_query_finds_the_renamed_settings_menu_item(self):
        class SettingsDevice(MenuPreviewDevice):
            def menu_elements(self):
                return [Element("menuitem", "Settings…", 0, 0, 0, 0, "ax", 1.0,
                                {"menu": True})]

            def act(self, action, element=None, text=""):
                if action in ("click", "press") and element is not None \
                        and element.label == "Settings…":
                    self.markup = True
                return super().act(action, element, text)

        with tempfile.TemporaryDirectory() as tmp:
            device = SettingsDevice()
            plan = Plan([PlanStep("click", "Preferences…")], source="script")
            agent = SkyfallAgent(device, planner=ScriptPlanner(plan),
                                 library=JsonlFlowLibrary(Path(tmp) / "flows.jsonl"))
            result = agent.run("open Finder preferences")
            self.assertEqual(result.status, "done", result.reason)
            self.assertEqual(device.actions[-1]["target"], "Settings…")

    def test_a_plan_that_leaves_no_visible_effect_is_not_done(self):
        class NoopMenu(MenuPreviewDevice):
            def act(self, action, element=None, text=""):
                if element is not None and element.label == "Show Markup Toolbar":
                    return {"did": "executed", "action": action}
                return super().act(action, element, text)

        with tempfile.TemporaryDirectory() as tmp:
            device = NoopMenu()
            plan = Plan([PlanStep("click", "Markup",
                                  alternatives=["Show Markup Toolbar"])], source="script")
            agent = SkyfallAgent(device, planner=ScriptPlanner(plan),
                                 library=JsonlFlowLibrary(Path(tmp) / "flows.jsonl"))
            result = agent.run("show the markup toolbar")
            self.assertEqual(result.status, "unconfirmed", result.reason)
            self.assertIn("outcome unconfirmed", result.reason)

    def test_an_unconfirmed_outcome_asks_the_planner_for_the_missing_step(self):
        class NoopMenu(MenuPreviewDevice):
            def act(self, action, element=None, text=""):
                if element is not None and element.label == "Show Markup Toolbar":
                    return {"did": "executed", "action": action}
                return super().act(action, element, text)

        class RepairPlanner(ScriptPlanner):
            def __init__(self, plan):
                super().__init__(plan)
                self.asked = 0

            def replan(self, instruction, plan, index, failure):
                self.asked += 1
                if self.asked > 1:
                    return None
                return Plan([PlanStep("click", "Markup",
                                      alternatives=["Show Markup Toolbar"])],
                            source="model:replan")

        with tempfile.TemporaryDirectory() as tmp:
            device = NoopMenu()
            planner = RepairPlanner(Plan([PlanStep("click", "Markup",
                                                   alternatives=["Show Markup Toolbar"])],
                                         source="script"))
            agent = SkyfallAgent(device, planner=planner,
                                 library=JsonlFlowLibrary(Path(tmp) / "flows.jsonl"))
            result = agent.run("show the markup toolbar")
            self.assertGreaterEqual(planner.asked, 1)
            self.assertEqual(result.status, "unconfirmed", result.reason)

    def test_driver_device_routes_a_menu_click_to_axpress(self):
        class MenuBoundDriver(FakeBoundDriver):
            def act(self, action, element=None, text=""):
                self.calls.append(("act", action,
                                   None if element is None else element.label))
                return {"did": "executed", "action": action}

        driver = MenuBoundDriver()
        device = DriverDevice(driver)
        menu_item = Element("menuitem", "Show Markup Toolbar", 0, 0, 0, 0, "ax", 1.0,
                            {"menu": True})
        device.act("click", menu_item)
        self.assertEqual(driver.calls[-1], ("act", "press", "Show Markup Toolbar"))
        device.act("click", Element("button", "View", 1, 1, 10, 10, "ax"))
        self.assertEqual(driver.calls[-1], ("act", "click", "View"))


class ClippedRowDevice(DemoDevice):
    """A sidebar row whose pointer click misses; AXPress reaches it."""

    def __init__(self):
        super().__init__()
        self.app = "System Settings"
        self.pane = "Appearance"

    def observe(self):
        out = [Element("window", "System Settings", 0, 0, 400, 30, "code"),
               Element("button", "General", 10, 5, 60, 20, "ax", 1.0,
                       {"actions": ["AXPress"]})]
        if self.pane == "General":
            out.append(Element("button", "About", 10, 40, 60, 20, "ax", 1.0,
                               {"actions": ["AXPress"]}))
        return out

    def act(self, action, element=None, text=""):
        if action == "press" and element is not None and element.label == "General":
            self.pane = "General"
            self.actions.append({"action": action, "target": element.label})
            return {"did": "executed", "action": action}
        return super().act(action, element, text)


class PressFallbackTests(unittest.TestCase):
    def test_a_pointer_click_that_changes_nothing_falls_back_to_axpress(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = ClippedRowDevice()
            plan = Plan([PlanStep("click", "General")], source="script")
            agent = SkyfallAgent(device, planner=ScriptPlanner(plan),
                                 library=JsonlFlowLibrary(Path(tmp) / "flows.jsonl"))
            result = agent.run("show General")
            self.assertEqual(result.status, "done", result.reason)
            self.assertTrue(result.steps[0]["verified"])
            self.assertIn("AXPress", result.steps[0]["reason"])
            self.assertEqual(device.pane, "General")
            self.assertEqual(device.actions[-1]["action"], "press")


class WindowBindingTests(unittest.TestCase):
    def test_observe_reads_the_bound_window_of_the_front_app(self):
        driver = FakeBoundDriver()
        device = DriverDevice(driver, window_bindings={"Finder": "skyfall-eval"})
        device.observe()
        self.assertEqual(driver.calls[-1], ("elements", {"window": "skyfall-eval"}))

    def test_observe_stays_unbound_for_another_app(self):
        driver = FakeBoundDriver()
        driver.front = "TextEdit"
        device = DriverDevice(driver, window_bindings={"Finder": "skyfall-eval"})
        device.observe()
        self.assertEqual(driver.calls[-1], ("elements", {}))

    def test_activate_passes_the_bound_window(self):
        driver = FakeBoundDriver()
        device = DriverDevice(driver, window_bindings={"Finder": "skyfall-eval"})
        device.activate("Finder")
        self.assertEqual(driver.calls[-1],
                         ("activate", "Finder", {"window": "skyfall-eval"}))

    def test_activate_falls_back_for_drivers_without_window_support(self):
        class OldDriver(FakeBoundDriver):
            def activate(self, app):
                self.calls.append(("activate", app, {}))
                return {"app": app, "frontmost": True}

        driver = OldDriver()
        device = DriverDevice(driver, window_bindings={"Finder": "skyfall-eval"})
        self.assertTrue(device.activate("Finder")["frontmost"])
        self.assertEqual(driver.calls[-1], ("activate", "Finder", {}))

    def test_window_cli_values_are_app_equals_title(self):
        self.assertEqual(
            parse_window_bindings(["Finder=skyfall-eval", "TextEdit=scratch.txt"]),
            {"Finder": "skyfall-eval", "TextEdit": "scratch.txt"})
        with self.assertRaises(ValueError):
            parse_window_bindings(["Finder"])


class PermissionCardSafari(DemoDevice):
    """Safari whose notification permission card only answers a settled click.

    `dismiss_on_click=2` models the measured race: the first click lands while
    the card is still animating in and does nothing; the click after the
    settle wait dismisses it. `99` never dismisses and must fail without
    closing the card with Escape.
    """

    def __init__(self, *, dismiss_on_click: int = 2):
        super().__init__()
        self.app = "Safari"
        self.card = False
        self.clicks = 0
        self.dismiss_on_click = dismiss_on_click
        self.escaped = False

    def observe(self):
        out = [Element("window", "Skyfall Safari Lab", 100, 100, 700, 400, "code"),
               Element("button", "Ask notifications", 229, 167, 103, 19, "code",
                       meta={"actions": ["AXPress"]})]
        if self.card:
            out += [
                Element("sheet", "Safari", 200, 200, 400, 120, "code"),
                Element("text", "This website would like to send you notifications "
                                "in Notification Center.", 220, 220, 300, 30, "code"),
                Element("button", "Don’t Allow", 229, 300, 90, 24, "code",
                        meta={"actions": ["AXPress"]}),
                Element("button", "Allow", 330, 300, 60, 24, "code",
                        meta={"actions": ["AXPress"]}),
            ]
        return out

    def act(self, action, element=None, text=""):
        label = None if element is None else element.label
        if action == "click" and label == "Ask notifications":
            self.actions.append({"action": "click", "target": label, "text": text})
            self.card = True
            return {"did": "clicked", "label": label}
        if action == "click" and label == "Don’t Allow":
            self.actions.append({"action": "click", "target": label, "text": text})
            self.clicks += 1
            if self.clicks >= self.dismiss_on_click:
                self.card = False
            return {"did": "clicked", "label": label}
        if action == "key" and text == "escape":
            self.actions.append({"action": "key", "target": None, "text": text})
            self.escaped = True
            self.card = False
            return {"did": "key", "combo": text}
        return super().act(action, element, text)


class SettlingKeySafari(DemoDevice):
    """Safari whose cmd+l focus change shows up only on the read after a lag."""

    def __init__(self):
        super().__init__()
        self.app = "Safari"
        self.reads = 0

    def observe(self):
        self.reads += 1
        focused = self.reads >= 3
        return [
            Element("window", "Skyfall Safari Lab", 100, 100, 700, 400, "code"),
            Element("field", "smart search field", 100, 120, 300, 24, "code",
                    meta={"focused": focused}),
        ]

    def act(self, action, element=None, text=""):
        if action == "key":
            self.actions.append({"action": "key", "target": None, "text": text})
            return {"did": "key", "combo": text}
        return super().act(action, element, text)


class SelectedFinder(DemoDevice):
    """Finder whose list item is already selected; a click changes nothing."""

    def __init__(self):
        super().__init__()
        self.app = "Finder"

    def observe(self):
        return [
            Element("window", "Finder — 下载", 0, 0, 400, 24, "code"),
            Element("row", "下载", 10, 40, 160, 24, "code", meta={"selected": True}),
            Element("cell", "gamma.txt", 220, 40, 240, 24, "code",
                    meta={"selected": True}),
        ]

    def act(self, action, element=None, text=""):
        if action == "click":
            self.actions.append({"action": "click",
                                 "target": None if element is None else element.label,
                                 "text": text})
            return {"did": "clicked"}
        return super().act(action, element, text)


class MenuChurnDevice(DemoDevice):
    """A click whose only tree change is a menu opening in another window."""

    def __init__(self):
        super().__init__()
        self.app = "Finder"
        self.menu_open = False

    def observe(self):
        out = [Element("window", "Finder", 0, 0, 400, 30, "code"),
               Element("button", "Use as Defaults", 10, 40, 120, 22, "ax", 1.0,
                       {"actions": ["AXPress"], "window_index": 0})]
        if self.menu_open:
            out.append(Element("menuitem", "Size", 500, 60, 80, 20, "ax", 1.0,
                               {"window_index": 5}))
        return out

    def act(self, action, element=None, text=""):
        if action in ("click", "press") and element is not None:
            self.menu_open = True
            self.actions.append({"action": action, "target": element.label})
            return {"did": "clicked"}
        return super().act(action, element, text)


class ToggleMenuDevice(MenuPreviewDevice):
    """Finder whose View menu offers the opposite of the requested Show/Hide item."""

    def __init__(self):
        super().__init__()
        self.app = "Finder"
        self.pathbar = True

    def observe(self):
        out = [Element("window", "Recents", 0, 0, 400, 30, "code")]
        if self.pathbar:
            out.append(Element("text", "Macintosh HD > Users > huyan00", 0, 30, 300, 16, "code"))
        return out

    def menu_elements(self):
        label = "Hide Path Bar" if self.pathbar else "Show Path Bar"
        return [Element("menuitem", label, 0, 0, 0, 0, "ax", 1.0, {"menu": True})]

    def act(self, action, element=None, text=""):
        if element is not None and element.label in ("Hide Path Bar", "Show Path Bar") \
                and action in ("click", "press"):
            self.pathbar = not self.pathbar
            self.actions.append({"action": action, "target": element.label})
            return {"did": "executed", "action": action}
        return super().act(action, element, text)


class MenuToggleTests(unittest.TestCase):
    def test_a_show_query_on_an_offering_hide_menu_toggles_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = ToggleMenuDevice()
            plan = Plan([PlanStep("click", "Show Path Bar")], source="script")
            agent = SkyfallAgent(device, planner=ScriptPlanner(plan),
                                 library=JsonlFlowLibrary(Path(tmp) / "flows.jsonl"))
            agent.run("show the path bar")
            self.assertTrue(device.pathbar)
            self.assertEqual([a["target"] for a in device.actions],
                             ["Hide Path Bar", "Show Path Bar"])

    def test_the_requested_item_is_pressed_once_when_it_is_offered(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = ToggleMenuDevice()
            device.pathbar = False
            plan = Plan([PlanStep("click", "Show Path Bar")], source="script")
            agent = SkyfallAgent(device, planner=ScriptPlanner(plan),
                                 library=JsonlFlowLibrary(Path(tmp) / "flows.jsonl"))
            result = agent.run("show the path bar")
            self.assertEqual(result.status, "done", result.reason)
            self.assertTrue(device.pathbar)
            self.assertEqual([a["target"] for a in device.actions], ["Show Path Bar"])


class RightClickTests(unittest.TestCase):
    def test_a_right_click_hint_sends_a_right_click(self):
        device = DemoDevice()
        device.app = "Finder"
        device.observe = lambda: [Element("window", "Finder", 0, 0, 400, 30, "code"),
                                  Element("image", "031-tag-me.txt", 40, 80, 72, 72, "code")]
        agent = SkyfallAgent(device, planner=ScriptPlanner(Plan(
            [PlanStep("click", target="031-tag-me.txt (right-click)")], source="script")),
            library=None)
        agent._run_step(PlanStep("click", target="031-tag-me.txt (right-click)"))
        self.assertEqual(device.actions[-1]["action"], "rightclick")

    def test_a_double_click_hint_sends_a_double_click(self):
        device = DemoDevice()
        device.app = "Finder"
        device.observe = lambda: [Element("window", "Finder", 0, 0, 400, 30, "code"),
                                  Element("image", "kinbench", 40, 80, 72, 72, "code")]
        agent = SkyfallAgent(device, planner=ScriptPlanner(Plan(
            [PlanStep("click", target="kinbench (double-click)")], source="script")),
            library=None)
        agent._run_step(PlanStep("click", target="kinbench (double-click)"))
        self.assertEqual(device.actions[-1]["action"], "doubleclick")


class LabelAliasTests(unittest.TestCase):
    def test_chinese_ui_labels_become_english_queries(self):
        from harness.skyfall_agent import label_aliases
        self.assertEqual(label_aliases("\u91cd\u65b0\u547d\u540d 3 \u4e2a\u9879\u76ee\u2026"),
                         ["Rename 3 Items\u2026", "Rename 3 Items"])
        self.assertEqual(label_aliases("\u7ea2\u8272"), ["Red"])
        self.assertEqual(label_aliases("Rename"), [])
        step = PlanStep("click", target="\u6807\u7b7e")
        self.assertIn("Tags", step.queries())
        self.assertEqual(step.queries()[0], "\u6807\u7b7e")


class PlannerGatewayTests(unittest.TestCase):
    def test_planner_call_gives_up_within_its_deadline(self):
        import time as _time
        from unittest import mock
        from harness.skyfall_agent import magpie_complete

        def hang(req, timeout=None):
            raise OSError("timed out")

        with mock.patch("urllib.request.urlopen", side_effect=hang):
            complete = magpie_complete("primary", timeout=1.0, retries=4,
                                       deadline=3.0, backoff=0.01)
            t0 = _time.monotonic()
            with self.assertRaises(RuntimeError) as ctx:
                complete("hi")
            self.assertLess(_time.monotonic() - t0, 6.0)
            self.assertIn("gave up", str(ctx.exception))

    def test_planner_falls_back_to_the_second_model(self):
        from unittest import mock
        from harness.skyfall_agent import magpie_complete

        seen = []

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"choices": [{"message": {
                    "content": "{\"steps\": []}"}}]}).encode()

        def fake(req, timeout=None):
            model = json.loads(req.data.decode())["model"]
            seen.append(model)
            if model == "primary":
                raise OSError("timed out")
            return Resp()

        with mock.patch("urllib.request.urlopen", side_effect=fake):
            complete = magpie_complete("primary", timeout=1.0, retries=2, deadline=10.0,
                                       fallback_model="backup", backoff=0.01)
            out = complete("hi")
        self.assertEqual(seen, ["primary", "backup"])
        self.assertIn("steps", out)


class HardSuiteFixTests(unittest.TestCase):
    def test_a_click_on_an_already_selected_item_verifies_as_a_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            planner = ScriptPlanner(Plan(source="script", steps=[
                PlanStep("click", target="gamma.txt")]))
            result = SkyfallAgent(SelectedFinder(), planner=planner,
                                  library=_library(tmp), clock=FakeClock()).run(
                                      "select gamma")
            self.assertEqual(result.status, "done", result.reason)
            self.assertIn("already selected", result.steps[0]["reason"])

    def test_a_click_verified_only_by_a_menu_closing_is_not_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = MenuChurnDevice()
            planner = ScriptPlanner(Plan(source="script", steps=[
                PlanStep("click", target="Use as Defaults")]))
            result = SkyfallAgent(device, planner=planner, library=_library(tmp),
                                  clock=FakeClock()).run("use the defaults")
            self.assertEqual(result.status, "failed", result.reason)
            self.assertIn("tree changed elsewhere", result.reason)

    def test_state_verdict_reads_the_element_not_the_tree(self):
        from harness.skyfall_agent import _selection_noop, _state_verdict
        before = [Element("row", "Applications", 10, 40, 160, 24, "code")]
        after = [Element("row", "Applications", 10, 40, 160, 24, "code",
                         meta={"selected": True})]
        verdict = _state_verdict(before, after, before[0])
        self.assertIsNotNone(verdict)
        self.assertTrue(verdict.changed)
        self.assertIn("selected", verdict.reason)
        self.assertIsNone(_state_verdict(before, list(before), before[0]))

        selected = [Element("row", "Applications", 10, 40, 160, 24, "code",
                            meta={"selected": True})]
        noop = _selection_noop(selected, list(selected), selected[0])
        self.assertIsNotNone(noop)
        self.assertIn("already selected", noop.reason)

    def test_planner_capital_letter_after_a_modifier_is_not_shift(self):
        from harness.skyfall_agent import _coerce_step_dict
        self.assertEqual(_coerce_step_dict({"action": "key", "text": "Cmd+J"})["text"],
                         "cmd+j")
        self.assertEqual(_coerce_step_dict({"action": "key", "text": "\u2318J"})["text"],
                         "cmd+j")
        self.assertEqual(_coerce_step_dict({"action": "key", "text": "Cmd+Shift+S"})["text"],
                         "cmd+shift+S")

    def test_ime_spaced_read_back_still_counts_as_landed(self):
        from harness.driver import _text_landed
        self.assertTrue(_text_landed("skyfall", "s k y fa l l"))
        self.assertFalse(_text_landed("skyfall", "skylab"))
        device = DemoDevice()
        device.document = True
        device.editor_text = "s k y fa l l"
        check = device.verify_typed(
            Element("editor", "editable area", 0, 0, 1, 1, "code"), "skyfall")
        self.assertTrue(check["ok"])

    def test_a_key_whose_tree_change_lags_verifies_on_the_settle_re_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = SettlingKeySafari()
            planner = ScriptPlanner(Plan(source="script", steps=[
                PlanStep("key", text="cmd+l")]))
            result = SkyfallAgent(device, planner=planner, library=_library(tmp),
                                  clock=FakeClock()).run("focus the address bar")
            self.assertEqual(result.status, "done", result.reason)
            self.assertIn("settle", result.steps[0]["reason"])

    def test_permission_card_click_racing_a_settling_card_is_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = PermissionCardSafari(dismiss_on_click=2)
            planner = ScriptPlanner(Plan(source="script", steps=[
                PlanStep("click", target="Ask notifications"),
                PlanStep("click", target="Don’t Allow")]))
            result = SkyfallAgent(device, planner=planner, library=_library(tmp),
                                  clock=FakeClock()).run("decline the notification card")
            self.assertEqual(result.status, "done", result.reason)
            self.assertEqual(device.clicks, 2)
            self.assertFalse(device.card)
            self.assertFalse(device.escaped)
            self.assertIn("settle", result.steps[-1]["reason"])

    def test_a_failed_permission_card_is_not_dismissed_with_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = PermissionCardSafari(dismiss_on_click=99)
            planner = ScriptPlanner(Plan(source="script", steps=[
                PlanStep("click", target="Ask notifications"),
                PlanStep("click", target="Don’t Allow")]))
            result = SkyfallAgent(device, planner=planner, library=_library(tmp),
                                  clock=FakeClock()).run("decline the notification card")
            self.assertEqual(result.status, "failed")
            self.assertFalse(device.escaped)
            self.assertTrue(device.card)

    def test_the_only_image_only_link_answers_a_link_query_without_a_model(self):
        els = [
            Element("link", "go.svg", 229, 267, 80, 40, "ax", 1.0,
                    {"image_only": True, "actions": ["AXPress"]}),
            Element("link", "Plain details link", 229, 330, 100, 19, "ax", 1.0,
                    {"actions": ["AXPress"]}),
            Element("link", "Back to home", 229, 380, 89, 19, "ax", 1.0,
                    {"actions": ["AXPress"]}),
        ]
        choice = ElementPolicy().choose("arrow link", els)
        self.assertIsNotNone(choice.element)
        self.assertEqual(choice.element.label, "go.svg")
        self.assertEqual(choice.calls, 0)
        self.assertIn("image-only link", choice.detail)

    def test_two_image_only_links_stay_ambiguous(self):
        els = [
            Element("link", "go.svg", 229, 267, 80, 40, "ax", 1.0,
                    {"image_only": True, "actions": ["AXPress"]}),
            Element("link", "back.svg", 229, 330, 80, 40, "ax", 1.0,
                    {"image_only": True, "actions": ["AXPress"]}),
            Element("link", "Plain details link", 229, 380, 100, 19, "ax", 1.0,
                    {"actions": ["AXPress"]}),
        ]
        choice = ElementPolicy().choose("arrow link", els)
        self.assertIsNone(choice.element)

    def test_the_vision_hook_grounds_an_image_only_link_before_the_unique_fallback(self):
        calls = []

        def vision(query, elements):
            calls.append(query)
            link = next(e for e in elements if (e.meta or {}).get("image_only"))
            return AgentChoice(link, "vision", 1.0, calls=1, detail="vision: grounded")

        els = [
            Element("link", "go.svg", 229, 267, 80, 40, "ax", 1.0,
                    {"image_only": True, "actions": ["AXPress"]}),
            Element("link", "Back to home", 229, 380, 89, 19, "ax", 1.0,
                    {"actions": ["AXPress"]}),
        ]
        choice = ElementPolicy(vision=vision).choose("arrow link", els)
        self.assertEqual(calls, ["arrow link"])
        self.assertEqual(choice.by, "vision")
        self.assertEqual(choice.element.label, "go.svg")


if __name__ == "__main__":
    unittest.main()


class WordEdgeLabelTests(unittest.TestCase):
    """A short colour name must not pick a different menu word: `click Red`
    once pressed the Edit-menu item "Redo" because "red" is a prefix of it."""

    def test_red_does_not_match_redo(self):
        from harness.skyfall_agent import _label_tier
        self.assertEqual(_label_tier("Red", "Redo"), 0)
        self.assertEqual(_label_tier("Red", "Red"), 3)
        self.assertEqual(_label_tier("Red", "Red tag"), 2)
        self.assertEqual(_label_tier("Red", "Dark Red"), 1)

    def test_plural_and_prefix_still_match(self):
        from harness.skyfall_agent import _label_tier
        self.assertEqual(_label_tier("tag", "Tags"), 2)
        self.assertEqual(_label_tier("Save", "Save As\u2026"), 2)
        self.assertEqual(_label_tier("\u5b58\u50a8", "\u5b58\u50a8\u2026"), 2)
        self.assertEqual(_label_tier("\u5b58\u50a8", "\u672c\u5730\u5b58\u50a8"), 1)


class TrailingNewlineTypeTests(unittest.TestCase):
    """A Go-to-Folder plan step "type /path\n" used to fail its read-back:
    the newline submitted the sheet, so nothing was left to read."""

    def test_trailing_newline_types_then_presses_return(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = SilentEditor()
            device.document = True
            planner = ScriptPlanner(Plan(source="script", steps=[
                PlanStep("focus", target="editable area"),
                PlanStep("type", text="wave4 line one\n")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("type into scratch")
            self.assertEqual(result.status, "done", result.reason)
            self.assertEqual(device.editor_text, "wave4 line one")
            keys = [a["text"] for a in device.actions if a["action"] == "key"]
            self.assertIn("return", keys)
            self.assertIn("then Return", result.steps[1]["reason"])

    def test_text_without_newline_presses_no_return(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = SilentEditor()
            device.document = True
            planner = ScriptPlanner(Plan(source="script", steps=[
                PlanStep("focus", target="editable area"),
                PlanStep("type", text="wave4 line one")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("type into scratch")
            self.assertEqual(result.status, "done", result.reason)
            keys = [a["text"] for a in device.actions if a["action"] == "key"]
            self.assertNotIn("return", keys)


class TagEditorFinder(DemoDevice):
    """Finder with File > Tags open: a `tag editor` field, no colour dots."""

    def __init__(self, colour: str | None = None):
        super().__init__()
        self.app = "Finder"
        self.folder = "桌面"
        self.tag_colour = colour

    def observe(self):
        out = super().observe()
        out.append(Element("field", "tag editor", 1121, 580, 222, 35, "code"))
        if self.tag_colour:
            out.append(Element("field", self.tag_colour, 1122, 581, 31, 16, "code"))
        return out

    def act(self, action, element=None, text=""):
        receipt = super().act(action, element, text)
        if action == "type" and (element is not None and element.label == "tag editor"):
            self.tag_colour = text
            receipt = {"did": "typed", "landed": True}
        return receipt


class TagEditorColourTests(unittest.TestCase):
    """Finder's Tags popover exposes no colour dots: a colour named in the
    step goes into the tag editor and is verified by the tag chip."""

    def test_click_red_types_the_colour_into_the_tag_editor(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = TagEditorFinder()
            planner = ScriptPlanner(Plan(source="script",
                                         steps=[PlanStep("click", target="Red")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("apply the Red tag")
            self.assertEqual(result.status, "done", result.reason)
            self.assertEqual(device.tag_colour, "Red")
            self.assertIn("tag editor", result.steps[0]["reason"])

    def test_no_tag_editor_leaves_the_step_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = DemoDevice()
            device.app = "Finder"
            device.folder = "桌面"
            planner = ScriptPlanner(Plan(source="script",
                                         steps=[PlanStep("click", target="Red")]))
            result = SkyfallAgent(device, planner=planner,
                                  library=_library(tmp)).run("apply the Red tag")
            self.assertEqual(result.status, "failed")


class MenuQueryVariantTests(unittest.TestCase):
    """A plan names a menu click as a sentence: the item first, its menu
    second ("the Make Alias menu item in the Finder File menu")."""

    def test_head_phrase_and_menubar_name_are_offered(self):
        from harness.skyfall_agent import SkyfallAgent
        self.assertEqual(
            SkyfallAgent._menu_query_variants("click the File menu in the Finder menu bar")[:1],
            ["click the File menu"])
        variants = SkyfallAgent._menu_query_variants(
            "click the Make Alias menu item in the Finder File menu")
        self.assertIn("click the Make Alias menu item", variants)
        self.assertIn("File", variants)

    def test_menubar_item_is_found_by_an_exact_word(self):
        from harness.skyfall_agent import SkyfallAgent
        elements = [Element("menuitem", "File", 0, 0, 0, 0, "code",
                            meta={"menubar": True}),
                    Element("menuitem", "Edit", 0, 0, 0, 0, "code",
                            meta={"menubar": True})]
        hit = SkyfallAgent._menu_exact_name("click the File menu in the Finder menu bar", elements)
        self.assertIsNotNone(hit)
        self.assertEqual(hit.label, "File")
