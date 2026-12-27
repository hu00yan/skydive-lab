"""Driver tests that never touch a screen.

The macOS driver is written against three injectable backends (accessibility,
events, display), so the whole thing runs headless here: a dict-shaped AX tree
stands in for the OS, and a recorder stands in for the pointer. The Windows
driver is checked for the one thing it can promise without a Windows host --
that it refuses, in the same shape, rather than pretending.
"""

import contextlib
import inspect
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from harness.driver import (ACTIONS, FakeDriver, NullDriver, Unsupported, doctor,
                            driver_by_name)
from harness.driver_macos import (CtypesEvents, ForegroundBusy, MacDriver,
                                  WindowMismatch, flatten, keycode_for, parse_combo)
from harness.driver_windows import UIA_PLAN, WindowsDriver
from harness.elements import Element
from harness.loop import AgentLoop
from harness.planners import ScriptedPlanner, Step
from harness.target import resolve
from harness.verify import same_frame


def node(role, title=None, desc=None, value=None, pos=(0, 0), size=(10, 10),
         children=(), actions=("AXPress",), url=None):
    return {"role": role, "title": title, "desc": desc, "value": value,
            "pos": pos, "size": size, "children": list(children),
            "actions": list(actions), "url": url}


def tick_clock(step: float = 0.1):
    """A monotonic fake clock for bounded-wait loops in tests."""
    now = [0.0]

    def tick() -> float:
        now[0] += step
        return now[0]

    return tick


CALCULATOR = node("AXWindow", title="Calculator", pos=(300, 450), size=(230, 408), children=[
    node("AXGroup", pos=(300, 450), size=(230, 408), children=[
        node("AXButton", desc="7", pos=(316, 643), size=(48, 48)),
        node("AXButton", desc="Add", pos=(478, 751), size=(48, 48)),
        node("AXButton", desc="8", pos=(370, 643), size=(48, 48)),
        node("AXButton", desc="Equals", pos=(478, 805), size=(48, 48)),
        node("AXStaticText", value="0", pos=(340, 542), size=(180, 42),
             actions=()),
    ]),
])


class FakeAX:
    """The slice of ApplicationServices the driver actually uses."""

    def __init__(self, root=None, *, trusted=True, pid=4242, name="Fake",
                 window_id=61671, windows=None):
        self.windows = list(windows) if windows is not None else [root or CALCULATOR]
        self.root = self.windows[0]
        self.menubar = None
        self.trusted_flag = trusted
        self.pid = pid
        self.name = name
        self.window_id = window_id
        self.performed = []
        self.focused = []
        self.focus_handle = None

    def trusted(self):
        return self.trusted_flag

    def app(self, pid):
        return {"role": "AXApplication", "title": self.name, "desc": None, "value": None,
                "pos": (0, 0), "size": (0, 0), "children": list(self.windows), "actions": [],
                "windows": list(self.windows), "menubar": self.menubar}

    def front_pid(self):
        return self.pid

    def pid_named(self, name):
        return self.pid if name.lower() in self.name.lower() else None

    def attr(self, element, name):
        if name == "AXRole":
            return element["role"]
        if name == "AXTitle":
            return element["title"]
        if name == "AXDescription":
            return element["desc"]
        if name == "AXValue":
            return element["value"]
        if name == "AXURL":
            return element.get("url")
        if name == "AXPosition":
            return ("point", *element["pos"])
        if name == "AXSize":
            return ("size", *element["size"])
        if name == "AXChildren":
            return element["children"]
        if name == "AXSubrole":
            return element.get("subrole")
        if name == "AXCloseButton":
            return element.get("close")
        if name == "AXWindows":
            return element.get("windows") or []
        if name == "AXMenuBar":
            return element.get("menubar")
        if name == "AXEnabled":
            return True
        if name == "AXFocused":
            return element is self.focus_handle
        if name == "AXFocusedUIElement":
            return self.focus_handle
        return None

    def focused_element(self):
        return self.focus_handle

    def equal(self, a, b):
        return a is b

    def children(self, element):
        return element["children"]

    def actions(self, element):
        return element["actions"]

    def perform(self, element, action="AXPress"):
        self.performed.append((element.get("desc") or element.get("title"), action))
        if action == "AXRaise":
            for index, win in enumerate(self.windows):
                if win is element:
                    self.windows.insert(0, self.windows.pop(index))
                    self.root = self.windows[0]
                    break
        return 0

    def focus(self, element):
        self.focused.append(element.get("desc") or element.get("title"))
        self.focus_handle = element
        return 0

    def set_value(self, element, value):
        self.set_values = getattr(self, "set_values", [])
        self.set_values.append(value)
        element["value"] = value
        return 0

    def window_list(self):
        return [{"layer": 25, "pid": self.pid, "id": 1, "owner": "Window Server", "title": ""},
                {"layer": 0, "pid": self.pid, "id": self.window_id, "owner": self.name,
                 "title": self.name}]


class FakeEvents:
    def __init__(self):
        self.calls = []

    def click(self, x, y, *, button="left", double=False):
        self.calls.append(("click", x, y, button, double))
        return {"x": x, "y": y, "button": button}

    def type_text(self, text):
        self.calls.append(("type", text))
        return {"typed": text, "characters": len(text)}

    def key(self, combo):
        self.calls.append(("key", combo))
        return {"key": combo}

    def scroll(self, dy, dx=0):
        self.calls.append(("scroll", dy, dx))
        return {"dy": dy}


class FakeDisplay:
    def scale(self):
        return 2.0


class FakeIdle:
    """HID idle time, scripted: the machine is either free or it is not."""

    def __init__(self, seconds=600):
        self.seconds = seconds
        self.reads = 0

    def idle_seconds(self):
        self.reads += 1
        return self.seconds


class FakeSession:
    """The console session: locked (login window owns the keyboard) or not."""

    def __init__(self, locked=False):
        self.locked = locked

    def screen_locked(self):
        return self.locked


class FakeInputSource:
    """Stands in for CtypesInputSource: records selection and restoration."""

    def __init__(self, current="com.apple.keylayout.ABC",
                 ascii_id="com.apple.keylayout.ABC"):
        self.current = current
        self.ascii_id = ascii_id
        self.calls = []
        self.fail_restore = False

    def select_ascii(self):
        self.calls.append(("select", self.current))
        if not self.ascii_id:
            raise Unsupported("no ASCII-capable keyboard input source is available")
        if self.current == self.ascii_id:
            return {"previous": self.current, "selected": self.current, "switched": False}
        previous = self.current
        self.current = self.ascii_id
        return {"previous": previous, "selected": self.ascii_id, "switched": True}

    def restore(self, previous):
        self.calls.append(("restore", previous))
        if self.fail_restore:
            return {"restored": previous, "ok": False}
        self.current = previous
        return {"restored": previous, "ok": True}


