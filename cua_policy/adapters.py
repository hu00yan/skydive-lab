"""Tree adapters: platform accessibility data -> `TreeNode`s, pure data.

No COM, no PyObjC, no ctypes here. Each adapter takes plain dicts/lists that a
host-specific collector produced (the same attributes `harness/driver_macos.py`
reads with `CtypesAX.attr`, and the same properties `harness/uia.py` reads
from UI Automation) and normalises them into the library's node model.

macOS AX mapping
----------------
AX attribute          -> TreeNode field
AXRole                -> role, via `AX_ROLES` (AXButton -> button,
                         AXTextArea -> editor, AXPopUpButton -> popup, ...)
AXTitle / AXDescription / AXValue(str)
                      -> label (first non-empty; editable roles without one
                         get the synthetic "editable area" / "text field")
AXPosition + AXSize   -> rect (only when size > 0)
AXEnabled             -> state["enabled"]
AXActions             -> state["actions"]
children              -> walked recursively, `path` = child indices
                         (a flat list keeps its own `path` field if present)
color/colour/fill/bg  -> state[...] (optional, when an observer records it)

Windows UIA mapping
-------------------
UIA property          -> TreeNode field
ControlType (name or id) -> role, via `UIA_ROLES` (Button 50000 -> button,
                         CheckBox 50002 -> checkbox, Edit 50004 -> field,
                         Document 50030 -> editor, SplitButton 50031 ->
                         menubutton, ListItem 50007 -> item, TreeItem 50024 ->
                         row, DataItem 50029 -> cell, ...)
Name -> label (fallback: Value for text/field/editor, synthetic label for an
         unnamed editable control, then AutomationId)
BoundingRectangle     -> rect: [left, top, right, bottom] or {left,top,right,
                         bottom} or {x,y,w,h}; converted to x=left, y=top,
                         w=right-left, h=bottom-top
IsEnabled             -> state["enabled"]
IsOffscreen           -> dropped unless `include_hidden=True`
Patterns / patterns   -> state["actions"]
children              -> walked recursively, `path` = child indices

"""
from __future__ import annotations

from typing import Any, Iterable

from .nodes import Rect, Tree, TreeNode, visible_nodes

SYNTHETIC_LABELS = {"editor": "editable area", "field": "text field"}

# --- macOS AX -----------------------------------------------------------------

AX_ROLES = {
    "AXButton": "button",
    "AXStaticText": "text",
    "AXTextField": "field",
    "AXTextArea": "editor",
    "AXMenuItem": "menuitem",
    "AXMenu": "menu",
    "AXMenuBar": "menubar",
    "AXMenuBarItem": "menubaritem",
    "AXCheckBox": "checkbox",
    "AXRadioButton": "radio",
    "AXPopUpButton": "popup",
    "AXComboBox": "combo",
    "AXRow": "row",
    "AXCell": "cell",
    "AXLink": "link",
    "AXWindow": "window",
    "AXTabGroup": "tabgroup",
    "AXSlider": "slider",
    "AXScrollArea": "scroll",
    "AXToolbar": "toolbar",
    "AXTable": "table",
    "AXOutline": "outline",
    "AXImage": "image",
    "AXSeparator": "separator",
    "AXGroup": "group",
    "AXDisclosureTriangle": "button",
    "AXMenuButton": "menubutton",
}


def normalise_ax_role(role: str | None) -> str:
    if not role:
        return "ax"
    return AX_ROLES.get(role, (role[2:].lower() if role.startswith("AX") else role.lower()))


def _ax_point(value: Any) -> tuple[int, int] | None:
    if isinstance(value, dict):
        if "x" in value and "y" in value:
            return int(value["x"]), int(value["y"])
        return None
    if isinstance(value, (list, tuple)):
        if len(value) == 3 and value[0] == "point":
            return int(value[1]), int(value[2])
        if len(value) == 2:
            return int(value[0]), int(value[1])
    return None


