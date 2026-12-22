"""Windows' accessibility tree as data, so its logic runs without Windows.

The macOS driver can be exercised on this Mac because ApplicationServices is
here. UI Automation is not, and a COM client written blind is not evidence of
anything. What *can* be built and proven off-host is the half that does not
touch COM: the element model (control types -> the same role strings macOS
produces), the flattening rules (`depth`, `limit`, unnamed containers,
offscreen), the targeting (name, then automation id), the decision of which
control pattern to use for `press`, and the verification of a `focus` or a
`type` by reading the control back.

`driver_windows.WindowsDriver` takes this layer as its element model, and a
`UiaBackend` (a fake in tests, IUIAutomation on a real host) supplies the raw
tree. So every behaviour below is unit-tested by `test_driver_windows.py`,
while the COM call chain itself stays marked unverified in
`docs/drivers.md`.

Identifiers are transcribed from `UIAutomationClient.h` and were checked
against the Microsoft Learn identifier tables (control types, automation
element properties, control patterns, pattern-availability properties).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from .elements import Element

# --- identifiers (UIAutomationClient.h) ------------------------------------

CONTROL_TYPES = {
    "button": 50000, "calendar": 50001, "checkbox": 50002, "combobox": 50003,
    "edit": 50004, "hyperlink": 50005, "image": 50006, "listitem": 50007,
    "list": 50008, "menu": 50009, "menubar": 50010, "menuitem": 50011,
    "progressbar": 50012, "radiobutton": 50013, "scrollbar": 50014,
    "slider": 50015, "spinner": 50016, "statusbar": 50017, "tab": 50018,
    "tabitem": 50019, "text": 50020, "toolbar": 50021, "tooltip": 50022,
    "tree": 50023, "treeitem": 50024, "custom": 50025, "group": 50026,
    "thumb": 50027, "datagrid": 50028, "dataitem": 50029, "document": 50030,
    "splitbutton": 50031, "window": 50032, "pane": 50033, "header": 50034,
    "headeritem": 50035, "table": 50036, "titlebar": 50037, "separator": 50038,
    "semanticzoom": 50039, "appbar": 50040,
}

PROPERTIES = {
    "bounding_rectangle": 30001, "process_id": 30002, "control_type": 30003,
    "name": 30005, "has_keyboard_focus": 30008, "is_keyboard_focusable": 30009,
    "is_enabled": 30010, "automation_id": 30011, "class_name": 30012,
    "is_offscreen": 30022, "is_invoke_pattern_available": 30031,
    "is_value_pattern_available": 30043, "value_value": 30045,
}

PATTERNS = {
    "invoke": 10000, "value": 10002, "rangevalue": 10003, "scroll": 10004,
    "expandcollapse": 10005, "window": 10009, "selectionitem": 10010,
    "text": 10014, "toggle": 10015, "legacyiaccessible": 10018,
}

# The order `press` tries them in: the cheapest action that is really an
# action. `value` and `text` are read patterns, so they never appear here.
_PRESS_ORDER = ("invoke", "selectionitem", "toggle", "expandcollapse")

ROLES = {
    50000: "button", 50001: "calendar", 50002: "checkbox", 50003: "combo",
    50004: "field", 50005: "link", 50006: "image", 50007: "listitem",
    50008: "list", 50009: "menu", 50010: "menubar", 50011: "menuitem",
    50012: "progressbar", 50013: "radio", 50014: "scroll", 50015: "slider",
    50016: "spinner", 50017: "statusbar", 50018: "tabgroup", 50019: "tab",
    50020: "text", 50021: "toolbar", 50022: "tooltip", 50023: "outline",
    50024: "outlineitem", 50025: "custom", 50026: "group", 50027: "thumb",
    50028: "table", 50029: "row", 50030: "editor", 50031: "button",
    50032: "window", 50033: "pane", 50034: "header", 50035: "headeritem",
    50036: "table", 50037: "titlebar", 50038: "separator",
    50039: "semanticzoom", 50040: "appbar",
}

# Roles an empty element can still be, because typing into it is the point.
# Same two strings as driver_macos.SYNTHETIC_LABELS; a test pins them together.
EDITABLE_ROLES = ("field", "editor")
SYNTHETIC_LABELS = {"editor": "editable area", "field": "text field"}


def role_of(control_type: int) -> str:
    return ROLES.get(int(control_type), "custom")


def pattern_names(ids) -> tuple[str, ...]:
    """Pattern ids -> names in `PATTERNS`, unknown ids dropped."""
    by_id = {value: key for key, value in PATTERNS.items()}
    return tuple(sorted(by_id[i] for i in ids if i in by_id))


@dataclass
class UiaNode:
    """One automation element, as a backend reads it.

    `handle` is the backend's own pointer to the real element (an
    `IUIAutomationElement` once the COM client exists); `patterns` is the set
    of pattern names that element answers `GetCurrentPattern` for.
    """

    control_type: int = CONTROL_TYPES["pane"]
    name: str = ""
    automation_id: str = ""
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)  # left, top, width, height
    enabled: bool = True
    offscreen: bool = False
    focusable: bool = True
    focused: bool = False
    value: str = ""
    patterns: tuple[str, ...] = ()
    children: list[UiaNode] = field(default_factory=list)
    handle: object = None

    @property
    def role(self) -> str:
        return role_of(self.control_type)

    def with_value(self, value: str) -> UiaNode:
        return replace(self, value=value)


def text_of(node: UiaNode) -> str:
    """What the control holds right now: ValuePattern.Value, else TextPattern.

    A backend folds both into `value` because that is the only difference the
    caller cares about, and reading it back is how a `type` gets verified.
    """
    return node.value or ""


def label_of(node: UiaNode) -> str:
    """Name first, then the value a reader would already see on screen.

    An automation id is the last resort: it is what a programmer named the
    control, not what is drawn on it, and it stays reachable through
    resolve_uia regardless of the label.
    """
    if node.name:
        return node.name
    if node.value and node.role in ("text", "field", "editor"):
        return node.value
    if node.role in EDITABLE_ROLES:
        return SYNTHETIC_LABELS[node.role]
    return node.automation_id


def flatten_uia(roots: list[UiaNode], *, app: str = "", depth: int = 6,
                limit: int = 400, keep_offscreen: bool = False) -> list[Element]:
    """UI Automation control view -> labelled Elements, by macOS's rules.

    Same walk, same two filters: an element with no name is only kept when it
    is editable (you must click into it before typing), and an element with no
    area is walked but not emitted. Offscreen elements are dropped here rather
    than by the backend, because a list of things you cannot click is noise.
    """
    out: list[Element] = []

    def visit(node: UiaNode, level: int) -> None:
        if len(out) >= limit or level > depth:
            return
        if not keep_offscreen and node.offscreen:
            return
        role = node.role
        label = label_of(node)
        left, top, width, height = node.rect
        if label and width > 0 and height > 0:
            out.append(Element(role, label, int(left), int(top), int(width), int(height),
                               "ax", 1.0,
                               {"handle": node, "app": app, "uia_control_type": node.control_type,
                                "automation_id": node.automation_id,
                                "patterns": tuple(node.patterns)}))
        for kid in node.children:
            visit(kid, level + 1)

    for root in roots:
        visit(root, 1)
    return out


def find_by_automation_id(elements: list[Element], automation_id: str) -> Element | None:
    """`AutomationId` is the one identifier a UI test author controls."""
    wanted = automation_id.casefold()
    for el in elements:
        if str(el.meta.get("automation_id", "")).casefold() == wanted:
            return el
    return None


def resolve_uia(query: str, elements: list[Element]):
    """Automation id first, then the shared label scorer from `target`.

    A UIA automation id is a code, and `target.resolve` already ranks a code
    match above a visible label -- so the extra step here is only that an id is
    never satisfied by a fuzzy label collision.
    """
    from .target import resolve

    exact = find_by_automation_id(elements, query)
    if exact is not None:
        from .target import EXACT_WEIGHT, Resolution
        return Resolution(exact, EXACT_WEIGHT, "automation id")
    return resolve(query, elements)


def press_pattern(element: Element) -> str | None:
    """The pattern `press` should invoke, or None if there is no action pattern."""
    available = set(element.meta.get("patterns") or ())
    for name in _PRESS_ORDER:
        if name in available:
            return name
    return None


def plan(element: Element) -> dict:
    """How this element should be acted on, before any pointer moves.

    The rule is the cross-platform one: an accessibility action beats a
    pointer, a pointer beats nothing, and an editable control is focused and
    then read back rather than asked to invoke.
    """
    pattern = press_pattern(element)
    if pattern is not None:
        return {"verb": "press", "pattern": pattern,
                "why": f"{pattern} pattern available: an action, not a click"}
    if element.role in EDITABLE_ROLES:
        readable = ({"value", "text"} & set(element.meta.get("patterns") or ()))
        return {"verb": "focus", "pattern": next(iter(sorted(readable)), None),
                "why": "editable: focus it, type, then read the value back to verify"}
    return {"verb": "click", "pattern": None,
            "why": "no action pattern: pointer click at the element centre"}


@dataclass(frozen=True)
class Check:
    ok: bool
    why: str


def check_typed(before: str, after: str, expected: str) -> Check:
    """Did the keystrokes land? Read back, never assumed."""
    if not expected:
        return Check(False, "nothing was expected, so nothing can be verified")
    if expected in after:
        return Check(True, f"{expected!r} is in the control's text now ({after!r})")
    if after == before:
        return Check(False, f"text is unchanged ({after!r}): the keystrokes went elsewhere")
    return Check(False, f"{expected!r} is not in the control's text ({after!r})")


def check_focused(node: UiaNode, focused: bool | None = None) -> Check:
    """Did the focus land? The platform's answer beats the one we asked for."""
    got = node.focused if focused is None else bool(focused)
    name = node.name or node.role
    if got:
        return Check(True, f"{name!r} reports keyboard focus")
    return Check(False, f"{name!r} does not report keyboard focus")


def idle_seconds(now_ms: int, last_input_ms: int, *, wrap: int = 1 << 32) -> int:
    """`GetLastInputInfo` -> whole seconds since the last real input.

    `dwTime` is a 32-bit tick count, so it wraps about every 49.7 days, which
    is what the modulo is for. This is the analogue of `HIDIdleTime`.
    """
    return max(0, ((int(now_ms) - int(last_input_ms)) % wrap) // 1000)


def dpi_scale(dpi: int) -> float:
    """96 dpi is 100%: a DPI-aware process gets physical pixels from UIA."""
    return round(max(int(dpi), 96) / 96, 3)