def mac_driver(**kw):
    ax = kw.pop("ax", None) or FakeAX()
    events = kw.pop("events", None) or FakeEvents()
    idle = kw.pop("idle", None) or FakeIdle()
    session = kw.pop("session", None) or FakeSession()
    source = kw.pop("input_source", None) or FakeInputSource()
    return MacDriver(ax=ax, events=events, display=FakeDisplay(), idle=idle,
                     session=session, probe_capture=False, input_source=source, **kw)


class FlattenTests(unittest.TestCase):
    def test_tree_becomes_labelled_elements(self):
        els = flatten(FakeAX(), [CALCULATOR], app_name="Calculator")
        labels = [e.label for e in els]
        self.assertIn("7", labels)
        self.assertIn("Equals", labels)
        self.assertEqual(len(els), 6)  # window + panel + four named controls

    def test_unnamed_container_is_skipped_but_keeps_geometry(self):
        els = flatten(FakeAX(), [CALCULATOR])
        self.assertNotIn("AXGroup", [e.label for e in els])
        group = [e for e in els if e.role == "window"][0]
        self.assertEqual((group.w, group.h), (230, 408))

    def test_editable_area_without_a_name_stays_addressable(self):
        tree = node("AXWindow", title="Untitled", size=(400, 300), children=[
            node("AXTextArea", value="", pos=(10, 40), size=(380, 250), actions=()),
        ])
        els = flatten(FakeAX(tree), [tree])
        editor = [e for e in els if e.role == "editor"]
        self.assertEqual(len(editor), 1)
        self.assertEqual(editor[0].label, "editable area")
        self.assertEqual(resolve("editable area", els).element.label, "editable area")

    def test_checkbox_value_focus_and_window_order_ride_in_meta(self):
        panel = node("AXWindow", title="View Options", size=(300, 200), children=[
            node("AXCheckBox", title="Show item info", value=1.0,
                 pos=(10, 10), size=(18, 18)),
        ])
        checked = panel["children"][0]
        ax = FakeAX(panel)
        ax.focus_handle = checked
        els = flatten(ax, [panel], app_name="Finder")
        box = next(e for e in els if e.role == "checkbox")
        self.assertEqual(box.meta["value"], 1.0)
        self.assertTrue(box.meta["focused"])
        self.assertEqual(box.meta["window_index"], 0)
        self.assertEqual(box.meta["window"], "View Options")

    def test_an_unnamed_image_link_is_named_from_its_image_src(self):
        tree = node("AXWindow", title="Skyfall Safari Lab", pos=(100, 100), size=(700, 400),
                    children=[
                        node("AXLink", pos=(229, 267), size=(80, 40), children=[
                            node("AXImage", url="file:///Users/x/lab/go.svg",
                                 pos=(229, 267), size=(80, 40)),
                        ]),
                        node("AXLink", title="Plain details link", pos=(229, 330), size=(100, 19)),
                    ])
        els = flatten(FakeAX(tree), [tree])
        link = next(e for e in els if e.role == "link" and e.meta.get("image_only"))
        self.assertEqual(link.label, "go.svg")
        self.assertEqual(link.meta["image_src"], "file:///Users/x/lab/go.svg")

    def test_an_image_link_prefers_its_alt_text_over_the_file_name(self):
        tree = node("AXWindow", title="Lab", pos=(0, 0), size=(700, 400), children=[
            node("AXLink", pos=(10, 10), size=(40, 40), children=[
                node("AXImage", title="arrow", url="file:///x/go.svg",
                     pos=(10, 10), size=(40, 40)),
            ]),
        ])
        els = flatten(FakeAX(tree), [tree])
        link = next(e for e in els if e.role == "link")
        self.assertEqual(link.label, "arrow")

    def test_screen_clip_skips_rows_below_a_short_window(self):
        rows = [node("AXStaticText", value=f"row-{i:02d}", pos=(20, 120 + 20 * i),
                     size=(200, 18), actions=()) for i in range(40)]
        tree = node("AXWindow", title="scroll-lab", pos=(100, 100), size=(748, 300),
                    children=rows)
        full = flatten(FakeAX(tree), [tree], limit=400)
        clipped = flatten(FakeAX(tree), [tree], limit=400, screen=(1440, 900))
        self.assertIn("row-39", [e.label for e in full])
        labels = [e.label for e in clipped]
        self.assertIn("row-00", labels)
        self.assertNotIn("row-39", labels)
        self.assertLess(len(clipped), len(full))

    def test_roles_are_normalised(self):
        els = flatten(FakeAX(), [CALCULATOR])
        self.assertEqual({e.role for e in els} - {"text"}, {"window", "button"})

    def test_geometry_pairs_with_non_finite_values_are_refused(self):
        from harness.driver_macos import _geometry
        self.assertIsNone(_geometry("point", float("inf"), 10.0))
        self.assertIsNone(_geometry("size", 10.0, float("-inf")))
        self.assertIsNone(_geometry("size", float("nan"), 10.0))
        self.assertEqual(_geometry("point", 2.7, 3.2), ("point", 2, 3))

    def test_a_node_with_non_finite_geometry_is_skipped_but_its_siblings_survive(self):
        tree = node("AXWindow", title="System Settings", size=(800, 600), children=[
            node("AXGroup", desc="ghost", pos=(float("inf"), float("-inf")), size=(1, 1)),
            node("AXGroup", desc="endless", pos=(10, 10), size=(float("inf"), 20)),
            node("AXButton", title="General", pos=(20, 20), size=(80, 24)),
        ])
        els = flatten(FakeAX(tree), [tree])
        labels = [e.label for e in els]
        self.assertIn("General", labels)
        self.assertNotIn("ghost", labels)
        self.assertNotIn("endless", labels)


class MenuElementTests(unittest.TestCase):
    def test_menu_items_are_read_from_the_menu_bar_with_a_menu_flag(self):
        ax = FakeAX()
        ax.menubar = node("AXMenuBar", children=[
            node("AXMenuBarItem", title="View", children=[
                node("AXMenu", children=[
                    node("AXMenuItem", title="Show Markup Toolbar", size=(0, 0),
                         actions=("AXPress", "AXPick")),
                    node("AXMenuItem", title="Hide Toolbar", size=(0, 0),
                         actions=("AXCancel",)),
                ]),
            ]),
        ])
        items = mac_driver(ax=ax).menu_elements(app="Fake")
        self.assertEqual([e.label for e in items], ["Show Markup Toolbar"])
        self.assertEqual(items[0].role, "menuitem")
        self.assertTrue(items[0].meta["menu"])
        self.assertEqual(list(items[0].meta["actions"]), ["AXPress", "AXPick"])