def _ax_size(value: Any) -> tuple[int, int] | None:
    if isinstance(value, dict):
        if "w" in value and "h" in value:
            return int(value["w"]), int(value["h"])
        if "width" in value and "height" in value:
            return int(value["width"]), int(value["height"])
        return None
    if isinstance(value, (list, tuple)):
        if len(value) == 3 and value[0] == "size":
            return int(value[1]), int(value[2])
        if len(value) == 2:
            return int(value[0]), int(value[1])
    return None


def _ax_label(record: dict, role: str) -> str:
    for key in ("AXTitle", "AXDescription"):
        value = record.get(key)
        if isinstance(value, str) and value:
            return value
    value = record.get("AXValue")
    if isinstance(value, str) and value:
        return value
    if role in SYNTHETIC_LABELS:
        return SYNTHETIC_LABELS[role]
    return ""


def ax_to_node(record: dict, default_path: tuple[int, ...] = ()) -> TreeNode | None:
    """One AX attribute dict -> TreeNode, or None when unaddressable."""
    role = normalise_ax_role(record.get("AXRole") or record.get("role"))
    label = _ax_label(record, role)
    position = _ax_point(record.get("AXPosition")) or _ax_point(record.get("position"))
    size = _ax_size(record.get("AXSize")) or _ax_size(record.get("size"))
    if position is not None and size is not None:
        x, y = position
        w, h = size
    elif "rect" in record:
        r = record["rect"]
        x, y, w, h = (int(r["x"]), int(r["y"]), int(r["w"]), int(r["h"]))
    else:
        return None
    if w <= 0 or h <= 0 or not label:
        return None
    path = tuple(record.get("path", default_path))
    actions = list(record.get("AXActions") or record.get("actions") or ())
    state: dict = {
        "enabled": bool(record.get("AXEnabled", record.get("enabled", True))),
        "visible": bool(record.get("AXVisible", record.get("visible", True))),
        "actions": actions,
    }
    for key in ("color", "colour", "fill", "bg", "background"):
        if record.get(key):
            state[key] = record[key]
    node_id = str(record.get("id") or record.get("AXIdentifier")
                  or "ax:" + ".".join(str(p) for p in path))
    return TreeNode(node_id, role, label, Rect(x, y, w, h), path, state)


def _walk(raw: Any, visit, path: tuple[int, ...], level: int, max_depth: int,
          limit: int, counter: list[int]) -> None:
    """Depth-first walk over either a nested tree or a flat record list."""
    if counter[0] >= limit or level > max_depth:
        return
    if isinstance(raw, dict):
        if "children" in raw and isinstance(raw["children"], list):
            visit(raw, path, level)
            for index, kid in enumerate(raw["children"]):
                _walk(kid, visit, path + (index,), level + 1, max_depth, limit, counter)
        else:
            visit(raw, path, level)
        return
    if isinstance(raw, (list, tuple)):
        for index, item in enumerate(raw):
            if counter[0] >= limit:
                return
            if isinstance(item, dict) and "path" in item:
                p = tuple(item["path"])
            else:
                p = path + (index,)
            if isinstance(item, dict) and "children" in item and isinstance(item["children"], list):
                visit(item, p, level)
                for child_index, kid in enumerate(item["children"]):
                    _walk(kid, visit, p + (child_index,), level + 1, max_depth, limit, counter)
            else:
                visit(item, p, level)


class MacAXAdapter:
    """Adapter for macOS Accessibility attribute dictionaries (pure data)."""

    name = "macos-ax"

    def __init__(self, *, include_hidden: bool = False, limit: int = 4000,
                 max_depth: int = 14):
        self.include_hidden = include_hidden
        self.limit = limit
        self.max_depth = max_depth

    def adapt(self, raw: Any, *, window=None, screen=(1440, 900),
              visible_only: bool = False) -> list[TreeNode]:
        if isinstance(raw, Tree):
            nodes = raw.nodes
        elif isinstance(raw, list) and all(isinstance(x, TreeNode) for x in raw):
            nodes = list(raw)
        else:
            nodes = []
            counter = [0]

            def visit(record: dict, path: tuple[int, ...], level: int) -> None:
                node = ax_to_node(record, path)
                if node is None:
                    return
                if not self.include_hidden and not node.state.get("visible", True):
                    return
                nodes.append(node)
                counter[0] += 1

            _walk(raw, visit, (), 1, self.max_depth, self.limit, counter)
        if visible_only:
            nodes = visible_nodes(nodes, window, screen)
        return nodes


