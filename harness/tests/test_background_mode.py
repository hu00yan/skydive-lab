"""Background (bg_ax) mode: AX actions only, no pointer, no key events.

A fake background driver records every call; the tests assert that clicks
become AXPress, typing becomes AXValue writes, cmd+w becomes AXCloseButton,
and anything that would need the pointer or a key event is refused instead of
silently taking the foreground.
"""

import unittest

from harness.elements import Element
from harness.skyfall_agent import (BackgroundRefused, DriverDevice, Plan, PlanStep,
                                   ScriptPlanner, SkyfallAgent)


class FakeBgDriver:
    """The slice of MacDriver a background run touches."""

    name = "fake-bg"

    def __init__(self, *, radios=None, texts=None, ax=None):
        self.radios = dict(radios or {"icon view": 0, "list view": 1})
        self.texts = dict(texts or {})
        self.ax = ax
        self.calls = []
        self.opened = []
        self.front = "Safari"
        self.settle = 0.0
        self._trees = {
            "Finder": "finder",
            "TextEdit": "textedit",
        }

    def open_app(self, app):
        self.opened.append(app)
        return {"opened": app, "pid": 4242}

    def frontmost(self):
        return self.front

    def elements(self, *, depth=8, limit=400, app=None, window=None):
        self.calls.append(("elements", app, window))
        if app == "Finder":
            return [Element("radiobutton", name, 0, 0, 10, 10, "ax", 1.0,
                            {"value": float(value), "actions": ["AXPress"]})
                    for name, value in self.radios.items()]
        if app == "TextEdit":
            return [Element("editor", "editable area", 10, 10, 200, 100, "ax", 1.0,
                            {"text": self.texts.get("doc", ""), "actions": []})]
        raise RuntimeError(f"no tree for {app}")

    def act(self, action, element=None, text="", **kw):
        self.calls.append(("act", action, None if element is None else element.label, text))
        if action == "press" and element is not None and element.label in self.radios:
            for name in self.radios:
                self.radios[name] = 1 if name == element.label else 0
            return {"pressed": element.label, "via": "AXPress"}
        if action == "click":
            raise AssertionError("background mode must never click with the pointer")
        if action in ("type", "key", "scroll"):
            raise AssertionError(f"background mode must never post {action}")
        return {"did": action}

    def set_value(self, element, text):
        self.calls.append(("set_value", element.label, text))
        self.texts["doc"] = text
        return {"set": text, "via": "AXValue"}

    def read_text(self, element):
        return self.texts.get("doc", "")

    def verify_typed(self, element, expected):
        seen = self.read_text(element)
        return {"expected": expected, "seen": seen, "ok": bool(expected) and expected in seen}

    def verify_focus(self, element):
        return {"ok": True, "why": "fake focus"}


class FakeCloseAX:
    """Just enough AX for the AXCloseButton path."""

    def __init__(self, app="Finder", title="skyfall-eval"):
        self.app_name = app
        self.title = title
        self.windows = []
        self.pressed = []

    def pid_named(self, name):
        return 4242 if name.lower() in self.app_name.lower() else None

    def app(self, pid):
        return {"kind": "app"}

    def attr(self, element, name):
        if element == {"kind": "app"} and name == "AXWindows":
            return self.windows or [self._win()]
        if isinstance(element, dict) and element.get("kind") == "window":
            if name == "AXTitle":
                return self.title
            if name == "AXSubrole":
                return "AXStandardWindow"
            if name == "AXCloseButton":
                return {"kind": "close"}
        return None

    def _win(self):
        self.windows = [{"kind": "window"}]
        return self.windows[0]

    def perform(self, element, action="AXPress"):
        self.pressed.append((element, action))
        self.windows = []
        return 0