class MacDriverTests(unittest.TestCase):
    def test_input_is_gated_off_unless_asked(self):
        caps = mac_driver().capabilities()
        self.assertTrue(caps.tree)
        self.assertFalse(caps.input)
        self.assertIn("gated", caps.reason)
        self.assertEqual(caps.missing(), ["input"])

    def test_input_opens_when_allowed(self):
        caps = mac_driver(allow_foreground=True).capabilities()
        self.assertTrue(caps.input)
        self.assertTrue(caps.ready)

    def test_untrusted_process_reports_the_grant_to_enable(self):
        d = mac_driver(ax=FakeAX(trusted=False))
        caps = d.capabilities()
        self.assertFalse(caps.tree)
        self.assertIn("Accessibility", caps.reason)
        with self.assertRaises(Exception):
            d.elements()

    def test_elements_read_the_named_app_without_raising_it(self):
        ax = FakeAX()
        d = mac_driver(ax=ax)
        els = d.elements(app="Fake")
        self.assertEqual(len(els), 6)
        self.assertEqual(d.last_app, "Fake")
        self.assertEqual(ax.performed, [])  # reading is not acting

    def test_click_lands_on_the_element_centre(self):
        events = FakeEvents()
        d = mac_driver(events=events, allow_foreground=True)
        seven = resolve("7", d.elements(app="Fake")).element
        self.assertEqual((seven.cx, seven.cy), (340, 667))
        d.act("click", seven)
        self.assertEqual(events.calls[0], ("click", 340, 667, "left", False))

    def test_gated_click_refuses_instead_of_clicking_elsewhere(self):
        events = FakeEvents()
        d = mac_driver(events=events)
        seven = resolve("7", d.elements(app="Fake")).element
        with self.assertRaises(Exception):
            d.act("click", seven)
        self.assertEqual(events.calls, [])

    def test_press_uses_the_accessibility_action_not_the_pointer(self):
        ax, events = FakeAX(), FakeEvents()
        d = mac_driver(ax=ax, events=events)
        equals = resolve("Equals", d.elements(app="Fake")).element
        receipt = d.act("press", equals)
        self.assertEqual(ax.performed, [("Equals", "AXPress")])
        self.assertEqual(events.calls, [])
        self.assertEqual(receipt["via"], "AXPress")

    def test_type_and_key_reach_the_events_backend(self):
        events = FakeEvents()
        d = mac_driver(events=events, allow_foreground=True)
        d.act("type", None, "skydive")
        d.act("key", None, "cmd+s")
        self.assertEqual(events.calls, [("type", "skydive"), ("key", "cmd+s")])

    def test_focus_is_an_ax_attribute_not_a_click(self):
        ax, events = FakeAX(), FakeEvents()
        d = mac_driver(ax=ax, events=events)
        editor = Element("editor", "editable area", 10, 40, 380, 250, "ax",
                         meta={"handle": node("AXTextArea"), "actions": []})
        d.act("focus", editor)
        self.assertEqual(len(ax.focused), 1)
        self.assertEqual(events.calls, [])

    def test_set_value_writes_axvalue_without_any_event(self):
        ax, events = FakeAX(), FakeEvents()
        d = mac_driver(ax=ax, events=events)
        editor = Element("editor", "editable area", 10, 40, 380, 250, "ax",
                         meta={"handle": node("AXTextArea"), "actions": []})
        receipt = d.set_value(editor, "后台输入")
        self.assertEqual(receipt["via"], "AXValue")
        self.assertEqual(d.read_text(editor), "后台输入")
        self.assertEqual(events.calls, [])

    def test_set_value_refuses_without_an_ax_handle(self):
        d = mac_driver(ax=FakeAX(), events=FakeEvents())
        editor = Element("editor", "editable area", 10, 40, 380, 250, "ax", meta={})
        with self.assertRaises(Unsupported):
            d.set_value(editor, "x")

    def test_focus_is_verified_by_reading_it_back(self):
        ax = FakeAX()
        d = mac_driver(ax=ax)
        editor = Element("editor", "editable area", 10, 40, 380, 250, "ax",
                         meta={"handle": node("AXTextArea"), "actions": []})
        self.assertFalse(d.focused(editor))
        d.act("focus", editor)
        self.assertTrue(d.focused(editor))
        self.assertTrue(d.verify_focus(editor)["ok"])

    def test_typing_is_verified_against_the_ax_value(self):
        tree = node("AXWindow", title="Untitled", size=(400, 300), children=[
            node("AXTextArea", value="", pos=(10, 40), size=(380, 250), actions=()),
        ])
        d = mac_driver(ax=FakeAX(tree))
        editor = resolve("editable area", d.elements(app="Fake")).element
        self.assertFalse(d.verify_typed(editor, "skydive-lab")["ok"])

        typed = node("AXTextArea", value="skydive-lab", pos=(10, 40), size=(380, 250),
                     actions=())
        written = mac_driver(ax=FakeAX(typed))
        # Once there is text the area's label is that text, which is why a
        # caller keeps the element it typed into instead of re-resolving.
        hit = resolve("skydive-lab", written.elements(app="Fake")).element
        check = written.verify_typed(hit, "skydive-lab")
        self.assertTrue(check["ok"], check)
        self.assertEqual(check["seen"], "skydive-lab")

    def test_text_read_back_falls_back_to_subtree_text(self):
        tree = node("AXWindow", title="Untitled", size=(400, 300), children=[
            node("AXTextArea", value=None, pos=(10, 40), size=(380, 250), actions=(),
                 children=[node("AXStaticText", value="wave4 line one",
                                pos=(12, 60), size=(300, 20), actions=())]),
        ])
        d = mac_driver(ax=FakeAX(tree))
        editor = next(e for e in d.elements(app="Fake") if e.role == "editor")
        self.assertEqual(editor.label, "editable area")
        self.assertEqual(d.read_text(editor), "wave4 line one")
        self.assertTrue(d.verify_typed(editor, "wave4 line one")["ok"])
        self.assertFalse(d.verify_typed(editor, "something else")["ok"])

    def test_a_control_with_no_readable_value_says_so(self):
        d = mac_driver()
        button = resolve("Equals", d.elements(app="Fake")).element
        with self.assertRaises(Exception):
            d.read_text(button)

    def test_window_capture_asks_for_one_window(self):
        d = mac_driver()
        self.assertEqual(d.window_id("Fake"), 61671)
        with mock.patch("harness.driver_macos.subprocess.run") as run:
            d.capture(Path("/tmp/x.png"), window=61671)
        argv = run.call_args[0][0]
        self.assertIn("-l", argv)
        self.assertIn("61671", argv)
        self.assertEqual(argv[-1], "/tmp/x.png")

    def test_activation_is_refused_without_opt_in(self):
        d = mac_driver()
        with self.assertRaises(Exception):
            d.activate("Calculator")
        self.assertEqual(subprocess.run(["true"]).returncode, 0)

    def test_typing_maps_characters_to_real_keycodes(self):
        self.assertEqual(keycode_for("a"), (0, False))
        self.assertEqual(keycode_for("A"), (0, True))
        self.assertEqual(keycode_for("7"), (26, False))
        self.assertEqual(keycode_for("!"), (18, True))
        self.assertEqual(keycode_for("-"), (27, False))
        self.assertIsNone(keycode_for("中"))  # falls back to unicode events

    def test_combo_parsing_is_explicit(self):
        self.assertEqual(parse_combo("cmd+s"), (1, 0x100000))
        self.assertEqual(parse_combo("cmd+shift+s"), (1, 0x120000))
        self.assertEqual(parse_combo("Return"), (36, 0))
        self.assertEqual(parse_combo("S"), (1, 0x20000))
        with self.assertRaises(ValueError):
            parse_combo("hyper+q")


