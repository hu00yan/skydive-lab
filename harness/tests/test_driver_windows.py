"""The Windows driver's logic, exercised on this Mac against a fake UIA backend.

No Windows host is involved and none is claimed: what these tests prove is the
half of `WindowsDriver` that is decisions -- flattening, targeting, pattern
choice, focus and type verification, the foreground gate -- using the same
`UiaNode` shapes a real `IUIAutomation` client would produce. The COM client
itself is still unwritten, and `capabilities()` still says so.
"""

import unittest
from unittest import mock

from harness import uia
from harness.driver import ACTIONS, ForegroundBusy, Unsupported
from harness.driver_macos import SYNTHETIC_LABELS
from harness.driver_windows import UIA_CHAIN, UIA_PLAN, WindowsDriver
from harness.elements import Element
from harness.uia import UiaNode


def node(control_type, name="", *, aid="", rect=(0, 0, 0, 0), value="",
         patterns=(), children=(), offscreen=False, focused=False, enabled=True):
    return UiaNode(control_type=uia.CONTROL_TYPES[control_type], name=name,
                   automation_id=aid, rect=rect, value=value, patterns=tuple(patterns),
                   children=list(children), offscreen=offscreen, focused=focused,
                   enabled=enabled)


NOTEPAD = node("window", "Untitled - Notepad", rect=(100, 100, 500, 400), children=[
    node("document", "", aid="15", rect=(100, 140, 500, 360), value="",
         patterns=("text", "value")),
    node("button", "Save", aid="1001", rect=(500, 380, 60, 24), patterns=("invoke",)),
    node("checkbox", "Word wrap", rect=(500, 410, 90, 20), patterns=("toggle",)),
    node("text", "Ready", rect=(100, 480, 60, 18)),
    node("pane", "", rect=(0, 0, 0, 0), children=[
        node("button", "Hidden", rect=(0, 0, 40, 20), offscreen=True),
    ]),
])


class FakeUia:
    """A UIA client whose tree is a dict, whose patterns are callbacks."""

    def __init__(self, root=None, *, title="Untitled - Notepad", focused=None):
        self.root = root or NOTEPAD
        self.title = title
        self.focused_node = focused
        self.invoked = []
        self.focus_calls = []
        self.text = {}

    def roots(self, *, depth=6, limit=400):
        return self.title, [self.root]

    def frontmost(self):
        return self.title

    def invoke(self, n, pattern="invoke"):
        if pattern not in n.patterns:
            raise Unsupported(f"no {pattern} pattern")
        self.invoked.append((n.name, pattern))

    def set_focus(self, n):
        self.focus_calls.append(uia.label_of(n))
        self.focused_node = n

    def focused(self, n):
        return self.focused_node is n

    def read_text(self, n):
        return self.text.get(n.automation_id, n.value)


class RecordingEvents:
    def __init__(self):
        self.calls = []

    def click(self, x, y, *, button="left", double=False):
        self.calls.append(("click", x, y))
        return {"x": x, "y": y}

    def type_text(self, text):
        self.calls.append(("type", text))
        return {"typed": text, "characters": len(text)}


class ScriptedIdle:
    def __init__(self, seconds):
        self.seconds = seconds

    def idle_seconds(self):
        return self.seconds


def windows(**kw):
    backend = kw.pop("uia", None) or FakeUia()
    return WindowsDriver(uia=backend, idle=ScriptedIdle(kw.pop("idle", 600)), **kw)