class BackgroundActTests(unittest.TestCase):
    def setUp(self):
        self.driver = FakeBgDriver()
        self.device = DriverDevice(self.driver, background=True)

    def test_observe_reads_target_app_not_frontmost(self):
        self.driver.front = "Safari"
        self.device.target_app = "Finder"
        els = self.device.observe()
        self.assertTrue(any(e.label == "list view" for e in els))
        self.assertIn(("elements", "Finder", None), self.driver.calls)

    def test_open_uses_open_g_and_never_activates(self):
        receipt = self.device.activate("Finder")
        self.assertEqual(self.driver.opened, ["Finder"])
        self.assertTrue(receipt["background"])
        self.assertEqual(receipt["opened"], "Finder")
        self.assertEqual(self.driver.front, "Safari")

    def test_click_presses_axpress_instead_of_pointer(self):
        self.device.target_app = "Finder"
        radio = next(e for e in self.device.observe() if e.label == "icon view")
        receipt = self.device.act("click", radio)
        self.assertEqual(receipt["via"], "AXPress")
        self.assertEqual(self.device.observe()[0].meta["value"], 1.0)
        self.assertFalse(any(c[1] == "click" for c in self.driver.calls))

    def test_click_without_axpress_is_refused(self):
        el = Element("row", "alpha.txt", 0, 0, 10, 10, "ax", 1.0, {"actions": ["AXShowMenu"]})
        with self.assertRaises(BackgroundRefused):
            self.device.act("click", el)

    def test_type_sets_axvalue_and_never_posts_keys(self):
        self.device.target_app = "TextEdit"
        editor = self.device.observe()[0]
        receipt = self.device.act("type", editor, "bg 后台输入")
        self.assertEqual(receipt["via"], "AXValue")
        self.assertEqual(self.driver.texts["doc"], "bg 后台输入")
        self.assertEqual(self.device.verify_typed(editor, "bg 后台输入")["ok"], True)

    def test_type_without_element_is_refused(self):
        with self.assertRaises(BackgroundRefused):
            self.device.act("type", None, "x")

    def test_cmd_w_closes_window_via_axclosebutton(self):
        self.driver.ax = FakeCloseAX()
        self.device.target_app = "Finder"
        receipt = self.device.act("key", None, "cmd+w")
        self.assertEqual(receipt["via"], "AXCloseButton")
        self.assertEqual(receipt["closed"], "skyfall-eval")
        self.assertEqual(self.driver.ax.pressed, [({"kind": "close"}, "AXPress")])

    def test_other_key_combos_are_refused(self):
        with self.assertRaises(BackgroundRefused):
            self.device.act("key", None, "cmd+a")

    def test_scroll_is_refused(self):
        with self.assertRaises(BackgroundRefused):
            self.device.act("scroll", None, "-40")


class BackgroundAgentTests(unittest.TestCase):
    def _agent(self, steps, driver=None):
        driver = driver or FakeBgDriver()
        device = DriverDevice(driver, background=True)
        planner = ScriptPlanner(Plan(steps=steps, source="script"))
        return SkyfallAgent(device, planner=planner), driver

    def test_open_and_click_run_in_background_and_verify(self):
        agent, driver = self._agent([
            PlanStep("open", app="Finder"),
            PlanStep("click", target="icon view"),
        ])
        result = agent.run("开关 view")
        self.assertEqual(result.status, "done", result.reason)
        self.assertTrue(all(s["verified"] for s in result.steps))
        self.assertEqual(driver.front, "Safari")
        self.assertFalse(any(c[1] == "click" for c in driver.calls if c[0] == "act"))

    def test_open_type_runs_in_background_and_reads_back(self):
        agent, driver = self._agent([
            PlanStep("open", app="TextEdit"),
            PlanStep("focus", target="editable area"),
            PlanStep("type", text="后台文字 42"),
        ])
        result = agent.run("输字")
        self.assertEqual(result.status, "done", result.reason)
        self.assertEqual(driver.texts["doc"], "后台文字 42")

    def test_focus_step_resolves_without_pressing(self):
        driver = FakeBgDriver()
        agent, driver = self._agent([
            PlanStep("open", app="TextEdit"),
            PlanStep("focus", target="editable area"),
            PlanStep("type", text="后台文字 42"),
        ], driver=driver)
        result = agent.run("输字")
        self.assertEqual(result.status, "done", result.reason)
        focus_step = result.steps[1]
        self.assertEqual(focus_step["action"], "focus")
        self.assertIn("needs no keyboard focus", focus_step["reason"])
        self.assertFalse(any(c[:2] == ("act", "focus") for c in driver.calls))
        self.assertEqual(driver.texts["doc"], "后台文字 42")

    def test_pointer_only_step_fails_with_background_refusal(self):
        agent, driver = self._agent([
            PlanStep("open", app="TextEdit"),
            PlanStep("key", text="cmd+a"),
        ])
        result = agent.run("全选")
        self.assertEqual(result.status, "failed")
        self.assertIn("background", result.reason.lower() + result.log[-1].lower())
        self.assertFalse(any(c[1] in ("click", "key") for c in driver.calls if c[0] == "act"))

    def test_foreground_device_keeps_old_click_path(self):
        device = DriverDevice(FakeBgDriver(), background=False)
        self.assertFalse(device.background)


if __name__ == "__main__":
    unittest.main()
