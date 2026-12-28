"""Deterministic intent grammar: families, tree gate, and the negative set."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from harness import instant
from harness.elements import Element
from harness.skyfall_agent import ACTIONS, PlanStep, SkyfallAgent, TemplatePlanner

ROOT = Path(__file__).resolve().parents[2]
NEGATIVES = ROOT / "results/intent-grammar/negatives.json"


def _steps(instruction: str) -> list[tuple[str, str]]:
    plan = TemplatePlanner(strict=True).plan(instruction)
    if plan is None:
        raise AssertionError(f"no plan for {instruction!r}")
    out = []
    for step in plan.steps:
        out.append((step.action, step.target or step.text or step.app))
    return out


class FamilyGrammarTests(unittest.TestCase):
    def test_app_window_families(self):
        for phrase, expected in [
            ("switch to Safari", [("open", "Safari")]),
            ("切换到备忘录", [("open", "Notes")]),
            ("open a new Finder window", [("open", "Finder"), ("key", "cmd+n")]),
            ("打开新窗口", [("key", "cmd+n")]),
            ("new tab", [("key", "cmd+t")]),
            ("新建标签页", [("key", "cmd+t")]),
            ("next window", [("key", "cmd+`")]),
            ("上一个窗口", [("key", "cmd+shift+`")]),
            ("quit Safari", [("open", "Safari"), ("key", "cmd+q")]),
            ("退出备忘录", [("open", "Notes"), ("key", "cmd+q")]),
        ]:
            self.assertEqual(_steps(phrase), expected, phrase)

    def test_file_folder_families(self):
        self.assertEqual(_steps("create a folder named reports"), [
            ("open", "Finder"), ("key", "cmd+shift+n"), ("type", "reports"), ("key", "return")])
        self.assertEqual(_steps("新建文件夹 reports"), [
            ("open", "Finder"), ("key", "cmd+shift+n"), ("type", "reports"), ("key", "return")])
        self.assertEqual(_steps("rename report.txt to final.txt"), [
            ("open", "Finder"), ("click", "report.txt"), ("key", "return"),
            ("type", "final.txt"), ("key", "return")])
        self.assertEqual(_steps("把 report.txt 重命名为 final.txt"), [
            ("open", "Finder"), ("click", "report.txt"), ("key", "return"),
            ("type", "final.txt"), ("key", "return")])
        self.assertEqual(_steps("delete report.txt"), [
            ("open", "Finder"), ("click", "report.txt"), ("key", "cmd+delete")])
        self.assertEqual(_steps("把 report.txt 移到废纸篓"), [
            ("open", "Finder"), ("click", "report.txt"), ("key", "cmd+delete")])
        self.assertEqual(_steps("move report.txt to Archive"), [
            ("open", "Finder"), ("click", "report.txt"), ("key", "cmd+c"),
            ("click", "Archive"), ("key", "cmd+alt+v")])

    def test_type_into_named_field(self):
        self.assertEqual(_steps("type hello into the Name field"),
                         [("click", "Name"), ("type", "hello")])
        self.assertEqual(_steps("在搜索框里输入 hello"),
                         [("click", "搜索框"), ("type", "hello")])

    def test_search_and_folder_navigation(self):
        self.assertEqual(_steps("search Finder for invoices"), [
            ("open", "Finder"), ("key", "cmd+f"), ("type", "invoices"), ("key", "return")])
        self.assertEqual(_steps("在 Finder 中搜索 invoices"), [
            ("open", "Finder"), ("key", "cmd+f"), ("type", "invoices"), ("key", "return")])
        self.assertEqual(_steps("search in Notes for skyfall"), [
            ("open", "Notes"), ("click", "Search"), ("type", "skyfall")])
        self.assertEqual(_steps("go to /tmp"), [
            ("open", "Finder"), ("key", "cmd+shift+g"), ("type", "/tmp"), ("key", "return")])
        self.assertEqual(_steps("前往文件夹 /tmp"), [
            ("open", "Finder"), ("key", "cmd+shift+g"), ("type", "/tmp"), ("key", "return")])

    def test_calculator_arithmetic(self):
        self.assertEqual(_steps("open Calculator and compute 7 plus 8 using its buttons"), [
            ("open", "Calculator"), ("click", "7"), ("click", "Add"),
            ("click", "8"), ("click", "Equals")])
        self.assertEqual(_steps("open Calculator, clear it and compute 9 times 6 using its buttons"), [
            ("open", "Calculator"), ("click", "All Clear"), ("click", "9"),
            ("click", "Multiply"), ("click", "6"), ("click", "Equals")])
        self.assertEqual(_steps("what is 10 divided by 2"), [
            ("open", "Calculator"), ("click", "1"), ("click", "0"),
            ("click", "Divide"), ("click", "2"), ("click", "Equals")])
        self.assertEqual(_steps("计算 8 加 9"), [
            ("open", "Calculator"), ("click", "8"), ("click", "Add"),
            ("click", "9"), ("click", "Equals")])

    def test_toggle_menu_families(self):
        self.assertEqual(_steps("toggle Show item info"), [("click", "Show item info")])
        self.assertEqual(_steps("toggle the Finder sidebar visibility"), [
            ("open", "Finder"), ("click", "Hide Sidebar")])
        self.assertEqual(_steps("toggle the inspector in Preview"), [
            ("open", "Preview"), ("click", "inspector")])

    def test_select_and_view_families(self):
        self.assertEqual(_steps("select all"), [("key", "cmd+a")])
        self.assertEqual(_steps("全选"), [("key", "cmd+a")])
        self.assertEqual(_steps("select report.txt"), [("click", "report.txt")])
        self.assertEqual(_steps("switch Finder to list view"), [
            ("open", "Finder"), ("key", "cmd+2")])
        self.assertEqual(_steps("把 Finder 切换为列表视图"), [
            ("open", "Finder"), ("key", "cmd+2")])

    def test_family_table_examples_all_match_their_family(self):
        tp = TemplatePlanner(strict=True)
        for family in instant.FAMILIES:
            for phrase in (*family["en"], *family["zh"]):
                plan = tp.plan(phrase)
                self.assertIsNotNone(plan, f"{family['family']}: {phrase}")
                kind = plan.source.split(":", 1)[-1]
                self.assertIn(kind, family["kinds"], f"{family['family']}: {phrase} -> {plan.source}")
        handled = set()
        for family in instant.FAMILIES:
            for phrase in (*family["en"], *family["zh"]):
                handled.add(phrase)
        self.assertTrue(any(re.search(r"[\u4e00-\u9fff]", p) for p in handled))

    def test_every_family_step_is_a_normal_plan_verb(self):
        phrases = [
            "create a folder named reports", "rename report.txt to final.txt",
            "delete report.txt", "move report.txt to Archive", "type hello into the Name field",
            "compute 12 minus 4", "toggle Show item info", "select report.txt",
            "search Finder for invoices", "go to /tmp", "switch Finder to list view",
            "open a new Finder window", "quit Safari",
        ]
        for phrase in phrases:
            plan = TemplatePlanner(strict=True).plan(phrase)
            self.assertIsNotNone(plan, phrase)
            for step in plan.steps:
                self.assertIn(step.action, ACTIONS, phrase)
                self.assertTrue(step.target or step.text or step.app, phrase)


class NegativeSetTests(unittest.TestCase):
    def test_negative_set_has_zero_false_matches(self):
        spec = json.loads(NEGATIVES.read_text(encoding="utf-8"))
        tp = TemplatePlanner(strict=True)
        false = []
        for group, phrases in spec.items():
            if not isinstance(phrases, list):
                continue
            for phrase in phrases:
                plan = tp.plan(phrase)
                if plan is not None:
                    false.append((group, phrase, plan.source))
                if instant.match(phrase) is not None and phrase not in ("stop",):
                    # a matched instant command is a false match unless the family declined
                    false.append((group, phrase, "instant.match"))
        self.assertEqual(false, [])

    def test_placeholder_text_is_not_claimed_as_literal(self):
        self.assertIsNone(TemplatePlanner().plan("type Chinese text into the TextEdit scratch document"))
        self.assertIsNone(TemplatePlanner().plan(
            "type mixed Chinese and ASCII text into the TextEdit scratch document"))

    def test_compound_open_and_notes_search_are_declined(self):
        for phrase in (
            "open Safari and download the file",
            "open Calculator and compute 7 plus 8 then close it",
            "search Notes for skyfall and delete it",
            "open the documents folder and delete it",
            "remove all color tags from the file ~/Desktop/kinbench/065-tagged.txt",
            "Move all files in ~/Desktop/kinbench/084-source/ that are older than 30 days to ~/Desktop/kinbench/084-archive/.",
        ):
            self.assertIsNone(TemplatePlanner(strict=True).plan(phrase), phrase)
            self.assertIsNone(TemplatePlanner().plan(phrase), phrase)


class TreeGateTests(unittest.TestCase):
    def _el(self, role: str, label: str) -> Element:
        return Element(role, label, 10, 10, 60, 20, "ax")

    def test_unique_target_passes(self):
        step = PlanStep("click", target="Hide Sidebar")
        ok, reason = instant.gate_step(step, [self._el("menu item", "Hide Sidebar"),
                                             self._el("button", "Share")])
        self.assertTrue(ok, reason)

    def test_missing_target_declines(self):
        step = PlanStep("click", target="Hide Sidebar")
        ok, reason = instant.gate_step(step, [self._el("button", "Share")])
        self.assertFalse(ok)
        self.assertIn("no element labelled", reason)

    def test_duplicate_target_declines(self):
        step = PlanStep("click", target="Hide Sidebar")
        ok, reason = instant.gate_step(step, [self._el("menu item", "Hide Sidebar"),
                                             self._el("menu item", "Hide Sidebar")])
        self.assertFalse(ok)
        self.assertIn("ambiguous", reason)

    def test_alternatives_match(self):
        step = PlanStep("click", target="Hide Sidebar", alternatives=["Show Sidebar"])
        ok, reason = instant.gate_step(step, [self._el("menu item", "Show Sidebar")])
        self.assertTrue(ok, reason)

    def test_clickable_element_wins_over_plain_text(self):
        step = PlanStep("click", target="7")
        ok, reason = instant.gate_step(step, [self._el("text", "7"), self._el("button", "7")])
        self.assertTrue(ok, reason)

    def test_strict_step_declines_through_the_agent(self):
        class Device:
            def __init__(self):
                self.actions: list[tuple] = []
                self.app = "TextEdit"

            def observe(self):
                return [Element("window", "Finder — Documents", 0, 0, 400, 24, "code"),
                        Element("cell", "beta.txt", 220, 40, 240, 24, "code")]

            def act(self, action, element=None, text=""):
                self.actions.append((action, None if element is None else element.label, text))
                return {"did": action}

            def activate(self, app):
                self.actions.append(("activate", app, ""))
                self.app = app
                return {"app": app, "frontmost": True}

            def frontmost(self):
                return self.app

            def verify_focus(self, element):
                return {"ok": True, "why": "focused"}

            def verify_typed(self, element, expected):
                return {"expected": expected, "seen": "", "ok": False}

        device = Device()
        agent = SkyfallAgent(device, planner=TemplatePlanner(strict=True))
        result = agent.run("delete report.txt")
        self.assertNotEqual(result.status, "done")
        self.assertFalse(any(a[0] == "click" and a[1] == "report.txt" for a in device.actions))
        self.assertTrue(any("strict target declined" in line for line in result.log), result.log)

    def test_strict_rename_target_declines_when_tree_is_ambiguous(self):
        class Device:
            def __init__(self):
                self.actions = []
                self.app = "TextEdit"

            def observe(self):
                return [Element("window", "Finder — Documents", 0, 0, 400, 24, "code"),
                        Element("cell", "alpha.txt", 220, 40, 240, 24, "code"),
                        Element("cell", "alpha.txt", 220, 70, 240, 24, "code")]

            def act(self, action, element=None, text=""):
                self.actions.append((action, None if element is None else element.label, text))
                return {"did": action}

            def activate(self, app):
                self.actions.append(("activate", app, ""))
                self.app = app
                return {"app": app, "frontmost": True}

            def frontmost(self):
                return self.app

            def verify_focus(self, element):
                return {"ok": True, "why": "focused"}

            def verify_typed(self, element, expected):
                return {"expected": expected, "seen": "", "ok": False}

        device = Device()
        agent = SkyfallAgent(device, planner=TemplatePlanner(strict=True))
        result = agent.run("rename alpha.txt to omega.txt")
        self.assertNotEqual(result.status, "done")
        self.assertFalse(any(a[0] == "click" for a in device.actions))
        self.assertTrue(any("2 elements match" in line for line in result.log), result.log)


if __name__ == "__main__":
    unittest.main()