class ElementModelTests(unittest.TestCase):
    def test_control_types_map_to_the_macos_role_vocabulary(self):
        els = uia.flatten_uia([NOTEPAD], app="Notepad")
        roles = {e.label: e.role for e in els}
        self.assertEqual(roles["Save"], "button")
        self.assertEqual(roles["Untitled - Notepad"], "window")
        self.assertEqual(roles["Ready"], "text")
        self.assertEqual(roles["Word wrap"], "checkbox")
        self.assertIn("editor", [e.role for e in els])

    def test_every_control_type_has_a_role(self):
        self.assertEqual(set(uia.CONTROL_TYPES.values()), set(uia.ROLES))
        for control_type, role in uia.ROLES.items():
            self.assertTrue(role, control_type)
            self.assertEqual(role, role.lower())

    def test_offscreen_and_arealess_nodes_are_not_offered(self):
        labels = [e.label for e in uia.flatten_uia([NOTEPAD])]
        self.assertNotIn("Hidden", labels)          # offscreen
        self.assertNotIn("", labels)                # unnamed container
        self.assertIn("Save", labels)
        kept = uia.flatten_uia([NOTEPAD], keep_offscreen=True)
        self.assertIn("Hidden", [e.label for e in kept])

    def test_empty_editor_is_still_addressable_under_the_macos_label(self):
        els = uia.flatten_uia([NOTEPAD])
        editor = [e for e in els if e.role == "editor"]
        self.assertEqual(len(editor), 1)
        self.assertEqual(editor[0].label, "editable area")
        self.assertEqual(uia.SYNTHETIC_LABELS, SYNTHETIC_LABELS)

    def test_depth_and_limit_bite_the_same_way_as_macos(self):
        deep = node("window", "W", rect=(0, 0, 100, 100), children=[
            node("group", "G1", rect=(0, 0, 90, 90), children=[
                node("group", "G2", rect=(0, 0, 80, 80), children=[
                    node("button", "Deep", rect=(0, 0, 10, 10)),
                ]),
            ]),
        ])
        self.assertIn("Deep", [e.label for e in uia.flatten_uia([deep], depth=6)])
        self.assertNotIn("Deep", [e.label for e in uia.flatten_uia([deep], depth=2)])
        self.assertEqual(len(uia.flatten_uia([NOTEPAD], limit=2)), 2)

    def test_automation_id_wins_over_a_similar_label(self):
        els = uia.flatten_uia([NOTEPAD])
        self.assertEqual(uia.resolve_uia("1001", els).element.label, "Save")
        self.assertEqual(uia.resolve_uia("Save", els).element.label, "Save")
        self.assertEqual(uia.resolve_uia("save", els).element.label, "Save")


class PatternTests(unittest.TestCase):
    def test_press_prefers_invoke_then_the_other_action_patterns(self):
        els = {e.label: e for e in uia.flatten_uia([NOTEPAD])}
        self.assertEqual(uia.press_pattern(els["Save"]), "invoke")
        self.assertEqual(uia.press_pattern(els["Word wrap"]), "toggle")
        self.assertIsNone(uia.press_pattern(els["Ready"]))

    def test_plan_never_reaches_for_the_pointer_when_a_pattern_exists(self):
        els = {e.label: e for e in uia.flatten_uia([NOTEPAD])}
        self.assertEqual(uia.plan(els["Save"])["verb"], "press")
        self.assertEqual(uia.plan(els["editable area"])["verb"], "focus")
        label_only = uia.plan(els["Ready"])
        self.assertEqual(label_only["verb"], "click")
        self.assertIsNone(label_only["pattern"])

    def test_two_way_verification_helpers(self):
        self.assertTrue(uia.check_typed("", "skydive-lab", "skydive-lab").ok)
        self.assertFalse(uia.check_typed("", "", "skydive-lab").ok)
        self.assertFalse(uia.check_typed("abc", "abx", "skydive-lab").ok)
        self.assertFalse(uia.check_typed("", "", "").ok)
        self.assertIn("unchanged", uia.check_typed("", "", "x").why)

    def test_idle_seconds_handles_the_tick_wrap(self):
        self.assertEqual(uia.idle_seconds(10_000, 4_000), 6)
        self.assertEqual(uia.idle_seconds(1_000, 4_294_962_296), 6)  # wrapped
        self.assertEqual(uia.idle_seconds(9_000, 5_000), 4)         # just after input

    def test_dpi_scale(self):
        self.assertEqual(uia.dpi_scale(96), 1.0)
        self.assertEqual(uia.dpi_scale(192), 2.0)


