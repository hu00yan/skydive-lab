"""Instant-command grammar: no model, no screen, no state outside a temp file."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from harness import instant
from harness.elements import Element
from harness.skyfall_agent import SkyfallAgent, TemplatePlanner

ROOT = Path(__file__).resolve().parents[1]


class InstantDevice:
    """A tiny device whose tree changes on every verb, so steps verify."""

    def __init__(self):
        self.app = "TextEdit"
        self.window_open = True
        self.tab = 0
        self.zoom = 1.0
        self.scroll_y = 0
        self.scroll_x = 0
        self.text = ""
        self.actions: list[dict] = []
        self.driver = self

    def scroll(self, dy, dx=0):
        self.scroll_y += int(dy)
        self.scroll_x += int(dx)
        return {"dy": int(dy), "dx": int(dx)}

    def observe(self):
        if not self.window_open:
            raise RuntimeError("no window")
        out = [Element("window", f"{self.app} tab={self.tab} zoom={self.zoom:.2f} "
                                 f"y={self.scroll_y} x={self.scroll_x}", 0, 0, 800, 600, "code"),
               Element("editor", "editable area", 10, 10, 500, 400, "code",
                       meta={"focused": True, "text": self.text})]
        return out

    def act(self, action, element=None, text=""):
        self.actions.append({"action": action, "text": text})
        if action == "scroll":
            self.scroll_y += int(text or 0)
        elif action == "key":
            combo = text.lower()
            if combo == "ctrl+tab":
                self.tab += 1
            elif combo == "ctrl+shift+tab":
                self.tab -= 1
            elif combo == "cmd+=":
                self.zoom *= 1.1
            elif combo == "cmd+-":
                self.zoom /= 1.1
            elif combo == "cmd+w":
                self.window_open = False
            elif combo == "cmd+q":
                self.app = "Finder"
        elif action == "type":
            self.text += text
        return {"did": action, "text": text}

    def activate(self, app):
        self.actions.append({"action": "activate", "app": app})
        self.app = app
        return {"app": app, "frontmost": True}

    def frontmost(self):
        return self.app

    def verify_focus(self, element):
        return {"ok": True, "why": "focused"}

    def verify_typed(self, element, expected):
        seen = self.text
        return {"expected": expected, "seen": seen, "ok": bool(expected) and expected in seen}


# ------------------------------------------------------------------ grammar


class ScrollGrammarTests(unittest.TestCase):
    def test_scroll_down_default(self):
        m = instant.match("scroll down")
        self.assertEqual((m.kind, m.dy, m.dx), ("scroll", 12, 0))

    def test_scroll_up_default(self):
        m = instant.match("scroll up")
        self.assertEqual((m.kind, m.dy, m.dx), ("scroll", -12, 0))

    def test_scroll_left_and_right(self):
        self.assertEqual((instant.match("scroll left").dx, instant.match("scroll left").dy), (-12, 0))
        self.assertEqual((instant.match("scroll right").dx, instant.match("scroll right").dy), (12, 0))

    def test_scroll_notches_and_lines(self):
        self.assertEqual(instant.match("scroll down 5").dy, 15)
        self.assertEqual(instant.match("scroll up by 2 notches").dy, -6)
        self.assertEqual(instant.match("scroll down 7 lines").dy, 7)

    def test_scroll_amounts(self):
        self.assertEqual(instant.match("scroll down a page").dy, instant.PAGE_LINES)
        self.assertEqual(instant.match("scroll up half a page").dy, -(instant.PAGE_LINES // 2))
        self.assertEqual(instant.match("scroll down a bit").dy, instant.NOTCH_LINES)
        self.assertEqual(instant.match("scroll down a lot").dy, instant.PAGE_LINES * 2)

    def test_page_keys(self):
        self.assertEqual(instant.match("page down").dy, instant.PAGE_LINES)
        self.assertEqual(instant.match("Page up.").dy, -instant.PAGE_LINES)

    def test_scroll_chinese(self):
        self.assertEqual(instant.match("向下滚动").dy, 12)
        self.assertEqual(instant.match("向左滚动").dx, -12)
        self.assertEqual(instant.match("向上滚动 5").dy, -15)

    def test_scroll_out_of_range(self):
        self.assertIsNone(instant.match("scroll down 500"))
        self.assertIsNone(instant.match("scroll sideways"))

    def test_scroll_task_phrase_refused(self):
        self.assertIsNone(instant.match("scroll down and click buy"))
        self.assertIsNone(instant.match("scroll down to the footer"))


class TabZoomGrammarTests(unittest.TestCase):
    def test_next_tab(self):
        m = instant.match("next tab")
        self.assertEqual(m.kind, "tab")
        self.assertEqual(m.keys, ("ctrl", "tab"))

    def test_previous_tab_variants(self):
        for text in ("previous tab", "prev tab", "go to the previous tab", "switch to next tab"):
            m = instant.match(text)
            self.assertIsNotNone(m, text)
            self.assertEqual(m.kind, "tab")
        self.assertEqual(instant.match("previous tab").keys, ("ctrl", "shift", "tab"))
        self.assertEqual(instant.match("switch to next tab").keys, ("ctrl", "tab"))

    def test_tab_chinese(self):
        self.assertEqual(instant.match("下一个标签页").keys, ("ctrl", "tab"))
        self.assertEqual(instant.match("上一个标签页").keys, ("ctrl", "shift", "tab"))

    def test_zoom_in_mac(self):
        m = instant.match("zoom in", platform="macos")
        self.assertEqual((m.kind, m.keys), ("zoom", ("cmd", "=")))

    def test_zoom_out_mac(self):
        m = instant.match("zoom out", platform="darwin")
        self.assertEqual((m.kind, m.keys), ("zoom", ("cmd", "-")))

    def test_zoom_non_mac_uses_ctrl(self):
        self.assertEqual(instant.match("zoom in", platform="win32").keys, ("ctrl", "="))
        self.assertEqual(instant.match("zoom out", platform="linux").keys, ("ctrl", "-"))

    def test_zoom_chinese(self):
        self.assertEqual(instant.match("放大", platform="macos").keys, ("cmd", "="))
        self.assertEqual(instant.match("缩小", platform="macos").keys, ("cmd", "-"))

    def test_tab_and_zoom_tasks_refused(self):
        self.assertIsNone(instant.match("next tab and type hello"))
        self.assertIsNone(instant.match("zoom in the picture"))
        self.assertIsNone(instant.match("close the door"))


class OpenQuitCloseGrammarTests(unittest.TestCase):
    def test_open_app_maps_to_existing_alias(self):
        m = instant.match("open Safari")
        self.assertEqual((m.kind, m.app), ("open", "Safari"))
        self.assertEqual(instant.match("打开备忘录").app, "Notes")

    def test_open_strips_article_and_app_word(self):
        self.assertEqual(instant.match("open the Notes app").app, "Notes")
        self.assertEqual(instant.match("launch Calculator").app, "Calculator")

    def test_open_task_phrase_refused(self):
        self.assertIsNone(instant.match("open settings and turn on dark mode"))
        self.assertIsNone(instant.match("open the file in Preview"))
        self.assertIsNone(instant.match("open the Downloads folder"))

    def test_open_url_not_an_app(self):
        self.assertIsNone(instant.match("open https://example.com"))

    def test_quit_mac_and_other(self):
        self.assertEqual(instant.match("quit", platform="macos").keys, ("cmd", "q"))
        self.assertEqual(instant.match("quit app", platform="linux").keys, ("ctrl", "q"))
        self.assertEqual(instant.match("quit the application").kind, "quit")

    def test_close_window_mac_and_other(self):
        self.assertEqual(instant.match("close window", platform="macos").keys, ("cmd", "w"))
        self.assertEqual(instant.match("close", platform="win32").keys, ("ctrl", "w"))
        self.assertEqual(instant.match("close this window").kind, "close")

    def test_quit_close_chinese(self):
        self.assertEqual(instant.match("退出").kind, "quit")
        self.assertEqual(instant.match("关闭窗口").kind, "close")


class TypeGrammarTests(unittest.TestCase):
    def test_type_literal(self):
        m = instant.match("type hello world")
        self.assertEqual((m.kind, m.text), ("type", "hello world"))

    def test_type_quoted_keeps_word_tasky(self):
        m = instant.match('type "see you at 5, ok"')
        self.assertEqual((m.kind, m.text), ("type", "see you at 5, ok"))

    def test_type_into_focused_field_suffix(self):
        m = instant.match("type hello from skydive into the focused field")
        self.assertEqual((m.kind, m.text), ("type", "hello from skydive"))

    def test_type_preserves_case_and_inner_spaces(self):
        m = instant.match("type Hello  World")
        self.assertEqual(m.text, "Hello  World")

    def test_type_task_phrase_refused(self):
        self.assertIsNone(instant.match("type a reply to Anna"))
        self.assertIsNone(instant.match("type thanks, see you then"))
        self.assertIsNone(instant.match("type the address and press return"))
        self.assertIsNone(instant.match("type"))

    def test_type_too_long_refused(self):
        self.assertIsNone(instant.match("type " + "x" * (instant.MAX_TYPE_CHARS + 1)))

    def test_type_chinese(self):
        m = instant.match("输入你好")
        self.assertEqual((m.kind, m.text), ("type", "你好"))


class StopAndRepeatGrammarTests(unittest.TestCase):
    def test_stop_words(self):
        for text in ("stop", "stop it", "cancel", "cancel that", "abort", "never mind", "halt", "停止", "取消"):
            m = instant.match(text)
            self.assertIsNotNone(m, text)
            self.assertEqual(m.kind, "stop", text)

    def test_again_without_history_is_none(self):
        self.assertIsNone(instant.match("again", state=instant.State(), now=100.0))

    def test_again_repeats_within_window(self):
        state = instant.State(last=instant.Intent("zoom", keys=("cmd", "=")), at=100.0)
        m = instant.match("again", state=state, now=110.0)
        self.assertEqual((m.kind, m.keys, m.again), ("zoom", ("cmd", "="), True))

    def test_again_expires_after_window(self):
        state = instant.State(last=instant.Intent("zoom", keys=("cmd", "=")), at=100.0)
        self.assertIsNone(instant.match("again", state=state, now=100.0 + instant.REPEAT_WINDOW_S + 0.1))

    def test_repeat_variants(self):
        state = instant.State(last=instant.Intent("scroll", dy=12), at=5.0)
        for text in ("again", "do it again", "repeat", "repeat that", "one more time", "once more"):
            m = instant.match(text, state=state, now=6.0)
            self.assertIsNotNone(m, text)
            self.assertEqual(m.dy, 12, text)

    def test_again_chinese(self):
        state = instant.State(last=instant.Intent("scroll", dy=-12), at=5.0)
        self.assertEqual(instant.match("再来一次", state=state, now=6.0).dy, -12)

    def test_politeness_and_sentence_punctuation(self):
        self.assertEqual(instant.match("please scroll down.").dy, 12)
        self.assertEqual(instant.match("Scroll   Up!").dy, -12)
        self.assertEqual(instant.match("zoom in, please").keys, ("cmd", "="))
        self.assertEqual(instant.match("Please open Safari.").app, "Safari")

    def test_empty_and_non_string(self):
        for value in ("", "   ", None, 42, "\n"):
            self.assertIsNone(instant.match(value))

    def test_unknown_tasks_return_none(self):
        for text in ("explain quantum mechanics", "find the cheapest flight to Lisbon",
                     "write a summary of this page", "turn on dark mode"):
            self.assertIsNone(instant.match(text), text)


class PlanBuildingTests(unittest.TestCase):
    def test_plan_sources(self):
        cases = {
            "scroll down": "instant:scroll",
            "next tab": "instant:tab",
            "zoom in": "instant:zoom",
            "open Safari": "instant:open",
            "quit": "instant:quit",
            "close window": "instant:close",
            "type hello": "instant:type",
            "stop": "instant:stop",
        }
        for text, source in cases.items():
            plan = instant.plan(text, state=instant.State(), now=10.0, platform="macos")
            self.assertIsNotNone(plan, text)
            self.assertEqual(plan.source, source, text)

    def test_plan_steps(self):
        plan = instant.plan("scroll down", state=instant.State(), now=10.0)
        self.assertEqual([(s.action, s.text) for s in plan.steps], [("scroll", "12")])
        plan = instant.plan("next tab", state=instant.State(), now=10.0)
        self.assertEqual([(s.action, s.text) for s in plan.steps], [("key", "ctrl+tab")])
        plan = instant.plan("type hi there", state=instant.State(), now=10.0)
        self.assertEqual([(s.action, s.text) for s in plan.steps], [("type", "hi there")])
        plan = instant.plan("open Safari", state=instant.State(), now=10.0)
        self.assertEqual([(s.action, s.app) for s in plan.steps], [("open", "Safari")])

    def test_scroll_x_plan_carries_dx(self):
        plan = instant.plan("scroll right", state=instant.State(), now=10.0)
        self.assertEqual(plan.source, "instant:scroll-x")
        self.assertEqual(instant.scroll_x_value(plan), 12)
        self.assertEqual(instant.scroll_x_value(instant.plan("scroll left", state=instant.State(), now=10.0)), -12)

    def test_state_remembers_last_action(self):
        state = instant.State()
        instant.plan("zoom out", state=state, now=10.0)
        self.assertEqual(state.last.kind, "zoom")
        again = instant.plan("again", state=state, now=20.0)
        self.assertEqual(again.source, "instant:again")
        self.assertEqual(again.steps[0].text, "cmd+-")
        self.assertEqual(state.at, 20.0)

    def test_stop_does_not_overwrite_history(self):
        state = instant.State(last=instant.Intent("scroll", dy=12), at=10.0)
        instant.plan("stop", state=state, now=11.0)
        self.assertEqual(state.last.dy, 12)
        self.assertEqual(instant.plan("again", state=state, now=12.0).steps[0].text, "12")

    def test_file_state_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state" / "last.json"
            plan = instant.plan("scroll down", path=path, now=100.0)
            self.assertEqual(plan.source, "instant:scroll")
            self.assertTrue(path.exists())
            saved = json.loads(path.read_text())
            self.assertEqual(saved["last"]["dy"], 12)
            again = instant.plan("again", path=path, now=105.0)
            self.assertEqual(again.steps[0].text, "12")
            expired = instant.plan("again", path=path, now=200.0)
            self.assertIsNone(expired)

    def test_reread_only_for_again(self):
        calls = []
        original = instant.load_state

        def counting(path=None):
            calls.append(path)
            return original(path)

        instant.load_state = counting
        try:
            instant.plan("type hello", path="/nonexistent/state.json", now=1.0)
            self.assertEqual(calls, [])
            instant.plan("again", path="/nonexistent/state.json", now=2.0)
            self.assertEqual(len(calls), 1)
        finally:
            instant.load_state = original


class MatchLatencyTests(unittest.TestCase):
    def test_thousand_matches_are_fast(self):
        texts = ["scroll down", "next tab", "zoom in", "open Safari", "type hello",
                 "scroll down and click buy", "explain quantum mechanics", "stop"]
        t0 = time.perf_counter()
        for _ in range(250):
            for text in texts:
                instant.match(text, now=100.0)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 1.0)


# ---------------------------------------------------------------- agent hook


class AgentInstantTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_env = os.environ.get(instant.STATE_ENV)
        os.environ[instant.STATE_ENV] = str(Path(self._tmp.name) / "last.json")
        self.device = InstantDevice()
        self.agent = SkyfallAgent(self.device)

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop(instant.STATE_ENV, None)
        else:
            os.environ[instant.STATE_ENV] = self._old_env
        self._tmp.cleanup()

    def test_scroll_down_runs_instant_and_verifies(self):
        result = self.agent.run("scroll down")
        self.assertEqual((result.status, result.plan_source), ("done", "instant:scroll"))
        self.assertEqual(self.device.actions[-1], {"action": "scroll", "text": "12"})

    def test_scroll_right_uses_driver_path(self):
        result = self.agent.run("scroll right")
        self.assertEqual((result.status, result.plan_source), ("done", "instant:scroll-x"))
        self.assertEqual(self.device.scroll_x, 12)

    def test_next_tab_and_previous_tab(self):
        self.assertEqual(self.agent.run("next tab").plan_source, "instant:tab")
        self.assertEqual(self.device.tab, 1)
        self.assertEqual(self.agent.run("previous tab").plan_source, "instant:tab")
        self.assertEqual(self.device.tab, 0)

    def test_zoom_in_runs_instant(self):
        result = self.agent.run("zoom in")
        self.assertEqual((result.status, result.plan_source), ("done", "instant:zoom"))
        self.assertEqual(self.device.actions[-1]["text"], "cmd+=")

    def test_open_app_runs_instant(self):
        result = self.agent.run("open Calculator")
        self.assertEqual((result.status, result.plan_source), ("done", "instant:open"))
        self.assertEqual(self.device.app, "Calculator")

    def test_type_runs_instant_and_reads_back(self):
        result = self.agent.run("type hello world")
        self.assertEqual((result.status, result.plan_source), ("done", "instant:type"))
        self.assertEqual(self.device.text, "hello world")

    def test_again_replays_last_action_in_process(self):
        self.agent.run("scroll down")
        result = self.agent.run("again")
        self.assertEqual((result.status, result.plan_source), ("done", "instant:again"))
        self.assertEqual(self.device.scroll_y, 24)

    def test_again_works_across_fresh_agents_via_state_file(self):
        SkyfallAgent(InstantDevice()).run("zoom in")
        fresh = InstantDevice()
        result = SkyfallAgent(fresh).run("again")
        self.assertEqual(result.plan_source, "instant:again")
        self.assertEqual(fresh.zoom, 1.1)

    def test_close_window_runs_instant(self):
        result = self.agent.run("close window")
        self.assertEqual(result.plan_source, "instant:close")
        self.assertEqual(self.device.actions[-1], {"action": "key", "text": "cmd+w"})
        self.assertFalse(self.device.window_open)

    def test_stop_does_nothing(self):
        result = self.agent.run("stop")
        self.assertEqual((result.status, result.plan_source), ("done", "instant:stop"))
        self.assertEqual(self.device.actions, [])

    def test_unmatched_instruction_still_goes_to_normal_planner(self):
        result = self.agent.run("find the cheapest flight to Lisbon")
        self.assertEqual(result.status, "unplanned")
        self.assertEqual(self.device.actions, [])

    def test_template_planner_covers_instant(self):
        plan = TemplatePlanner().plan("zoom out")
        self.assertEqual(plan.source, "instant:zoom")

    def test_explicit_model_planner_is_untouched(self):
        from harness.skyfall_agent import ModelPlanner
        seen = []

        def complete(prompt):
            seen.append(prompt)
            return json.dumps({"steps": [{"action": "open", "app": "Finder"}]})

        agent = SkyfallAgent(InstantDevice(), planner=ModelPlanner(complete))
        result = agent.run("open Finder")
        self.assertEqual(result.plan_source, "model")
        self.assertEqual(len(seen), 1)


if __name__ == "__main__":
    unittest.main()