class ForegroundGateTests(unittest.TestCase):
    def test_busy_machine_is_refused_before_any_event(self):
        events = FakeEvents()
        d = mac_driver(events=events, allow_foreground=True, idle=FakeIdle(5))
        seven = resolve("7", d.elements(app="Fake")).element
        with self.assertRaises(ForegroundBusy):
            d.act("click", seven)
        with self.assertRaises(ForegroundBusy):
            d.act("type", None, "hello")
        with self.assertRaises(ForegroundBusy):
            with d.foreground():
                pass
        self.assertEqual(events.calls, [])

    def test_locked_screen_refuses_even_when_the_machine_is_idle(self):
        events = FakeEvents()
        d = mac_driver(events=events, allow_foreground=True, idle=FakeIdle(3600),
                       session=FakeSession(locked=True))
        with self.assertRaises(ForegroundBusy) as ctx:
            d.act("type", None, "skydive-lab")
        self.assertIn("locked", str(ctx.exception))
        with self.assertRaises(ForegroundBusy):
            with d.foreground():
                pass
        self.assertEqual(events.calls, [])

    def test_unlocked_screen_still_needs_idle(self):
        d = mac_driver(events=FakeEvents(), allow_foreground=True, idle=FakeIdle(3600),
                       session=FakeSession(locked=False))
        with d.foreground():
            d.act("type", None, "ok")

    def test_unknown_lock_state_does_not_block_but_unknown_idle_does(self):
        d = mac_driver(allow_foreground=True, idle=FakeIdle(3600),
                       session=FakeSession(locked=None))
        self.assertTrue(d.screen_locked() is None)
        with d.foreground():
            pass

    def test_unreadable_idle_refuses_instead_of_guessing(self):
        d = mac_driver(allow_foreground=True, idle=FakeIdle(None))
        with self.assertRaises(Exception):
            d.act("type", None, "hello")

    def test_idle_machine_opens_a_session_and_restores_the_previous_app(self):
        events = FakeEvents()
        d = mac_driver(events=events, allow_foreground=True, idle=FakeIdle(300))
        ok = mock.Mock(returncode=0, stdout="com.example.fake\n", stderr="")
        with mock.patch("harness.driver_macos.subprocess.run", return_value=ok) as run:
            with d.foreground(budget=30) as session:
                self.assertEqual(session["previous"], "Fake")
                d.act("type", None, "skydive-lab")
            commands = [c.args[0] for c in run.call_args_list if c.args]
        self.assertEqual(events.calls, [("type", "skydive-lab")])
        self.assertIn(["osascript", "-e", 'tell application id "com.example.fake" to activate'],
                      commands)
        self.assertGreaterEqual(d.last_foreground_seconds, 0.0)

    def test_session_budget_stops_further_input(self):
        d = mac_driver(allow_foreground=True, idle=FakeIdle(300))
        with d.foreground(budget=-1):
            with self.assertRaises(ForegroundBusy):
                d.act("type", None, "too late")

    def test_restore_happens_even_when_the_body_raises(self):
        d = mac_driver(allow_foreground=True, idle=FakeIdle(300))
        ok = mock.Mock(returncode=0, stdout="com.example.fake\n", stderr="")
        with mock.patch("harness.driver_macos.subprocess.run", return_value=ok) as run:
            with self.assertRaises(RuntimeError):
                with d.foreground():
                    raise RuntimeError("boom")
        commands = [c.args[0] for c in run.call_args_list if c.args]
        self.assertTrue(any(c[:2] == ["osascript", "-e"] and "activate" in c[2]
                            for c in commands))

    def test_press_and_focus_stay_off_the_pointer_path(self):
        events = FakeEvents()
        d = mac_driver(events=events)  # input gated off entirely
        equals = resolve("Equals", d.elements(app="Fake")).element
        d.act("press", equals)
        self.assertEqual(events.calls, [])


class LivecheckGateTests(unittest.TestCase):
    """The command handed to a person must refuse before it launches anything."""

    def test_preflight_names_the_reason_and_launches_nothing(self):
        from harness.livecheck import preflight

        seen = []
        with mock.patch("harness.livecheck.line", lambda step, **kw: seen.append({"step": step, **kw})):
            self.assertFalse(preflight(mac_driver(allow_foreground=True,
                                                  session=FakeSession(locked=True))))
            self.assertFalse(preflight(mac_driver(allow_foreground=True, idle=FakeIdle(5))))
            self.assertFalse(preflight(mac_driver(allow_foreground=True, idle=FakeIdle(None))))
            self.assertTrue(preflight(mac_driver(allow_foreground=True, idle=FakeIdle(600))))
        self.assertEqual([s.get("gate") for s in seen],
                         ["locked", "busy", "unreadable-idle", "open"])
        for refusal in seen[:3]:
            self.assertIn("nothing was", refusal["reason"])
        self.assertNotIn("reason", seen[3])


class LoopOnDriverTests(unittest.TestCase):
    def test_loop_clicks_and_verifies_against_a_headless_app(self):
        opened = {"dialog": False}

        def on_act(action, element, text):
            if action == "click" and element is not None and element.label == "Save":
                opened["dialog"] = True
                return [Element("button", "Save", 0, 0, 10, 10, "ax"),
                        Element("text", "Saved to disk", 0, 20, 100, 12, "ax")]
            return None

        driver = FakeDriver([Element("button", "Save", 0, 0, 80, 30, "ax")],
                            on_act=on_act)
        loop = AgentLoop(planner=ScriptedPlanner([Step("Save", expect="Saved to disk")]),
                         dry_run=False, driver=driver)
        result = loop.run("save the file")
        self.assertTrue(opened["dialog"])
        self.assertEqual(result.failures, 0)
        self.assertTrue(any("verified" in line for line in result.log))
        self.assertEqual(driver.acts[0]["kind"], "click")

    def test_dry_run_never_reaches_the_driver(self):
        driver = FakeDriver([Element("button", "Save", 0, 0, 80, 30, "ax")])
        loop = AgentLoop(planner=ScriptedPlanner([Step("Save")]), driver=driver)
        result = loop.run("save")
        self.assertEqual(driver.acts, [])
        self.assertTrue(any("dry-run" in line for line in result.log))
        self.assertTrue(result.done)


