"""The 20-task live eval file: structural checks and an offline dry run.

The first ten tasks must stay byte-for-byte the frozen 10-task suite; the ten
new tasks span Notes, Preview, Safari, System Settings (read-only) and two
Finder multi-file operations. `Tasks20Device` is a stateful fake screen that
answers the way each real app is expected to, so every new plan is exercised
through the real SkyfallAgent and pruner without touching the display.
"""

from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from harness.elements import Element
from harness.skyfall_agent import (JsonlFlowLibrary, Plan, PlanStep, ScriptPlanner,
                                   SkyfallAgent, plan_step_from_dict)
from harness.skyfall_setup import ensure_files, verify_files

ROOT = Path(__file__).resolve().parents[2]
EVAL = ROOT / "results" / "skyfall-live-eval"


def load_runner():
    path = EVAL / "run_live_eval.py"
    spec = importlib.util.spec_from_file_location("skyfall_run_live_eval20", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Tasks20Device:
    """Stateful fake screen for the ten extra tasks."""

    def __init__(self):
        self.app = "TextEdit"
        self.focused: str | None = None
        self.search = ""
        self.notes_body = "skyfall base line"
        self.markup = False
        self.inspector = False
        self.page = "index"
        self.panel_open = False
        self.pane = "Appearance"
        self.files = ["one.txt", "two.txt", "three.txt"]
        self.selected: set[str] = set()
        self.actions: list[dict] = []

    # ---------------------------------------------------------- elements
    def _notes(self):
        out = [Element("window", "Notes", 0, 0, 900, 600, "code")]
        out.append(Element("field", "Search", 40, 50, 200, 24, "code",
                           meta={"value": self.search, "focused": self.focused == "Search"}))
        out.append(Element("cell", "skyfall-eval-scratch", 40, 100, 240, 22, "code"))
        out.append(Element("editor", "editable area", 320, 100, 500, 300, "code",
                           meta={"value": self.notes_body,
                                 "focused": self.focused == "editable area"}))
        return out

    def _preview(self):
        out = [Element("window", "skyfall-preview-lab.png", 0, 0, 900, 600, "code")]
        out.append(Element("button", "Markup", 40, 40, 80, 28, "code",
                           meta={"value": 1.0 if self.markup else 0.0}))
        if self.markup:
            out.append(Element("button", "Sketch", 130, 40, 80, 28, "code"))
        if self.inspector:
            out.append(Element("window", "Inspector", 900, 100, 300, 400, "code"))
        return out

    def _safari(self):
        out = [Element("window", "Skyfall Safari Lab", 0, 0, 1000, 700, "code")]
        if self.page == "index":
            out.append(Element("heading", "Skyfall Home", 40, 100, 300, 40, "code"))
            out.append(Element("link", "Open details", 40, 160, 120, 24, "code"))
            out.append(Element("button", "Toggle panel", 40, 200, 120, 28, "code"))
            if self.panel_open:
                out.append(Element("heading", "Panel opened", 40, 240, 200, 30, "code"))
        else:
            out.append(Element("heading", "Details Page", 40, 100, 300, 40, "code"))
            out.append(Element("link", "Back to home", 40, 160, 120, 24, "code"))
        return out

    def _settings(self):
        out = [Element("window", "System Settings", 0, 0, 1000, 700, "code")]
        for index, label in enumerate(("General", "Displays", "Appearance")):
            out.append(Element("row", label, 20, 80 + index * 40, 200, 32, "code"))
        out.append(Element("heading", self.pane, 300, 80, 300, 40, "code"))
        if self.pane in ("General", "About"):
            out.append(Element("row", "About", 300, 140, 200, 32, "code"))
        return out

    def _finder(self):
        out = [Element("window", "batch", 0, 0, 800, 500, "code")]
        for index, name in enumerate(self.files):
            out.append(Element("cell", name, 60 + index * 90, 120, 80, 80, "code",
                               meta={"selected": name in self.selected}))
        return out

    def observe(self):
        if self.app == "Notes":
            return self._notes()
        if self.app == "Preview":
            return self._preview()
        if self.app == "Safari":
            return self._safari()
        if self.app == "System Settings":
            return self._settings()
        if self.app == "Finder":
            return self._finder()
        return [Element("window", self.app, 0, 0, 600, 400, "code")]

    def _find(self, element):
        for candidate in self.observe():
            if (candidate.role, candidate.label) == (element.role, element.label):
                return candidate
        return None

    # ------------------------------------------------------------ actions
    def act(self, action, element=None, text=""):
        self.actions.append({"action": action,
                             "target": None if element is None else element.label,
                             "text": text})
        if action == "click":
            hit = self._find(element) if element is not None else None
            if hit is None:
                return {"did": "missed"}
            label = hit.label
            if self.app == "Notes":
                if label == "Search":
                    self.focused = "Search"
                elif label == "skyfall-eval-scratch":
                    self.focused = "editable area"
            elif self.app == "Preview" and label == "Markup":
                self.markup = not self.markup
            elif self.app == "Safari":
                if label == "Open details":
                    self.page = "details"
                elif label == "Back to home":
                    self.page = "index"
                elif label == "Toggle panel":
                    self.panel_open = not self.panel_open
            elif self.app == "System Settings":
                if label in ("General", "Displays", "Appearance", "About"):
                    self.pane = label
            elif self.app == "Finder":
                self.selected = {label}
            return {"did": "clicked", "label": label}
        if action == "focus":
            hit = self._find(element) if element is not None else None
            if hit is None:
                return {"did": "missed"}
            self.focused = hit.label
            return {"did": "focused", "label": hit.label}
        if action == "type":
            if self.app == "Notes" and self.focused == "Search":
                self.search += text
                return {"did": "typed", "landed": True}
            if self.app == "Notes" and self.focused == "editable area":
                self.notes_body += ("\n" if self.notes_body else "") + text
                return {"did": "typed", "landed": True}
            return {"did": "typed", "landed": False}
        if action == "key":
            self._key(text)
            return {"did": "key", "combo": text}
        return {"did": action}

    def _key(self, combo):
        combo = (combo or "").lower()
        if self.app == "Preview" and combo == "cmd+i":
            self.inspector = not self.inspector
        if self.app == "Finder":
            if combo == "cmd+a":
                self.selected = set(self.files)
            elif combo == "cmd+delete":
                self.files = [f for f in self.files if f not in self.selected]
                self.selected = set()
            elif combo == "cmd+d":
                copies = [f.replace(".txt", " copy.txt") for f in self.files
                          if f in self.selected]
                self.files.extend(copies)
                self.selected = set()

    def activate(self, app):
        self.app = app
        self.focused = None
        return {"app": app, "frontmost": True}

    def frontmost(self):
        return self.app

    def verify_focus(self, element):
        return {"ok": self.focused == element.label,
                "why": f"{element.label!r} {'has' if self.focused == element.label else 'does not have'} keyboard focus"}

    def verify_typed(self, element, expected):
        if self.app == "Notes" and self.focused == "Search":
            seen = self.search
        elif self.app == "Notes":
            seen = self.notes_body
        else:
            seen = ""
        return {"expected": expected, "seen": seen, "ok": bool(expected) and expected in seen}


class Tasks20FileTests(unittest.TestCase):
    def setUp(self):
        self.spec = json.loads((EVAL / "tasks20.json").read_text(encoding="utf-8"))
        self.base = json.loads((EVAL / "tasks.json").read_text(encoding="utf-8"))

    def test_first_ten_tasks_are_the_frozen_suite(self):
        self.assertEqual(self.spec["tasks"][:len(self.base["tasks"])], self.base["tasks"])

    def test_twenty_first_pass_tasks_across_new_families(self):
        first_pass = [t for t in self.spec["tasks"] if not t.get("repeat_of")]
        self.assertEqual(len(first_pass), 20)
        ids = [t["id"] for t in first_pass]
        self.assertEqual(ids, [f"E{i}" for i in range(1, 21)])
        for task in self.spec["tasks"]:
            self.assertEqual(task["expected_steps"], len(task["steps"]), task["id"])
            for raw in task["steps"]:
                plan_step_from_dict(raw)

    def test_every_new_task_declares_start_state(self):
        for task in self.spec["tasks"]:
            if task["id"] in {f"E{i}" for i in range(11, 21)}:
                self.assertTrue(task.get("start_state"), task["id"])
                self.assertTrue(task.get("risk"), task["id"])

    def test_setup_files_cover_the_new_fixtures(self):
        spec = dict(self.spec["setup"])
        with tempfile.TemporaryDirectory() as tmp:
            spec["folder"] = str(Path(tmp) / "skyfall-eval")
            spec["finder_window"] = dict(spec["finder_window"], path=spec["folder"])
            spec["textedit_document"] = str(Path(spec["folder"]) / "scratch.txt")
            spec["preview_window"] = dict(spec["preview_window"])
            spec["safari_window"] = dict(spec["safari_window"])
            ensure_files(spec)
            self.assertEqual(verify_files(spec), [])
            folder = Path(spec["folder"])
            self.assertTrue((folder / "batch" / "one.txt").is_file())
            self.assertTrue((folder / "safari-lab" / "index.html").is_file())
            self.assertTrue((folder / "skyfall-preview-lab.png").read_bytes().startswith(b"\x89PNG"))
            (folder / "batch" / "extra.txt").write_text("x", encoding="utf-8")
            (folder / "skyfall-preview-lab.png").write_bytes(b"bad")
            problems = "; ".join(verify_files(spec))
            self.assertIn("skyfall-preview-lab.png", problems)

    def test_runner_routes_tasks20_outputs_away_from_the_10_task_suite(self):
        runner = load_runner()
        root = EVAL.resolve()
        self.assertEqual(runner.output_paths(root / "tasks.json"),
                         (root / "runs", root / "summary.json"))
        self.assertEqual(runner.output_paths(root / "tasks20.json"),
                         (root / "runs20", root / "summary20.json"))
        with self.assertRaises(SystemExit):
            runner.prepare_task_state({}, "no-such-state")
        bindings = runner.bindings_for({"windows": {"Finder": "batch"}},
                                       {"Finder": "skyfall-eval", "Safari": "Skyfall Safari Lab"})
        self.assertEqual(bindings, {"Finder": "batch", "Safari": "Skyfall Safari Lab"})
        self.assertEqual(runner.bindings_for({"bind": False, "windows": {"Finder": "batch"}},
                                             {"Finder": "skyfall-eval"}), {"Finder": "batch"})


class DeepObserveTests(unittest.TestCase):
    def test_system_settings_sidebar_is_read_at_depth_ten(self):
        from harness.skyfall_agent import DriverDevice

        class DeepDriver:
            def __init__(self):
                self.calls = []

            def frontmost(self):
                return "System Settings"

            def elements(self, **kwargs):
                self.calls.append(kwargs)
                return []

        driver = DeepDriver()
        DriverDevice(driver).observe()
        self.assertEqual(driver.calls[-1], {"depth": 10, "limit": 800})

    def test_safari_web_area_is_read_at_depth_ten(self):
        from harness.skyfall_agent import DriverDevice

        class SafariDriver:
            def __init__(self):
                self.calls = []

            def frontmost(self):
                return "Safari"

            def elements(self, **kwargs):
                self.calls.append(kwargs)
                return []

        driver = SafariDriver()
        DriverDevice(driver).observe()
        self.assertEqual(driver.calls[-1], {"depth": 10, "limit": 800})


class Tasks20DryRunTests(unittest.TestCase):
    def test_each_extra_task_runs_verified_offline(self):
        spec = json.loads((EVAL / "tasks20.json").read_text(encoding="utf-8"))
        new_tasks = [t for t in spec["tasks"] if t["id"] in {f"E{i}" for i in range(11, 21)}]
        with tempfile.TemporaryDirectory() as tmp:
            device = Tasks20Device()
            for index, task in enumerate(new_tasks):
                if task.get("prepare_state") == "settings-appearance":
                    device.pane = "Appearance"
                if task.get("prepare_state") == "finder-batch":
                    device.files = ["one.txt", "two.txt", "three.txt"]
                    device.selected = set()
                plan = Plan([plan_step_from_dict(raw) for raw in task["steps"]],
                            source="script")
                agent = SkyfallAgent(device, planner=ScriptPlanner(plan),
                                     library=JsonlFlowLibrary(Path(tmp) / f"f{index}.jsonl"))
                result = agent.run(task["instruction"])
                self.assertEqual(result.status, "done", f"{task['id']}: {result.reason}")
                self.assertEqual(len(result.steps), task["expected_steps"], task["id"])
                self.assertTrue(all(s["verified"] for s in result.steps),
                                f"{task['id']}: {[s for s in result.steps if not s['verified']]}")
                self.assertEqual(result.plan_source, "script")
                self.assertEqual(result.calls, 0)


if __name__ == "__main__":
    unittest.main()