# --- Windows UI Automation ----------------------------------------------------

UIA_ROLES = {
    50000: "button", 50001: "calendar", 50002: "checkbox", 50003: "combo",
    50004: "field", 50005: "link", 50006: "image", 50007: "item",
    50008: "list", 50009: "menu", 50010: "menubar", 50011: "menuitem",
    50012: "progressbar", 50013: "radio", 50014: "scroll", 50015: "slider",
    50016: "slider", 50017: "statusbar", 50018: "tabgroup", 50019: "tab",
    50020: "text", 50021: "toolbar", 50022: "tooltip", 50023: "outline",
    50024: "row", 50025: "custom", 50026: "group", 50027: "thumb",
    50028: "table", 50029: "cell", 50030: "editor", 50031: "menubutton",
    50032: "window", 50033: "pane", 50034: "header", 50035: "headeritem",
    50036: "table", 50037: "titlebar", 50038: "separator",
    50039: "semanticzoom", 50040: "appbar",
}

UIA_ROLE_NAMES = {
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


def normalise_uia_role(value: Any) -> str:
    if value is None:
        return "custom"
    if isinstance(value, str):
        key = value.strip().lower().replace(" ", "").replace("_", "")
        if key.isdigit():
            return UIA_ROLES.get(int(key), "custom")
        if key in UIA_ROLE_NAMES:
            return UIA_ROLES[UIA_ROLE_NAMES[key]]
        if key.startswith("uia") and key.endswith("controltypeid"):
            stem = key[3:-13]
            if stem in UIA_ROLE_NAMES:
                return UIA_ROLES[UIA_ROLE_NAMES[stem]]
        return value.strip().lower()
    return UIA_ROLES.get(int(value), "custom")


def _uia_rect(record: dict) -> tuple[int, int, int, int] | None:
    raw = record.get("BoundingRectangle") or record.get("bounding_rectangle") or record.get("rect")
    if isinstance(raw, dict):
        low = {str(k).lower(): v for k, v in raw.items()}
        if all(k in low for k in ("left", "top", "right", "bottom")):
            left, top, right, bottom = (int(low["left"]), int(low["top"]),
                                        int(low["right"]), int(low["bottom"]))
            return left, top, right - left, bottom - top
        if all(k in low for k in ("x", "y", "w", "h")):
            return int(low["x"]), int(low["y"]), int(low["w"]), int(low["h"])
        return None
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        left, top, right, bottom = (int(v) for v in raw)
        return left, top, right - left, bottom - top
    if all(k in record for k in ("left", "top", "right", "bottom")):
        left, top, right, bottom = (int(record[k]) for k in ("left", "top", "right", "bottom"))
        return left, top, right - left, bottom - top
    return None


def _uia_label(record: dict, role: str) -> str:
    for key in ("Name", "name"):
        value = record.get(key)
        if isinstance(value, str) and value:
            return value
    for key in ("Value", "value", "ValueValue"):
        value = record.get(key)
        if isinstance(value, str) and value and role in ("text", "field", "editor"):
            return value
    if role in SYNTHETIC_LABELS:
        return SYNTHETIC_LABELS[role]
    for key in ("AutomationId", "automation_id"):
        value = record.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def uia_to_node(record: dict, default_path: tuple[int, ...] = ()) -> TreeNode | None:
    """One UIA property dict -> TreeNode, or None when unaddressable/offscreen."""
    role = normalise_uia_role(record.get("ControlType", record.get("control_type",
                                                                  record.get("role"))))
    if record.get("IsOffscreen", record.get("is_offscreen", False)):
        return None
    rect = _uia_rect(record)
    if rect is None:
        return None
    x, y, w, h = rect
    if w <= 0 or h <= 0:
        return None
    label = _uia_label(record, role)
    if not label:
        return None
    path = tuple(record.get("path", default_path))
    patterns = record.get("Patterns") or record.get("patterns") or record.get("actions") or []
    state: dict = {
        "enabled": bool(record.get("IsEnabled", record.get("is_enabled", True))),
        "visible": not bool(record.get("IsOffscreen", record.get("is_offscreen", False))),
        "actions": list(patterns),
    }
    for key in ("color", "colour", "fill", "bg", "background"):
        if record.get(key):
            state[key] = record[key]
    node_id = str(record.get("id") or record.get("AutomationId")
                  or record.get("automation_id")
                  or "uia:" + ".".join(str(p) for p in path))
    return TreeNode(node_id, role, label, Rect(x, y, w, h), path, state)


class WindowsUiaAdapter:
    """Adapter for Windows UI Automation property dicts (pure data, no COM)."""

    name = "windows-uia"

    def __init__(self, *, include_hidden: bool = False, limit: int = 4000,
                 max_depth: int = 14):
        self.include_hidden = include_hidden
        self.limit = limit
        self.max_depth = max_depth

    def adapt(self, raw: Any, *, window=None, screen=(1440, 900),
              visible_only: bool = False) -> list[TreeNode]:
        if isinstance(raw, Tree):
            nodes = raw.nodes
        elif isinstance(raw, list) and all(isinstance(x, TreeNode) for x in raw):
            nodes = list(raw)
        else:
            nodes = []
            counter = [0]

            def visit(record: dict, path: tuple[int, ...], level: int) -> None:
                if not self.include_hidden and record.get(
                        "IsOffscreen", record.get("is_offscreen", False)):
                    return
                node = uia_to_node(record, path)
                if node is None:
                    return
                nodes.append(node)
                counter[0] += 1

            _walk(raw, visit, (), 1, self.max_depth, self.limit, counter)
        if visible_only:
            nodes = visible_nodes(nodes, window, screen)
        return nodes


def adapt(raw: Any, *, platform: str = "ax", window=None,
          screen=(1440, 900), visible_only: bool = False) -> list[TreeNode]:
    """Convenience dispatcher: `platform` is "ax"/"macos"/"macOS" or "uia"/"windows"."""
    key = platform.lower()
    adapter = WindowsUiaAdapter() if key in ("uia", "windows", "win") else MacAXAdapter()
    return adapter.adapt(raw, window=window, screen=screen, visible_only=visible_only)


AX_ROLE_NAMES = {
    "button": "AXButton", "checkbox": "AXCheckBox", "radio": "AXRadioButton",
    "popup": "AXPopUpButton", "combo": "AXComboBox", "field": "AXTextField",
    "editor": "AXTextArea", "text": "AXStaticText", "image": "AXImage",
    "menubutton": "AXMenuButton", "menuitem": "AXMenuItem", "menu": "AXMenu",
    "row": "AXRow", "cell": "AXCell", "link": "AXLink", "slider": "AXSlider",
    "tab": "AXTabGroup", "window": "AXWindow", "separator": "AXSeparator",
}


def node_to_ax(node: TreeNode) -> dict:
    """TreeNode -> an AX-shaped attribute dict (useful for round-trip tests)."""
    return {
        "AXRole": AX_ROLE_NAMES.get(node.role, "AX" + node.role.title()),
        "AXTitle": node.label,
        "AXPosition": ["point", node.x, node.y],
        "AXSize": ["size", node.w, node.h],
        "AXEnabled": node.state.get("enabled", True),
        "AXActions": list(node.state.get("actions", [])),
        "path": list(node.path),
        "id": node.id,
    }


def node_to_uia(node: TreeNode) -> dict:
    """TreeNode -> a UIA-shaped property dict (useful for round-trip tests)."""
    reverse = {role: cid for cid, role in UIA_ROLES.items()}
    return {
        "ControlType": reverse.get(node.role, 50025),
        "Name": node.label,
        "BoundingRectangle": [node.x, node.y, node.x + node.w, node.y + node.h],
        "IsEnabled": node.state.get("enabled", True),
        "IsOffscreen": not node.state.get("visible", True),
        "AutomationId": node.id,
        "Patterns": list(node.state.get("actions", [])),
        "path": list(node.path),
    }