class FakeDriverTests(unittest.TestCase):
    def test_frames_change_after_an_action(self):
        d = FakeDriver([Element("button", "OK", 0, 0, 10, 10, "ax")])
        first = d.capture()
        d.click(5, 5)
        second = d.capture()
        self.assertFalse(same_frame(first, second))
        self.assertTrue(same_frame(first, first))

    def test_registry_by_name(self):
        self.assertIsInstance(driver_by_name("fake"), FakeDriver)
        self.assertIsInstance(driver_by_name("windows"), WindowsDriver)
        with self.assertRaises(ValueError):
            driver_by_name("plan9")

    def test_doctor_probes_a_headless_driver(self):
        report = doctor(FakeDriver([Element("button", "OK", 0, 0, 10, 10, "ax")]))
        self.assertTrue(report["capabilities"]["ready"])
        self.assertTrue(report["probes"]["capture"]["ok"])
        self.assertTrue(report["probes"]["tree"]["ok"])
        self.assertEqual(report["probes"]["frontmost"]["app"], "Fake")


class NullAndWindowsTests(unittest.TestCase):
    def test_null_driver_refuses_with_a_reason(self):
        d = NullDriver()
        self.assertFalse(d.capabilities().ready)
        with self.assertRaises(Exception):
            d.elements()

    def test_windows_reports_itself_unverified_and_missing(self):
        caps = WindowsDriver().capabilities()
        self.assertFalse(caps.tree)
        self.assertFalse(caps.capture)
        self.assertIn("Windows", caps.reason)
        self.assertFalse(caps.ready)
        # on a Windows host the same call names what is still missing
        with mock.patch("harness.driver_windows.sys.platform", "win32"):
            hosted = WindowsDriver().capabilities()
        self.assertIn("missing", hosted.reason)
        self.assertFalse(hosted.tree)

    def test_windows_refuses_every_verb_off_windows(self):
        d = WindowsDriver()
        with self.assertRaises(Exception):
            d.elements()
        with self.assertRaises(Exception):
            d.act("click", Element("button", "OK", 0, 0, 10, 10, "ax"))
        with self.assertRaises(Exception):
            d.act("type", None, "hello")

    def test_windows_documents_the_uia_plan(self):
        detail = WindowsDriver().describe()
        self.assertIn("CUIAutomation", detail["uia_plan"])
        # the tree has a code path now, but the COM client behind it does not exist
        self.assertIn("not written", detail["verbs"]["tree"])
        self.assertEqual(detail["state"]["tree"], "logic tested, COM missing")
        self.assertEqual(UIA_PLAN.count("->"), 5)

    def test_same_verbs_on_every_driver(self):
        methods = {"click": "click", "press": "press", "focus": "focus",
                   "type": "type_text", "key": "key", "scroll": "scroll", "open": "open_app"}
        for verb in ACTIONS:
            for driver in (MacDriver, WindowsDriver, FakeDriver):
                self.assertTrue(hasattr(driver, methods[verb]),
                                f"{driver.__name__} is missing {verb} -> {methods[verb]}")
        mac = inspect.signature(MacDriver.act)
        win = inspect.signature(WindowsDriver.act)
        fake = inspect.signature(FakeDriver.act)
        self.assertEqual(list(mac.parameters)[:3], list(win.parameters)[:3])
        self.assertEqual(list(win.parameters)[:3], list(fake.parameters)[:3])

    def test_capabilities_are_comparable_across_platforms(self):
        shapes = {tuple(sorted(d().capabilities().as_dict()))
                  for d in (NullDriver, WindowsDriver, FakeDriver, mac_driver)}
        self.assertEqual(len(shapes), 1)


if __name__ == "__main__":
    unittest.main()


class FakeCG:
    """Just enough CoreGraphics for CtypesEvents: posted events are recorded."""

    def __init__(self, flags=0, sticky=False):
        self.source_flags = flags
        self.sticky = sticky
        self.posted = []

    def CGEventCreateKeyboardEvent(self, _source, code, down):
        return {"code": code, "down": down, "flags": None, "unicode": 0}

    def CGEventSetFlags(self, event, flags):
        event["flags"] = flags

    def CGEventKeyboardSetUnicodeString(self, event, count, _buf):
        event["unicode"] = count

    def CGEventPost(self, _tap, event):
        self.posted.append(dict(event))
        if self.sticky:
            return
        if event["down"] and event["flags"]:
            self.source_flags |= event["flags"]
        if event["code"] in (55, 56, 58, 59) and event["down"] is False:
            bit = {55: 0x100000, 56: 0x20000, 58: 0x80000, 59: 0x40000}[event["code"]]
            self.source_flags &= ~bit

    def CGEventSourceFlagsState(self, _state):
        return self.source_flags

    def CFRelease(self, _event):
        pass


class ModifierReleaseTests(unittest.TestCase):
    @contextlib.contextmanager
    def _events(self, cg):
        fake = {"cg": cg, "cf": cg}
        with mock.patch("harness.driver_macos._libs", lambda: fake):
            yield CtypesEvents()

    def test_chord_releases_modifiers_and_next_type_is_unflagged(self):
        cg = FakeCG()
        with self._events(cg) as events:
            receipt = events.key("cmd+shift+n")
            self.assertEqual(receipt["flags"], 0x120000)
            self.assertEqual(receipt["modifiers_after"], 0)
            chord_up = cg.posted[1]
            self.assertFalse(chord_up["down"])
            self.assertEqual(chord_up["flags"], 0)
            releases = cg.posted[2:]
            self.assertEqual({e["code"] for e in releases}, {55, 56})
            self.assertTrue(all(e["flags"] == 0 and not e["down"] for e in releases))
            cg.posted.clear()
            typed = events.type_text("wave4")
            self.assertEqual(typed["modifiers_before"], 0)
            self.assertTrue(all(e["flags"] == 0 for e in cg.posted))
            cg.posted.clear()
            events.type_text("W")
            self.assertTrue(all(e["flags"] == 0x20000 for e in cg.posted))

    def test_stuck_modifier_is_cleared_before_typing(self):
        cg = FakeCG(flags=0x100000)
        with self._events(cg) as events:
            receipt = events.type_text("ab")
            self.assertEqual(receipt["modifiers_before"], 0x100000)
            self.assertEqual(receipt["modifiers_after"], 0)
            release = cg.posted[0]
            self.assertEqual((release["code"], release["down"], release["flags"]),
                             (55, False, 0))

    def test_modifier_that_will_not_release_refuses_to_type(self):
        cg = FakeCG(flags=0x100000, sticky=True)
        with self._events(cg) as events:
            with self.assertRaises(RuntimeError):
                events.type_text("abc")
            self.assertTrue(all(e["down"] is False and e["code"] == 55 for e in cg.posted))