class WindowsDriverTests(unittest.TestCase):
    def test_tree_comes_from_the_backend_and_says_so(self):
        d = windows()
        caps = d.capabilities()
        self.assertTrue(caps.tree)
        self.assertFalse(caps.capture)
        self.assertFalse(caps.input)
        self.assertFalse(caps.ready)
        self.assertIn("unverified", caps.reason)
        self.assertEqual(len(d.elements()), 5)  # window, editor, Save, Word wrap, Ready
        self.assertEqual(d.frontmost(), "Untitled - Notepad")

    def test_without_a_backend_the_tree_is_missing_not_empty(self):
        caps = WindowsDriver().capabilities()
        self.assertFalse(caps.tree)
        with self.assertRaises(Unsupported) as ctx:
            WindowsDriver().elements()
        self.assertIn("COM client", str(ctx.exception))

    def test_press_uses_invoke_and_never_the_pointer(self):
        backend, events = FakeUia(), RecordingEvents()
        d = windows(uia=backend, events=events, allow_foreground=True)
        saved = uia.resolve_uia("Save", d.elements()).element
        receipt = d.act("press", saved)
        self.assertEqual(backend.invoked, [("Save", "invoke")])
        self.assertEqual(events.calls, [])
        self.assertEqual(receipt["via"], "uia:invoke")

    def test_press_refuses_an_element_with_no_action_pattern(self):
        d = windows()
        ready = uia.resolve_uia("Ready", d.elements()).element
        with self.assertRaises(Unsupported):
            d.act("press", ready)

    def test_focus_is_verified_by_re_reading_the_element(self):
        backend = FakeUia()
        d = windows(uia=backend)
        editor = uia.resolve_uia("editable area", d.elements()).element
        receipt = d.act("focus", editor)
        self.assertEqual(backend.focus_calls, ["editable area"])
        self.assertTrue(receipt["verified"])
        self.assertIn("keyboard focus", receipt["why"])

    def test_focus_that_does_not_land_is_reported_not_assumed(self):
        class Stubborn(FakeUia):
            def set_focus(self, n):
                pass  # the app ignored it

        d = windows(uia=Stubborn())
        editor = uia.resolve_uia("editable area", d.elements()).element
        receipt = d.act("focus", editor)
        self.assertFalse(receipt["verified"])

    def test_typing_is_verified_against_the_control_text(self):
        backend = FakeUia()
        d = windows(uia=backend, events=RecordingEvents(), allow_foreground=True)
        editor = uia.resolve_uia("editable area", d.elements()).element
        d.act("type", None, "skydive-lab")
        backend.text["15"] = "skydive-lab"
        check = d.verify_typed(editor, "skydive-lab")
        self.assertTrue(check["ok"], check)
        self.assertEqual(check["seen"], "skydive-lab")

    def test_typing_that_lands_nowhere_fails_verification(self):
        backend = FakeUia()
        d = windows(uia=backend, events=RecordingEvents(), allow_foreground=True)
        editor = uia.resolve_uia("editable area", d.elements()).element
        d.act("type", None, "skydive-lab")
        backend.text["15"] = ""
        self.assertFalse(d.verify_typed(editor, "skydive-lab")["ok"])

    def test_read_text_needs_an_element_handle(self):
        d = windows()
        with self.assertRaises(Unsupported):
            d.read_text(Element("editor", "editable area", 0, 0, 10, 10, "ocr"))


class WindowsGateTests(unittest.TestCase):
    def test_busy_machine_refuses_before_any_event(self):
        events = RecordingEvents()
        d = windows(events=events, allow_foreground=True, idle=5)
        with self.assertRaises(ForegroundBusy):
            d.act("type", None, "hello")
        with self.assertRaises(ForegroundBusy):
            with d.foreground():
                pass
        self.assertEqual(events.calls, [])

    def test_gate_off_refuses_and_names_the_flag(self):
        d = windows(events=RecordingEvents())
        with self.assertRaises(Unsupported) as ctx:
            d.act("type", None, "hello")
        self.assertIn("allow_foreground=False", str(ctx.exception))

    def test_idle_machine_opens_a_session_and_gives_the_front_back(self):
        events = RecordingEvents()
        d = windows(events=events, allow_foreground=True, idle=300)
        restored = []
        with mock.patch.object(WindowsDriver, "_restore",
                               lambda self, app: restored.append(app) or {"restored": app}):
            with d.foreground(budget=30) as session:
                self.assertEqual(session["previous"], "Untitled - Notepad")
                d.act("type", None, "skydive-lab")
        self.assertEqual(events.calls, [("type", "skydive-lab")])
        self.assertEqual(restored, ["Untitled - Notepad"])

    def test_unreadable_idle_refuses_rather_than_guessing(self):
        d = windows(events=RecordingEvents(), allow_foreground=True, idle=None)
        with self.assertRaises(Unsupported):
            d.act("type", None, "hello")

    def test_capture_says_it_is_not_written(self):
        with self.assertRaises(Unsupported) as ctx:
            windows().capture()
        self.assertIn("not written", str(ctx.exception))


class ParityTests(unittest.TestCase):
    def test_describe_documents_the_chain_and_its_state(self):
        detail = WindowsDriver().describe()
        self.assertIn("CUIAutomation", detail["uia_plan"])
        self.assertEqual(detail["uia_plan"].count("->"), 5)
        self.assertEqual([s["step"] for s in detail["uia_chain"]], list(range(1, 10)))
        self.assertEqual(len(UIA_CHAIN), 9)
        for verb in ("tree", "capture", "key", "press", "focus", "read_text"):
            self.assertIn(verb, detail["verbs"])
            self.assertIn(verb, detail["state"])
        self.assertEqual(detail["state"]["tree"], "logic tested, COM missing")
        self.assertIsNone(detail["verbs"]["capture"])

    def test_never_claims_a_verified_windows_result(self):
        detail = WindowsDriver().describe()
        self.assertFalse(detail["verified"])
        for verb, state in detail["state"].items():
            if verb in ("press", "focus", "read_text"):
                self.assertEqual(state, "tested headless")

    def test_every_action_on_the_driver_surface_has_one_place_to_live(self):
        for verb in ACTIONS:
            self.assertIn(verb, WindowsDriver.describe(WindowsDriver())["verbs"])