class InputSourceTests(unittest.TestCase):
    def test_typing_switches_to_ascii_and_restores_the_previous_source(self):
        source = FakeInputSource(current="com.bytedance.inputmethod.doubaoime.pinyin")
        events = FakeEvents()
        d = mac_driver(events=events, input_source=source, allow_foreground=True)
        with d.foreground():
            receipt = d.act("type", None, "wave4 line one")
        self.assertEqual(source.calls, [
            ("select", "com.bytedance.inputmethod.doubaoime.pinyin"),
            ("restore", "com.bytedance.inputmethod.doubaoime.pinyin")])
        self.assertTrue(receipt["input_source"]["switched"])
        self.assertEqual(receipt["input_source_restored"]["restored"],
                         "com.bytedance.inputmethod.doubaoime.pinyin")
        self.assertEqual(events.calls, [("type", "wave4 line one")])

    def test_no_ascii_source_refuses_before_any_key(self):
        source = FakeInputSource(current="com.bytedance.inputmethod.doubaoime.pinyin",
                                 ascii_id="")
        events = FakeEvents()
        d = mac_driver(events=events, input_source=source, allow_foreground=True)
        with d.foreground():
            with self.assertRaises(Unsupported):
                d.act("type", None, "wave4 line one")
        self.assertEqual(events.calls, [])

    def test_previous_source_is_restored_when_typing_raises(self):
        source = FakeInputSource(current="com.bytedance.inputmethod.doubaoime.pinyin")

        class Boom(FakeEvents):
            def type_text(self, text):
                raise RuntimeError("post failed")

        d = mac_driver(events=Boom(), input_source=source, allow_foreground=True)
        with d.foreground():
            with self.assertRaises(RuntimeError):
                d.act("type", None, "x")
        self.assertEqual(source.current, "com.bytedance.inputmethod.doubaoime.pinyin")
        self.assertEqual(source.calls[-1],
                         ("restore", "com.bytedance.inputmethod.doubaoime.pinyin"))

    def test_an_ascii_source_already_active_is_not_reselected(self):
        source = FakeInputSource(current="com.apple.keylayout.ABC")
        d = mac_driver(events=FakeEvents(), input_source=source, allow_foreground=True)
        with d.foreground():
            receipt = d.act("type", None, "ok")
        self.assertFalse(receipt["input_source"]["switched"])
        self.assertNotIn("input_source_restored", receipt)
        self.assertEqual(source.calls, [("select", "com.apple.keylayout.ABC")])


class ActivationTests(unittest.TestCase):
    def test_activate_uses_the_bundle_id_and_reports_the_attempt(self):
        from harness.driver_macos import activate_app
        ok = mock.Mock(returncode=0, stdout="com.example.app\n", stderr="")
        with mock.patch("harness.driver_macos.subprocess.run", return_value=ok) as run:
            out = activate_app("River", frontmost=lambda: "River")
        self.assertEqual(out["via"], "bundle")
        self.assertTrue(out["frontmost"])
        self.assertEqual(out["bundle_id"], "com.example.app")
        commands = [c.args[0] for c in run.call_args_list]
        self.assertEqual(commands[0], ["osascript", "-e", 'id of application "River"'])
        self.assertEqual(commands[1], ["osascript", "-e",
                                       'tell application id "com.example.app" to activate'])

    def test_activate_reports_failure_instead_of_assuming_it(self):
        from harness.driver_macos import activate_app

        def fake_run(argv, **_kw):
            if "id of application" in argv[2]:
                return mock.Mock(returncode=0, stdout="com.example.app\n", stderr="")
            return mock.Mock(returncode=1, stdout="", stderr="not found")

        with mock.patch("harness.driver_macos.subprocess.run", side_effect=fake_run), \
                mock.patch("harness.driver_macos.time.sleep"), \
                mock.patch("harness.driver_macos.time.time",
                           side_effect=tick_clock()):
            out = activate_app("River", frontmost=lambda: "Other")
        self.assertIsNone(out["via"])
        self.assertFalse(out["frontmost"])
        self.assertEqual([a["via"] for a in out["attempts"]],
                         ["bundle", "name", "system-events", "open", "ax-raise"])

    def test_a_zero_exit_that_did_not_activate_falls_through_to_the_next_script(self):
        from harness.driver_macos import activate_app

        front = {"name": "Other"}
        seen = []

        def fake_run(argv, **_kw):
            seen.append(argv)
            if "id of application" in argv[2]:
                return mock.Mock(returncode=0, stdout="com.example.app\n", stderr="")
            if argv[:3] == ["osascript", "-e", 'tell application "River" to activate']:
                front["name"] = "River"
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch("harness.driver_macos.subprocess.run", side_effect=fake_run), \
                mock.patch("harness.driver_macos.time.sleep"), \
                mock.patch("harness.driver_macos.time.time", side_effect=tick_clock()):
            out = activate_app("River", frontmost=lambda: front["name"], timeout=0.05)
        self.assertEqual(out["via"], "name")
        self.assertEqual([(a["via"], a["confirmed"]) for a in out["attempts"]],
                         [("bundle", False), ("name", True)])
        self.assertIn(["osascript", "-e", 'tell application "River" to activate'], seen)
        self.assertNotIn(["osascript", "-e",
                          'tell application "System Events" to set frontmost of '
                          '(first application process whose name is "River") to true'],
                         seen)

    def test_open_fallback_is_tried_after_the_scripts_silently_no_op(self):
        from harness.driver_macos import activate_app

        front = {"name": "Other"}

        def fake_run(argv, **_kw):
            if argv[:3] == ["open", "-a", "River"]:
                front["name"] = "River"
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch("harness.driver_macos.subprocess.run", side_effect=fake_run), \
                mock.patch("harness.driver_macos.time.sleep"), \
                mock.patch("harness.driver_macos.time.time", side_effect=tick_clock()):
            out = activate_app("River", frontmost=lambda: front["name"], timeout=0.05)
        self.assertEqual(out["via"], "open")
        self.assertEqual(out["attempts"][-1]["via"], "open")
        self.assertTrue(out["attempts"][-1]["confirmed"])

    def test_ax_raise_is_the_last_resort(self):
        from harness.driver_macos import activate_app

        ax = FakeAX(name="River")
        raised = {"done": False}

        def perform(element, action="AXPress"):
            if action == "AXRaise":
                raised["done"] = True
            return 0

        ax.perform = perform

        def fake_run(argv, **_kw):
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch("harness.driver_macos.subprocess.run", side_effect=fake_run), \
                mock.patch("harness.driver_macos.time.sleep"), \
                mock.patch("harness.driver_macos.time.time", side_effect=tick_clock()):
            out = activate_app("River", ax=ax, timeout=0.05,
                               frontmost=lambda: "River" if raised["done"] else "Other")
        self.assertEqual(out["via"], "ax-raise")
        self.assertTrue(raised["done"])

    def test_bundle_id_resolves_a_running_process_name(self):
        from harness.driver_macos import app_bundle_id
        by_name = mock.Mock(returncode=1, stdout="", stderr="not found")
        by_process = mock.Mock(returncode=0, stdout="ai.river.pilot\n", stderr="")
        with mock.patch("harness.driver_macos.subprocess.run",
                        side_effect=[by_name, by_process]):
            self.assertEqual(app_bundle_id("river-pilot"), "ai.river.pilot")


class WindowBindingTests(unittest.TestCase):
    def _windows(self):
        panel = node("AXCheckBox", title="Show item info", value=1.0,
                     pos=(10, 10), size=(18, 18))
        view_panel = node("AXWindow", title="View Options", size=(300, 200), children=[panel])
        view_panel["subrole"] = "AXDialog"
        back = node("AXButton", title="back", pos=(10, 30), size=(20, 20))
        icon = node("AXRadioButton", title="icon view", value=1.0, pos=(60, 30),
                    size=(20, 20))
        skyfall = node("AXWindow", title="skyfall-eval", size=(800, 500),
                       children=[back, icon])
        skyfall["subrole"] = "AXStandardWindow"
        recents = node("AXWindow", title="Recents", size=(800, 500), children=[
            node("AXStaticText", value="1 item", pos=(10, 10), size=(50, 14), actions=())])
        recents["subrole"] = "AXStandardWindow"
        return skyfall, recents, view_panel

    def test_bound_window_refuses_when_another_window_is_in_front(self):
        skyfall, recents, _panel = self._windows()
        ax = FakeAX(name="Finder", windows=[recents, skyfall])
        d = mac_driver(ax=ax)
        with self.assertRaises(WindowMismatch) as ctx:
            d.elements(app="Finder", window="skyfall-eval")
        self.assertIn("Recents", str(ctx.exception))

    def test_bound_window_refuses_when_it_is_not_open(self):
        _skyfall, recents, _panel = self._windows()
        ax = FakeAX(name="Finder", windows=[recents])
        d = mac_driver(ax=ax)
        with self.assertRaises(WindowMismatch):
            d.elements(app="Finder", window="skyfall-eval")

    def test_bound_window_reads_its_own_tree(self):
        skyfall, recents, _panel = self._windows()
        ax = FakeAX(name="Finder", windows=[skyfall, recents])
        d = mac_driver(ax=ax)
        labels = {e.label for e in d.elements(app="Finder", window="skyfall-eval")}
        self.assertIn("back", labels)
        self.assertIn("icon view", labels)
        self.assertNotIn("1 item", labels)

    def test_bound_window_rereads_a_transiently_empty_title(self):
        skyfall, _recents, _panel = self._windows()
        ax = FakeAX(name="Finder", windows=[skyfall])
        real_attr = ax.attr
        reads = []

        def attr(element, name):
            if name == "AXTitle" and element is skyfall:
                reads.append(name)
                return None if len(reads) == 1 else "skyfall-eval"
            return real_attr(element, name)

        ax.attr = attr
        d = mac_driver(ax=ax)
        with mock.patch("harness.driver_macos.time.sleep"), \
                mock.patch("harness.driver_macos.time.time", side_effect=tick_clock()):
            labels = {e.label for e in d.elements(app="Finder", window="skyfall-eval")}
        self.assertIn("back", labels)
        self.assertGreaterEqual(len(reads), 2)

    def test_bound_window_rereads_when_the_window_list_is_transiently_empty(self):
        skyfall, _recents, _panel = self._windows()
        ax = FakeAX(name="Finder", windows=[skyfall])
        real_windows = ax.attr
        reads = []

        def attr(element, name):
            if name == "AXWindows" and element.get("role") == "AXApplication":
                reads.append(name)
                if len(reads) == 1:
                    return []
            return real_windows(element, name)

        ax.attr = attr
        d = mac_driver(ax=ax)
        with mock.patch("harness.driver_macos.time.sleep"), \
                mock.patch("harness.driver_macos.time.time", side_effect=tick_clock()):
            labels = {e.label for e in d.elements(app="Finder", window="skyfall-eval")}
        self.assertIn("back", labels)
        self.assertGreaterEqual(len(reads), 2)

    def test_desktop_only_window_list_is_treated_as_an_incomplete_read(self):
        skyfall, _recents, _panel = self._windows()
        desktop = {"role": "AXScrollArea", "title": None, "desc": "desktop", "value": None,
                   "pos": (0, 0), "size": (1512, 982), "children": [], "actions": []}
        ax = FakeAX(name="Finder", windows=[desktop])
        real_windows = ax.attr
        reads = []

        def attr(element, name):
            if name == "AXWindows" and element.get("role") == "AXApplication":
                reads.append(name)
                if len(reads) == 1:
                    return [desktop]
                return [skyfall]
            return real_windows(element, name)

        ax.attr = attr
        d = mac_driver(ax=ax)
        with mock.patch("harness.driver_macos.time.sleep"), \
                mock.patch("harness.driver_macos.time.time", side_effect=tick_clock()):
            labels = {e.label for e in d.elements(app="Finder", window="skyfall-eval")}
        self.assertIn("back", labels)
        self.assertGreaterEqual(len(reads), 2)

    def test_bound_window_is_identified_by_window_server_title_when_ax_title_is_blank(self):
        skyfall, recents, _panel = self._windows()
        skyfall["title"] = None
        ax = FakeAX(name="Finder", windows=[skyfall, recents])
        ax.window_list = lambda: [
            {"layer": 0, "pid": ax.pid, "title": "skyfall-eval"},
            {"layer": 0, "pid": ax.pid, "title": "Recents"},
            {"layer": 3, "pid": ax.pid, "title": "other layer"}]
        d = mac_driver(ax=ax)
        with mock.patch("harness.driver_macos.time.sleep"), \
                mock.patch("harness.driver_macos.time.time", side_effect=tick_clock()):
            labels = {e.label for e in d.elements(app="Finder", window="skyfall-eval")}
        self.assertIn("back", labels)
        self.assertNotIn("1 item", labels)

    def test_unreadable_bound_title_still_refuses_after_the_wait(self):
        skyfall, _recents, _panel = self._windows()
        skyfall["title"] = None
        ax = FakeAX(name="Finder", windows=[skyfall])
        d = mac_driver(ax=ax)
        with mock.patch("harness.driver_macos.time.sleep"), \
                mock.patch("harness.driver_macos.time.time", side_effect=tick_clock()):
            with self.assertRaises(WindowMismatch):
                d.elements(app="Finder", window="skyfall-eval")

    def test_dialog_panel_stays_readable_over_the_bound_window(self):
        skyfall, recents, panel = self._windows()
        ax = FakeAX(name="Finder", windows=[panel, skyfall, recents])
        d = mac_driver(ax=ax)
        labels = {e.label for e in d.elements(app="Finder", window="skyfall-eval")}
        self.assertIn("Show item info", labels)
        self.assertIn("back", labels)

    def test_activate_raises_the_bound_window_instead_of_the_front_one(self):
        skyfall, recents, _panel = self._windows()
        ax = FakeAX(name="Finder", windows=[recents, skyfall])
        d = mac_driver(ax=ax, allow_foreground=True, idle=FakeIdle(3600))
        ok = mock.Mock(returncode=0, stdout="com.apple.finder\n", stderr="")
        with mock.patch("harness.driver_macos.subprocess.run", return_value=ok) as run:
            with d.foreground():
                receipt = d.activate("Finder", window="skyfall-eval")
        self.assertTrue(receipt["frontmost"])
        self.assertEqual(receipt["window"], "skyfall-eval")
        self.assertIn(("skyfall-eval", "AXRaise"), ax.performed)
        commands = [c.args[0] for c in run.call_args_list if c.args]
        self.assertIn(["osascript", "-e", 'tell application id "com.apple.finder" to activate'],
                      commands)

    def test_activate_reports_not_frontmost_instead_of_a_bound_window_mismatch(self):
        from harness.driver_macos import ActivationFailed
        skyfall, recents, _panel = self._windows()
        ax = FakeAX(name="Finder", windows=[recents, skyfall])
        app_of = ax.app

        def app(pid):
            if pid == 9999:
                return {"role": "AXApplication", "title": "TextEdit", "desc": None,
                        "value": None, "pos": (0, 0), "size": (0, 0),
                        "children": [], "actions": [], "windows": []}
            return app_of(pid)

        ax.app = app
        ax.front_pid = lambda: 9999
        d = mac_driver(ax=ax, allow_foreground=True, idle=FakeIdle(3600))
        ok = mock.Mock(returncode=0, stdout="com.apple.finder\n", stderr="")
        with mock.patch("harness.driver_macos.subprocess.run", return_value=ok), \
                mock.patch("harness.driver_macos.time.sleep"), \
                mock.patch("harness.driver_macos.time.time", side_effect=tick_clock()):
            with self.assertRaises(ActivationFailed) as ctx:
                d.activate("Finder", window="skyfall-eval")
        message = str(ctx.exception)
        self.assertIn("not frontmost", message)
        self.assertNotIn("is not the front window", message)

    def test_default_tree_depth_reaches_the_sidebar_tags(self):
        import inspect
        from harness.driver_macos import MacDriver as _MD
        self.assertEqual(
            inspect.signature(_MD.elements).parameters["depth"].default, 8)


class WindowlessActivationTests(unittest.TestCase):
    def test_activate_opens_a_window_when_the_app_has_none(self):
        class WindowlessFinder(FakeAX):
            def __init__(self):
                super().__init__(name="Finder", pid=4242)
                self.windows = []
                self.root = None
                self.opened = False

            def front_pid(self):
                return self.pid if self.opened else 9999

            def app(self, pid):
                if pid == 9999:
                    return {"role": "AXApplication", "title": "Other", "desc": None,
                            "value": None, "pos": (0, 0), "size": (0, 0),
                            "children": [], "actions": [], "windows": []}
                return super().app(pid)

        ax = WindowlessFinder()
        d = mac_driver(ax=ax, allow_foreground=True, idle=FakeIdle(3600))

        def fake_run(argv, **_kw):
            if argv[:3] == ["open", "-a", "Finder"]:
                ax.opened = True
                ax.windows = [node("AXWindow", title="Recents", pos=(0, 0),
                                   size=(400, 300))]
                ax.root = ax.windows[0]
                return mock.Mock(returncode=0, stdout="", stderr="")
            if "id of application" in argv[2]:
                return mock.Mock(returncode=0, stdout="com.apple.finder\n", stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")

        ticks = iter(range(1000))
        with mock.patch("harness.driver_macos.subprocess.run", side_effect=fake_run) as run, \
                mock.patch("harness.driver_macos.time.sleep"), \
                mock.patch("harness.driver_macos.time.time",
                           side_effect=lambda: next(ticks)):
            receipt = d.activate("Finder")
        self.assertTrue(receipt["frontmost"])
        self.assertTrue(receipt.get("window_opened"))
        commands = [c.args[0] for c in run.call_args_list if c.args]
        self.assertIn(["open", "-a", "Finder"], commands)

    def test_frontmost_prefers_the_fresh_reading_over_the_window_list(self):
        from harness.driver_macos import CtypesAX
        ax = object.__new__(CtypesAX)
        with mock.patch("harness.driver_macos.ls_frontmost_pid", return_value=5150):
            self.assertEqual(ax.front_pid(), 5150)
        with mock.patch("harness.driver_macos.ls_frontmost_pid", return_value=None), \
                mock.patch("harness.driver_macos.ns_frontmost_pid", return_value=4242):
            self.assertEqual(ax.front_pid(), 4242)
        with mock.patch("harness.driver_macos.ls_frontmost_pid", return_value=None), \
                mock.patch("harness.driver_macos.ns_frontmost_pid", return_value=None):
            ax.window_list = lambda: [{"layer": 0, "pid": 77, "id": 1,
                                       "owner": "Finder", "title": "x"}]
            self.assertEqual(ax.front_pid(), 77)

    def test_same_app_tolerates_hyphen_vs_space_spelling(self):
        from harness.driver_macos import same_app
        self.assertTrue(same_app("river-pilot", "River Pilot"))
        self.assertTrue(same_app("Finder", "Finder"))
        self.assertFalse(same_app("Finder", "TextEdit"))
        self.assertFalse(same_app("Finder", None))

    def test_ls_frontmost_pid_parses_the_front_asn_and_pid(self):
        from harness.driver_macos import ls_frontmost_pid
        front = mock.Mock(returncode=0, stderr="", stdout=(
            '"Finder" ASN:0x0-0x26026: (in front)\n'))
        info = mock.Mock(returncode=0, stderr="", stdout=(
            '    "Finder" ASN:0x0-0x26026: (in front)\n    pid = 788 !cgsConnection\n'))
        with mock.patch("harness.driver_macos.subprocess.run",
                        side_effect=[front, info]) as run:
            self.assertEqual(ls_frontmost_pid(), 788)
        self.assertEqual(run.call_args_list[1].args[0][-1], "ASN:0x0-0x26026")
        with mock.patch("harness.driver_macos.subprocess.run",
                        return_value=mock.Mock(returncode=0, stdout="", stderr="")):
            self.assertIsNone(ls_frontmost_pid())
