"""macOS hands and eyes, through ApplicationServices and CoreGraphics only.

Nothing to install: the accessibility tree, pointer, keyboard and scroll come
from `ctypes` bindings to the frameworks that ship with the OS, and screenshots
come from `screencapture`. What the process can actually do is asked of the OS
(`AXIsProcessTrusted`, a real capture attempt) rather than assumed, because a
denied permission and a blank screen look identical from the inside.

Two TCC grants matter, and they belong to *this* process tree:

    Accessibility      reading the tree, posting clicks and keys
    Screen Recording   taking screenshots

Both are per-process. A child of the app that holds the grants inherits them;
`osascript` does not, which is why the AppleScript path in `screen.py` reports
"not allowed assistive access" on a machine where accessibility is in fact on.
"""

from __future__ import annotations

import contextlib
import ctypes
import math
import shutil
import subprocess
import tempfile
import time
from ctypes import (POINTER, Structure, byref, c_bool, c_char_p, c_double,
                    c_int32, c_int64, c_long, c_uint16, c_uint32, c_uint64, c_void_p)
from pathlib import Path

from .driver import Capabilities, Driver, ForegroundBusy, ForegroundGate, Unsupported  # noqa: F401
from .elements import Element

_AS_PATH = "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
_CF_PATH = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_CG_PATH = "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
_HB_PATH = ("/System/Library/Frameworks/Carbon.framework/Frameworks/"
            "HIToolbox.framework/HIToolbox")
UTF8 = 0x08000100

kCGEventLeftMouseDown = 1
kCGEventLeftMouseUp = 2
kCGEventRightMouseDown = 3
kCGEventRightMouseUp = 4
kCGEventMouseMoved = 5
kCGEventLeftMouseDragged = 6
kCGHIDEventTap = 0
kCGScrollEventUnitLine = 1
kCGEventSourceStateHIDSystemState = 1
kAXValueCGPointType = 1
kAXValueCGSizeType = 2


class CGPoint(Structure):
    _fields_ = [("x", c_double), ("y", c_double)]


class CGSize(Structure):
    _fields_ = [("width", c_double), ("height", c_double)]


class CGRect(Structure):
    _fields_ = [("origin", CGPoint), ("size", CGSize)]


def _geometry(kind: str, a: float, b: float):
    """A point/size tuple, or None when the OS reports a non-finite value.

    Some windows (System Settings' deep panes) answer AXPosition/AXSize with
    +/-inf; `int()` on that raises OverflowError and would otherwise abort a
    whole tree read. The node is skipped like an unlabelled one instead.
    """
    if not (math.isfinite(a) and math.isfinite(b)):
        return None
    return (kind, int(a), int(b))


def _finite_geometry(point, size) -> bool:
    """Both AX geometry tuples carry four finite numbers."""
    try:
        return all(math.isfinite(float(v)) for v in (point[1], point[2],
                                                     size[1], size[2]))
    except (TypeError, ValueError, IndexError):
        return False


_LIBS: dict[str, ctypes.CDLL] = {}


def _libs():
    if not _LIBS:
        asx = ctypes.cdll.LoadLibrary(_AS_PATH)
        cf = ctypes.cdll.LoadLibrary(_CF_PATH)
        cg = ctypes.cdll.LoadLibrary(_CG_PATH)

        cf.CFStringCreateWithCString.restype = c_void_p
        cf.CFStringCreateWithCString.argtypes = [c_void_p, c_char_p, c_uint32]
        cf.CFStringGetCString.restype = c_bool
        cf.CFStringGetCString.argtypes = [c_void_p, c_char_p, c_long, c_uint32]
        cf.CFGetTypeID.restype = c_long
        cf.CFGetTypeID.argtypes = [c_void_p]
        cf.CFStringGetTypeID.restype = c_long
        cf.CFURLGetTypeID.restype = c_long
        cf.CFURLGetString.restype = c_void_p
        cf.CFURLGetString.argtypes = [c_void_p]
        cf.CFArrayGetTypeID.restype = c_long
        cf.CFBooleanGetTypeID.restype = c_long
        cf.CFNumberGetTypeID.restype = c_long
        cf.CFBooleanGetValue.restype = c_bool
        cf.CFBooleanGetValue.argtypes = [c_void_p]
        cf.CFArrayGetCount.restype = c_long
        cf.CFArrayGetCount.argtypes = [c_void_p]
        cf.CFArrayGetValueAtIndex.restype = c_void_p
        cf.CFArrayGetValueAtIndex.argtypes = [c_void_p, c_long]
        cf.CFDictionaryGetValue.restype = c_void_p
        cf.CFDictionaryGetValue.argtypes = [c_void_p, c_void_p]
        cf.CFNumberGetValue.restype = c_bool
        cf.CFNumberGetValue.argtypes = [c_void_p, c_int32, c_void_p]
        cf.CFRelease.argtypes = [c_void_p]
        cf.CFRelease.restype = None
        cf.CFEqual.restype = c_bool
        cf.CFEqual.argtypes = [c_void_p, c_void_p]
        cf.CFDictionaryCreate.restype = c_void_p
        cf.CFDictionaryCreate.argtypes = [c_void_p, POINTER(c_void_p), POINTER(c_void_p),
                                          c_long, c_void_p, c_void_p]

        hb = ctypes.cdll.LoadLibrary(_HB_PATH)
        hb.TISCopyCurrentKeyboardInputSource.restype = c_void_p
        hb.TISCopyCurrentKeyboardInputSource.argtypes = []
        hb.TISCreateInputSourceList.restype = c_void_p
        hb.TISCreateInputSourceList.argtypes = [c_void_p, c_bool]
        hb.TISGetInputSourceProperty.restype = c_void_p
        hb.TISGetInputSourceProperty.argtypes = [c_void_p, c_void_p]
        hb.TISSelectInputSource.restype = c_int32
        hb.TISSelectInputSource.argtypes = [c_void_p]

        asx.AXIsProcessTrusted.restype = c_bool
        asx.AXUIElementCreateApplication.restype = c_void_p
        asx.AXUIElementCreateApplication.argtypes = [c_int32]
        asx.AXUIElementCreateSystemWide.restype = c_void_p
        asx.AXUIElementGetTypeID.restype = c_long
        asx.AXUIElementCopyAttributeValue.restype = c_int32
        asx.AXUIElementCopyAttributeValue.argtypes = [c_void_p, c_void_p, POINTER(c_void_p)]
        asx.AXUIElementCopyActionNames.restype = c_int32
        asx.AXUIElementCopyActionNames.argtypes = [c_void_p, POINTER(c_void_p)]
        asx.AXUIElementPerformAction.restype = c_int32
        asx.AXUIElementPerformAction.argtypes = [c_void_p, c_void_p]
        asx.AXValueGetType.restype = c_int32
        asx.AXValueGetType.argtypes = [c_void_p]
        asx.AXValueGetTypeID.restype = c_long
        asx.AXValueGetValue.restype = c_bool
        asx.AXValueGetValue.argtypes = [c_void_p, c_int32, c_void_p]

        cg.CGWindowListCopyWindowInfo.restype = c_void_p
        cg.CGWindowListCopyWindowInfo.argtypes = [c_uint32, c_uint32]
        cg.CGEventCreateMouseEvent.restype = c_void_p
        cg.CGEventCreateMouseEvent.argtypes = [c_void_p, c_uint32, CGPoint, c_uint32]
        cg.CGEventCreateKeyboardEvent.restype = c_void_p
        cg.CGEventCreateKeyboardEvent.argtypes = [c_void_p, c_uint16, c_bool]
        cg.CGEventCreateScrollWheelEvent.restype = c_void_p
        cg.CGEventSetFlags.restype = None
        cg.CGEventSetFlags.argtypes = [c_void_p, c_int64]
        cg.CGEventSetIntegerValueField.restype = None
        cg.CGEventSetIntegerValueField.argtypes = [c_void_p, c_uint32, c_int64]
        cg.CGEventKeyboardSetUnicodeString.restype = None
        cg.CGEventKeyboardSetUnicodeString.argtypes = [c_void_p, c_long, POINTER(c_uint16)]
        cg.CGEventPost.restype = None
        cg.CGEventPost.argtypes = [c_uint32, c_void_p]
        cg.CGEventSourceFlagsState.restype = c_uint64
        cg.CGEventSourceFlagsState.argtypes = [c_int32]
        cg.CGEventCreate.restype = c_void_p
        cg.CGEventGetLocation.restype = CGPoint
        cg.CGEventGetLocation.argtypes = [c_void_p]
        cg.CGMainDisplayID.restype = c_uint32
        cg.CGDisplayPixelsWide.restype = ctypes.c_size_t
        cg.CGDisplayPixelsWide.argtypes = [c_uint32]
        cg.CGDisplayBounds.restype = CGRect
        cg.CGDisplayBounds.argtypes = [c_uint32]
        cg.CGDisplayCopyDisplayMode.restype = c_void_p
        cg.CGDisplayCopyDisplayMode.argtypes = [c_uint32]
        cg.CGDisplayModeGetPixelWidth.restype = ctypes.c_size_t
        cg.CGDisplayModeGetPixelWidth.argtypes = [c_void_p]
        cg.CGDisplayModeGetWidth.restype = ctypes.c_size_t
        cg.CGDisplayModeGetWidth.argtypes = [c_void_p]
        _LIBS.update(asx=asx, cf=cf, cg=cg, hb=hb)
    return _LIBS


def _kCFBooleanTrue():
    cf = _libs()["cf"]
    cf.kCFBooleanTrue.restype = c_void_p
    try:
        return ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue").value
    except ValueError:
        return None


def _cfstr(text: str):
    return _libs()["cf"].CFStringCreateWithCString(None, text.encode(), UTF8)


def _to_str(value) -> str | None:
    if not value:
        return None
    buf = ctypes.create_string_buffer(4096)
    if _libs()["cf"].CFStringGetCString(value, buf, 4096, UTF8):
        return buf.value.decode("utf-8", "replace")
    return None


ROLE_MAP = {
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
}


def normalise_role(role: str | None) -> str:
    if not role:
        return "ax"
    return ROLE_MAP.get(role, (role[2:].lower() if role.startswith("AX") else role.lower()))


_NS_FRONT: tuple | None = None


def ns_frontmost_pid() -> int | None:
    """The frontmost application's pid via NSWorkspace (works with no windows)."""
    global _NS_FRONT
    if _NS_FRONT is None:
        try:
            ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")
            objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.A.dylib")
            objc.objc_getClass.restype = c_void_p
            objc.objc_getClass.argtypes = [c_char_p]
            objc.sel_registerName.restype = c_void_p
            objc.sel_registerName.argtypes = [c_char_p]
            msg_id = ctypes.CFUNCTYPE(c_void_p, c_void_p, c_void_p)(("objc_msgSend", objc))
            msg_int = ctypes.CFUNCTYPE(c_int32, c_void_p, c_void_p)(("objc_msgSend", objc))
            _NS_FRONT = (objc, msg_id, msg_int)
        except Exception:  # noqa: BLE001 - missing AppKit only removes the preference
            _NS_FRONT = False
    if not _NS_FRONT:
        return None
    objc, msg_id, msg_int = _NS_FRONT
    try:
        def sel(name: str):
            return objc.sel_registerName(name.encode())
        workspace = msg_id(objc.objc_getClass(b"NSWorkspace"), sel("sharedWorkspace"))
        app = msg_id(workspace, sel("frontmostApplication"))
        return int(msg_int(app, sel("processIdentifier"))) or None
    except Exception:  # noqa: BLE001
        return None


def ls_frontmost_pid() -> int | None:
    """The frontmost app's pid from LaunchServices, read fresh on every call.

    NSWorkspace's `frontmostApplication` stayed at the process's launch-time
    app in a ctypes-only process (Finder came forward while it kept answering
    river-pilot), so it cannot confirm an activation. `lsappinfo front` is the
    live answer from launchd's LaunchServices database.
    """
    try:
        front = subprocess.run(["lsappinfo", "front"], capture_output=True,
                               text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = (front.stdout or "").strip().splitlines()
    if not lines or "ASN:" not in lines[0]:
        return None
    asn = "ASN:" + lines[0].split("ASN:", 1)[1].split()[0].rstrip(":")
    try:
        info = subprocess.run(["lsappinfo", "info", "-only", "pid", asn],
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    for token in (info.stdout or "").replace("=", " ").split():
        if token.isdigit():
            return int(token)
    return None


def _norm_app(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())


def same_app(app: str, front: str | None) -> bool:
    """Compare app names across spellings: `river-pilot` vs `River Pilot`."""
    if not front:
        return False
    a, b = _norm_app(app), _norm_app(front)
    return bool(a and b and (a in b or b in a))


class CtypesAX:
    """The accessibility tree, as the OS exposes it. Swappable for tests."""

    def trusted(self) -> bool:
        return bool(_libs()["asx"].AXIsProcessTrusted())

    def app(self, pid: int):
        return _libs()["asx"].AXUIElementCreateApplication(int(pid))

    def system_wide(self):
        return _libs()["asx"].AXUIElementCreateSystemWide()

    def attr(self, element, name: str):
        """One attribute, converted to a Python value: str, bool, tuple, list."""
        asx, cf = _libs()["asx"], _libs()["cf"]
        out = c_void_p()
        err = asx.AXUIElementCopyAttributeValue(element, _cfstr(name), byref(out))
        if err != 0 or not out.value:
            return None
        value = out.value
        tid = cf.CFGetTypeID(value)
        if tid == cf.CFStringGetTypeID():
            return _to_str(value)
        if tid == cf.CFURLGetTypeID():
            return _to_str(cf.CFURLGetString(value))
        if tid == cf.CFBooleanGetTypeID():
            return bool(cf.CFBooleanGetValue(value))
        if tid == cf.CFArrayGetTypeID():
            n = cf.CFArrayGetCount(value)
            return [cf.CFArrayGetValueAtIndex(value, i) for i in range(n)]
        if tid == cf.CFNumberGetTypeID():
            num = c_double()
            return num.value if cf.CFNumberGetValue(value, 13, byref(num)) else None
        if tid == asx.AXValueGetTypeID():
            kind = asx.AXValueGetType(value)
            if kind == kAXValueCGPointType:
                p = CGPoint()
                if asx.AXValueGetValue(value, kind, byref(p)):
                    return _geometry("point", p.x, p.y)
                return None
            if kind == kAXValueCGSizeType:
                s = CGSize()
                if asx.AXValueGetValue(value, kind, byref(s)):
                    return _geometry("size", s.width, s.height)
                return None
            return None
        if tid == asx.AXUIElementGetTypeID():
            return value
        return None

    def children(self, element) -> list:
        kids = self.attr(element, "AXChildren")
        return kids if isinstance(kids, list) else []

    def actions(self, element) -> list[str]:
        asx, cf = _libs()["asx"], _libs()["cf"]
        out = c_void_p()
        if asx.AXUIElementCopyActionNames(element, byref(out)) != 0 or not out.value:
            return []
        n = cf.CFArrayGetCount(out.value)
        names = []
        for i in range(n):
            name = _to_str(cf.CFArrayGetValueAtIndex(out.value, i))
            if name:
                names.append(name)
        return names

    def perform(self, element, action: str = "AXPress") -> int:
        return _libs()["asx"].AXUIElementPerformAction(element, _cfstr(action))

    def focused_element(self):
        """The system-wide focused element, whoever owns it."""
        return self.attr(self.system_wide(), "AXFocusedUIElement")

    def equal(self, a, b) -> bool:
        return bool(_libs()["cf"].CFEqual(a, b))

    def focus(self, element) -> int:
        asx = _libs()["asx"]
        asx.AXUIElementSetAttributeValue.restype = c_int32
        asx.AXUIElementSetAttributeValue.argtypes = [c_void_p, c_void_p, c_void_p]
        return asx.AXUIElementSetAttributeValue(element, _cfstr("AXFocused"), _kCFBooleanTrue())

    def set_value(self, element, value: str) -> int:
        """AXValue = value: background text entry with no keyboard events."""
        asx = _libs()["asx"]
        asx.AXUIElementSetAttributeValue.restype = c_int32
        asx.AXUIElementSetAttributeValue.argtypes = [c_void_p, c_void_p, c_void_p]
        return asx.AXUIElementSetAttributeValue(element, _cfstr("AXValue"), _cfstr(value))

    def window_list(self) -> list[dict]:
        """On-screen windows, front to back, with owner pid and name."""
        cf = _libs()["cf"]
        raw = _libs()["cg"].CGWindowListCopyWindowInfo(1, 0)
        if not raw:
            return []
        out = []
        for i in range(cf.CFArrayGetCount(raw)):
            entry = cf.CFArrayGetValueAtIndex(raw, i)
            layer = c_int32()
            pid = c_int32()
            wid = c_int32()
            cf.CFNumberGetValue(cf.CFDictionaryGetValue(entry, _cfstr("kCGWindowLayer")), 3, byref(layer))
            cf.CFNumberGetValue(cf.CFDictionaryGetValue(entry, _cfstr("kCGWindowOwnerPID")), 3, byref(pid))
            cf.CFNumberGetValue(cf.CFDictionaryGetValue(entry, _cfstr("kCGWindowNumber")), 3, byref(wid))
            out.append({"layer": layer.value, "pid": pid.value, "id": wid.value,
                        "owner": _to_str(cf.CFDictionaryGetValue(entry, _cfstr("kCGWindowOwnerName"))),
                        "title": _to_str(cf.CFDictionaryGetValue(entry, _cfstr("kCGWindowName")))})
        return out

    def front_pid(self) -> int | None:
        """The frontmost application, preferring NSWorkspace.

        A windowless app (Finder right after its last window closed) can own
        the menu bar while the CGWindow list still starts with the previous
        app's windows; NSWorkspace reports the process macOS actually treats
        as active, so it is asked first and the window list is the fallback.
        """
        for probe in (ls_frontmost_pid, ns_frontmost_pid):
            pid = probe()
            if pid:
                return pid
        for win in self.window_list():
            if win["layer"] == 0 and win["owner"] not in ("Dock", "WindowManager"):
                return win["pid"]
        return None

    def pid_named(self, name: str) -> int | None:
        wanted = name.lower()
        for win in self.window_list():
            owner = (win["owner"] or "").lower()
            if owner and wanted in owner and win["layer"] == 0:
                return win["pid"]
        found = subprocess.run(["pgrep", "-ix", name], capture_output=True, text=True)
        if found.stdout.strip():
            return int(found.stdout.split()[0])
        return None


KEYCODES = {
    "return": 36, "enter": 36, "tab": 48, "escape": 53, "esc": 53, "space": 49,
    "delete": 51, "backspace": 51, "forwarddelete": 117, "left": 123, "right": 124,
    "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
}
CHARS = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
    "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28,
    "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47,
    "`": 50,
}
SHIFTED = {"!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7",
           "*": "8", "(": "9", ")": "0", "_": "-", "+": "=", "{": "[", "}": "]",
           "|": "\\", ":": ";", '"': "'", "<": ",", ">": ".", "?": "/", "~": "`"}
SHIFT_FLAG = 0x20000
MODIFIERS = {"cmd": 0x100000, "command": 0x100000, "shift": SHIFT_FLAG,
             "alt": 0x80000, "option": 0x80000, "opt": 0x80000,
             "ctrl": 0x40000, "control": 0x40000, "fn": 0x800000}
MODIFIER_MASK = 0x100000 | SHIFT_FLAG | 0x80000 | 0x40000 | 0x800000
MODIFIER_KEYCODES = {0x100000: 55, SHIFT_FLAG: 56, 0x80000: 58, 0x40000: 59}

BUTTONS = {"left": (kCGEventLeftMouseDown, kCGEventLeftMouseUp, 0),
           "right": (kCGEventRightMouseDown, kCGEventRightMouseUp, 1)}


def parse_combo(combo: str) -> tuple[int, int]:
    """'cmd+shift+s' -> (keycode 1, flags 0x300000). Raises on an unknown key.

    A bare capital ('S') means shift; every modifier name is case-insensitive.
    """
    parts = [p.strip() for p in combo.split("+") if p.strip()]
    if not parts:
        raise ValueError("empty key combo")
    flags = 0
    while len(parts) > 1 and parts[0].lower() in MODIFIERS:
        flags |= MODIFIERS[parts.pop(0).lower()]
    if len(parts) > 1:
        raise ValueError(f"unknown modifier {parts[0]!r} in combo {combo!r}")
    name = parts[-1]
    if name.lower() in KEYCODES:
        return KEYCODES[name.lower()], flags
    if name in CHARS:
        return CHARS[name], flags
    if len(name) == 1 and name.lower() in CHARS:
        return CHARS[name.lower()], flags | SHIFT_FLAG
    raise ValueError(f"unknown key {name!r} in combo {combo!r}")


def keycode_for(char: str) -> tuple[int, bool] | None:
    """US-layout keycode and whether shift is needed; None for non-ASCII."""
    if char in SHIFTED:
        return CHARS[SHIFTED[char]], True
    if char in CHARS:
        return CHARS[char], False
    lower = char.lower()
    if lower != char and lower in CHARS:
        return CHARS[lower], True
    return None


TIS_ID = "TISPropertyInputSourceID"
TIS_CATEGORY = "TISPropertyInputSourceCategory"
TIS_ASCII_CAPABLE = "TISPropertyInputSourceIsASCIICapable"
TIS_SELECTABLE = "TISPropertyInputSourceIsSelectCapable"
TIS_KEYBOARD = "TISCategoryKeyboardInputSource"
ASCII_LAYOUT_PREFERENCE = ("com.apple.keylayout.ABC", "com.apple.keylayout.US",
                           "com.apple.keylayout.ABC-India", "com.apple.keylayout.USExtended")


class CtypesInputSource:
    """The system text input source (HIToolbox TIS), so typing can force ASCII.

    A Pinyin IME composes hardware keycodes into pinyin candidates: posted
    ASCII keycodes then arrive as composed CJK text, not as what was typed.
    `select_ascii()` switches to an ASCII-capable keyboard layout for the
    duration of a type call and `restore()` puts the previous source back;
    when no ASCII source can be selected the call refuses before any key is
    posted instead of typing garbage.
    """

    def _property(self, source, key: str):
        return _libs()["hb"].TISGetInputSourceProperty(source, _cfstr(key))

    def _is_true(self, value) -> bool:
        cf = _libs()["cf"]
        return bool(value) and bool(cf.CFBooleanGetValue(value))

    def current_id(self) -> str:
        hb = _libs()["hb"]
        source = hb.TISCopyCurrentKeyboardInputSource()
        if not source:
            return ""
        try:
            return _to_str(self._property(source, TIS_ID)) or ""
        finally:
            _libs()["cf"].CFRelease(source)

    def _properties(self, items: list[tuple[str, int]]):
        """A CFDictionary of TIS filter properties plus the refs that own it."""
        cf = _libs()["cf"]
        keys = [_cfstr(name) for name, _value in items]
        values = [value for _name, value in items]
        key_array = (c_void_p * len(items))(*keys)
        value_array = (c_void_p * len(items))(*values)
        props = cf.CFDictionaryCreate(None, key_array, value_array, len(items),
                                      None, None)
        return props, (keys, values, key_array, value_array)

    def _sources(self, properties: list[tuple[str, int]]) -> list[dict]:
        hb = _libs()["hb"]
        cf = _libs()["cf"]
        props, _keep = self._properties(properties)
        if not props:
            return []
        array = hb.TISCreateInputSourceList(props, False)
        if not array:
            return []
        out: list[dict] = []
        for index in range(cf.CFArrayGetCount(array)):
            source = cf.CFArrayGetValueAtIndex(array, index)
            out.append({
                "id": _to_str(self._property(source, TIS_ID)) or "",
                "source": source,
                "array": array,
                "selectable": self._is_true(self._property(source, TIS_SELECTABLE)),
            })
        return out

    def ascii_sources(self) -> list[str]:
        sources = self._sources([(TIS_ASCII_CAPABLE, _kCFBooleanTrue()),
                                 (TIS_CATEGORY, _cfstr(TIS_KEYBOARD))])
        ids = [s["id"] for s in sources if s["selectable"] and s["id"]]
        ordered = [sid for sid in ASCII_LAYOUT_PREFERENCE if sid in ids]
        rest = sorted(sid for sid in ids if sid not in ordered)
        return ordered + rest

    def select_ascii(self) -> dict:
        current = self.current_id()
        current_source = self._sources([(TIS_ID, _cfstr(current))]) if current else []
        if current_source and self._is_true(
                self._property(current_source[0]["source"], TIS_ASCII_CAPABLE)):
            return {"previous": current, "selected": current, "switched": False}
        candidates = [sid for sid in self.ascii_sources() if sid != current]
        if not candidates:
            raise Unsupported(
                "no ASCII-capable keyboard input source is available (current "
                f"{current or 'unknown'}); refusing to type through the active input method")
        chosen = candidates[0]
        selected = self._sources([(TIS_ID, _cfstr(chosen))])
        if not selected:
            raise Unsupported(f"could not load ASCII input source {chosen!r}")
        status = _libs()["hb"].TISSelectInputSource(selected[0]["source"])
        if status != 0:
            raise Unsupported(f"TISSelectInputSource({chosen!r}) failed with OSStatus {status}")
        deadline = time.time() + 1.0
        while time.time() < deadline:
            if self.current_id() == chosen:
                break
            time.sleep(0.05)
        else:
            raise Unsupported(f"input source switch to {chosen!r} did not take "
                              f"(current is {self.current_id()!r})")
        return {"previous": current, "selected": chosen, "switched": True}

    def restore(self, previous: str) -> dict:
        if not previous:
            return {"restored": "", "ok": True}
        if self.current_id() == previous:
            return {"restored": previous, "ok": True}
        sources = self._sources([(TIS_ID, _cfstr(previous))])
        if not sources:
            return {"restored": previous, "ok": False, "why": "source not found"}
        status = _libs()["hb"].TISSelectInputSource(sources[0]["source"])
        ok = status == 0 and self.current_id() == previous
        return {"restored": previous, "ok": ok, "status": status}


class CtypesEvents:
    """Pointer, keyboard and scroll events, posted at the HID tap."""

    def click(self, x: int, y: int, *, button: str = "left", double: bool = False) -> dict:
        cg, cf = _libs()["cg"], _libs()["cf"]
        down, up, mask = BUTTONS.get(button, BUTTONS["left"])
        point = CGPoint(float(x), float(y))
        for typ in (kCGEventMouseMoved, down, up):
            event = cg.CGEventCreateMouseEvent(None, typ, point, mask)
            cg.CGEventSetIntegerValueField(event, 1, 2 if double else 1)
            cg.CGEventPost(kCGHIDEventTap, event)
            cf.CFRelease(event)
            time.sleep(0.01)
        return {"x": x, "y": y, "button": button, "double": double}

    def move(self, x: int, y: int) -> dict:
        cg, cf = _libs()["cg"], _libs()["cf"]
        event = cg.CGEventCreateMouseEvent(None, kCGEventMouseMoved, CGPoint(float(x), float(y)), 0)
        cg.CGEventPost(kCGHIDEventTap, event)
        cf.CFRelease(event)
        return {"x": x, "y": y}

    def pointer(self) -> tuple[int, int]:
        cg, cf = _libs()["cg"], _libs()["cf"]
        event = cg.CGEventCreate(None)
        point = cg.CGEventGetLocation(event)
        cf.CFRelease(event)
        return int(point.x), int(point.y)

    def modifier_flags(self) -> int:
        """Modifier bits the HID source will stamp on the next posted event."""
        cg = _libs()["cg"]
        return int(cg.CGEventSourceFlagsState(kCGEventSourceStateHIDSystemState)) & MODIFIER_MASK

    def release_modifiers(self) -> dict:
        """Post the modifier key-ups a chord left flagged, then re-read the state.

        Posting a chord event with flags set does not travel with a matching
        modifier key-up, so the HID source can keep reporting the modifier as
        held; the next plain keystroke then arrives as a shortcut. Key-up
        events for the modifier keycodes are what actually clear it.
        """
        cg, cf = _libs()["cg"], _libs()["cf"]
        before = self.modifier_flags()
        if before:
            for mask, code in MODIFIER_KEYCODES.items():
                if before & mask:
                    event = cg.CGEventCreateKeyboardEvent(None, code, False)
                    cg.CGEventSetFlags(event, 0)
                    cg.CGEventPost(kCGHIDEventTap, event)
                    cf.CFRelease(event)
            time.sleep(0.02)
        after = self.modifier_flags()
        return {"before": before, "after": after}

    def type_text(self, text: str) -> dict:
        """Per-character key events, keycodes first and unicode only as fallback.

        Posting one unicode event per character loses characters and mangled
        the first one in testing; real keycodes with an explicit shift flag
        are what the apps actually see. Non-ASCII falls back to unicode
        events, which is the one part of this path still unproven. Every
        event carries its own flags (never inherited), and a modifier still
        held after the release pass is a refusal, not a shortcut.
        """
        cg, cf = _libs()["cg"], _libs()["cf"]
        mods = self.release_modifiers()
        if mods["after"]:
            raise RuntimeError(
                f"modifier state still held after release (0x{mods['after']:x}); "
                "refusing to type, characters would be delivered as shortcuts")
        posted, unicode_chars = 0, 0
        for char in text:
            mapped = keycode_for(char)
            if mapped is None:
                units = char.encode("utf-16-le")
                count = len(units) // 2
                buf = (c_uint16 * count).from_buffer_copy(units)
                for down in (True, False):
                    event = cg.CGEventCreateKeyboardEvent(None, 0, down)
                    cg.CGEventKeyboardSetUnicodeString(event, count, buf)
                    cg.CGEventSetFlags(event, 0)
                    cg.CGEventPost(kCGHIDEventTap, event)
                    cf.CFRelease(event)
                unicode_chars += 1
            else:
                code, shift = mapped
                for down in (True, False):
                    event = cg.CGEventCreateKeyboardEvent(None, code, down)
                    cg.CGEventSetFlags(event, SHIFT_FLAG if shift else 0)
                    cg.CGEventPost(kCGHIDEventTap, event)
                    cf.CFRelease(event)
            time.sleep(0.02)
            posted += 1
        return {"typed": text, "characters": posted, "unicode_fallback": unicode_chars,
                "modifiers_before": mods["before"], "modifiers_after": mods["after"]}

    def key(self, combo: str) -> dict:
        cg, cf = _libs()["cg"], _libs()["cf"]
        code, flags = parse_combo(combo)
        for down in (True, False):
            event = cg.CGEventCreateKeyboardEvent(None, code, down)
            cg.CGEventSetFlags(event, flags if down else 0)
            cg.CGEventPost(kCGHIDEventTap, event)
            cf.CFRelease(event)
            time.sleep(0.01)
        cleared = self.release_modifiers()
        return {"key": combo, "keycode": code, "flags": flags,
                "modifiers_before": cleared["before"], "modifiers_after": cleared["after"]}

    def scroll(self, dy: int, dx: int = 0) -> dict:
        cg, cf = _libs()["cg"], _libs()["cf"]
        cg.CGEventCreateScrollWheelEvent.restype = c_void_p
        cg.CGEventCreateScrollWheelEvent.argtypes = [c_void_p, c_uint32, c_uint32, c_int32, c_int32]
        event = cg.CGEventCreateScrollWheelEvent(None, kCGScrollEventUnitLine, 2, int(dy), int(dx))
        cg.CGEventPost(kCGHIDEventTap, event)
        cf.CFRelease(event)
        return {"dy": dy, "dx": dx}


class CtypesIdle:
    """How long since the last HID event, in whole seconds.

    `ioreg -c IOHIDSystem` is the only non-privileged reading of this. Note that
    our own posted events reset the counter, so this is a gate on *starting*
    foreground work, not on continuing it.
    """

    def idle_seconds(self) -> int | None:
        try:
            out = subprocess.run(["ioreg", "-c", "IOHIDSystem"], capture_output=True,
                                 text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return None
        for line in out.stdout.splitlines():
            if "HIDIdleTime" in line and "=" in line:
                try:
                    return int(int(line.split("=")[-1].strip()) / 1_000_000_000)
                except ValueError:
                    return None
        return None


class CtypesSession:
    """Console session state, from the one place it is published without root.

    `CGSSessionScreenIsLocked` is authoritative for "the login window owns the
    keyboard": while it is true, a posted key event is not ours to send.
    """

    def screen_locked(self) -> bool | None:
        try:
            out = subprocess.run(["ioreg", "-n", "Root", "-d1", "-a"], capture_output=True,
                                 timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if not out.stdout:
            return None
        try:
            users = subprocess.run(["plutil", "-extract", "IOConsoleUsers", "xml1", "-o", "-", "-"],
                                   input=out.stdout, capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return None
        text = users.stdout.decode("utf-8", "replace")
        if "CGSSessionScreenIsLocked" not in text:
            return False if "kCGSSessionOnConsoleKey" in text else None
        after = text.split("CGSSessionScreenIsLocked", 1)[1][:40]
        return "<true/>" in after


class CtypesDisplay:
    """Points (accessibility, mouse) against pixels (screenshots)."""

    def scale(self) -> float:
        cg, cf = _libs()["cg"], _libs()["cf"]
        main = cg.CGMainDisplayID()
        mode = cg.CGDisplayCopyDisplayMode(main)
        if mode:
            pixels, points = cg.CGDisplayModeGetPixelWidth(mode), cg.CGDisplayModeGetWidth(mode)
            cf.CFRelease(mode)
            if points:
                return round(pixels / points, 3)
        bounds = cg.CGDisplayBounds(main)
        return round(cg.CGDisplayPixelsWide(main) / (bounds.size.width or 1.0), 3)

    def size(self) -> tuple[int, int]:
        bounds = _libs()["cg"].CGDisplayBounds(_libs()["cg"].CGMainDisplayID())
        return int(bounds.size.width), int(bounds.size.height)


SYNTHETIC_LABELS = {"editor": "editable area", "field": "text field"}


class WindowMismatch(Unsupported):
    """A step bound to one window found another one in front instead."""


class ActivationFailed(Unsupported):
    """The app itself never came frontmost, so no window of it could be bound."""


def app_bundle_id(app: str) -> str | None:
    """Bundle id for an app name or a running process name.

    System Events reports process names like `river-pilot` while the bundle is
    `ai.river.pilot` and `id of application "river-pilot"` does not resolve;
    asking System Events for the running process's bundle id does.
    """
    safe = app.replace('"', '\\"')
    for script in (f'id of application "{safe}"',
                   'tell application "System Events" to get bundle identifier of '
                   f'first application process whose name is "{safe}"'):
        try:
            out = subprocess.run(["osascript", "-e", script], capture_output=True,
                                 text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            continue
        bundle = (out.stdout or "").strip()
        if out.returncode == 0 and bundle and " " not in bundle:
            return bundle
    return None


def frontmost_app_name(ax=None) -> str | None:
    """The frontmost app's name via NSWorkspace's pid and its AX title."""
    ax = ax if ax is not None else CtypesAX()
    try:
        pid = ax.front_pid()
        if pid is None:
            return None
        title = ax.attr(ax.app(pid), "AXTitle")
        return str(title) if title else None
    except Exception:  # noqa: BLE001 - an unreadable frontmost is "not confirmed"
        return None


def _raise_app_window(ax, app: str) -> bool:
    """AXRaise the app's frontmost standard window as the last activation try."""
    try:
        pid = ax.pid_named(app)
        if pid is None:
            return False
        windows = ax.attr(ax.app(pid), "AXWindows")
        if not isinstance(windows, list) or not windows:
            return False
        standards = [w for w in windows
                     if ax.attr(w, "AXSubrole") in (None, "", "AXStandardWindow")]
        target = standards[0] if standards else windows[0]
        return ax.perform(target, "AXRaise") == 0
    except Exception:  # noqa: BLE001
        return False


def activate_app(app: str, *, frontmost=None, ax=None, timeout: float = 1.5) -> dict:
    """Raise `app` and confirm it is frontmost before returning, trying every fallback.

    A script returning 0 says only that AppleScript ran, not that the app came
    forward: after a long-idle display every script returned 0 while TextEdit
    stayed in front. Each attempt is followed by a bounded frontmost poll
    (`timeout` seconds); the chain is bundle id -> name -> System Events ->
    `open -a` -> AXRaise, stopping at the first confirmation. `via` is None
    only when the app never became frontmost.
    """
    attempts: list[dict] = []
    bundle = app_bundle_id(app)
    safe = app.replace('"', '\\"')

    def current_front() -> str | None:
        if frontmost is not None:
            try:
                return str(frontmost())
            except Exception:  # noqa: BLE001
                return None
        return frontmost_app_name(ax)

    def confirmed() -> tuple[bool, str | None]:
        front = current_front()
        return same_app(app, front), front

    def wait_confirmed() -> tuple[bool, str | None]:
        deadline = time.time() + timeout
        while True:
            ok, front = confirmed()
            if ok:
                return True, front
            if time.time() >= deadline:
                return False, front
            time.sleep(0.1)

    def record(via: str, ok: bool, front: str | None, **extra) -> None:
        attempts.append({"via": via, "confirmed": ok, "frontmost": front, **extra})

    def finish(via: str | None) -> dict:
        return {"app": app, "bundle_id": bundle, "via": via,
                "frontmost": via is not None, "attempts": attempts}

    steps: list[tuple[str, str | None]] = []
    if bundle:
        steps.append(("bundle", f'tell application id "{bundle}" to activate'))
    steps.append(("name", f'tell application "{safe}" to activate'))
    steps.append(("system-events",
                  'tell application "System Events" to set frontmost of '
                  f'(first application process whose name is "{safe}") to true'))
    steps.append(("open", None))
    steps.append(("ax-raise", None))

    for via, script in steps:
        if via == "open":
            try:
                proc = subprocess.run(["open", "-a", app], capture_output=True,
                                      text=True, timeout=20)
            except (OSError, subprocess.TimeoutExpired) as exc:
                record(via, False, current_front(),
                       error=f"{type(exc).__name__}: {exc}")
                continue
            ok, front = wait_confirmed() if proc.returncode == 0 else confirmed()
            record(via, ok, front, returncode=proc.returncode,
                   stderr=(proc.stderr or "").strip()[:200])
        elif via == "ax-raise":
            raised = _raise_app_window(ax if ax is not None else CtypesAX(), app)
            ok, front = wait_confirmed() if raised else confirmed()
            record(via, ok, front, returncode=0 if raised else 1)
        else:
            try:
                proc = subprocess.run(["osascript", "-e", script], capture_output=True,
                                      text=True, timeout=20)
            except (OSError, subprocess.TimeoutExpired) as exc:
                record(via, False, current_front(),
                       error=f"{type(exc).__name__}: {exc}")
                continue
            ok, front = wait_confirmed() if proc.returncode == 0 else confirmed()
            record(via, ok, front, returncode=proc.returncode,
                   stderr=(proc.stderr or "").strip()[:200])
        if ok:
            return finish(via)
    return finish(None)


def _image_link_name(ax, node, depth: int = 3) -> tuple[str, str]:
    """(name, src) of the image inside an unnamed link: alt text first, then src.

    Safari exposes `<a><img src="go.svg"></a>` with no link label at all (the
    image's own accessible name is empty without alt/aria-label). The image's
    URL is still there, so the link can be named after its file as a last
    resort instead of vanishing from the tree.
    """
    name, src = "", ""
    queue = [(kid, 1) for kid in ax.children(node)]
    while queue:
        kid, level = queue.pop(0)
        role = normalise_role(ax.attr(kid, "AXRole"))
        if role == "image":
            alt = ax.attr(kid, "AXTitle") or ax.attr(kid, "AXDescription")
            if not name and isinstance(alt, str) and alt.strip():
                name = alt.strip()
            url = ax.attr(kid, "AXURL")
            if not src and isinstance(url, str) and url.strip():
                src = url.strip()
        if level < depth:
            queue.extend((k, level + 1) for k in ax.children(kid))
    if name:
        return name, src
    file_name = src.rstrip("/").split("/")[-1].split("?")[0] if src else ""
    return file_name, src


def flatten(ax, roots, *, app_name: str = "", depth: int = 6, limit: int = 400,
            screen: tuple[int, int] | None = None) -> list[Element]:
    """Depth-first walk of an accessibility tree into labelled Elements.

    Containers without a name are skipped, the same rule the AppleScript path
    used: an unlabelled box can never be resolved by text, and keeping it only
    makes lists longer. Root windows are numbered front-to-back (`window_index`
    0 is frontmost) so a tie across two windows can be decided in the frontmost
    one. `value` (a checkbox's 0/1, an editor's text), `focused` and the child
    index `path` ride in `meta` for verification and disambiguation.

    With `screen`, the walk is clipped to each root window's frame intersected
    with the display: a row scrolled below the fold of a resized 748x300 list
    is not on screen and costs nothing to skip, children included. Four
    attributes per visible node instead of a whole 41-row list is the
    difference between a 2.5 s read and a few hundred milliseconds.
    """
    out: list[Element] = []

    def visit(node, level: int, window_index: int, window_title: str,
              path: tuple = (), clip: tuple[int, int, int, int] | None = None) -> None:
        if len(out) >= limit or level > depth:
            return
        role = normalise_role(ax.attr(node, "AXRole"))
        title = ax.attr(node, "AXTitle")
        desc = ax.attr(node, "AXDescription")
        value = ax.attr(node, "AXValue")
        label = title or desc or (value if isinstance(value, str) else "")
        point = ax.attr(node, "AXPosition")
        size = ax.attr(node, "AXSize")
        geometry = (isinstance(point, tuple) and point[0] == "point"
                    and isinstance(size, tuple) and size[0] == "size"
                    and _finite_geometry(point, size))
        if clip is not None and geometry and size[1] > 0 and size[2] > 0:
            x, y, w, h = point[1], point[2], size[1], size[2]
            cx, cy, cw, ch = clip
            if x + w <= cx or x >= cx + cw or y + h <= cy or y >= cy + ch:
                return
        image_only = False
        image_src = ""
        if not label and role == "link":
            image_only = True
            label, image_src = _image_link_name(ax, node)
        if not label and role in SYNTHETIC_LABELS:
            # An empty text area is still the one thing you must click into
            # before typing; keep it addressable instead of dropping it.
            label = SYNTHETIC_LABELS[role]
        if geometry and label and size[1] > 0 and size[2] > 0:
            meta = {"handle": node, "app": app_name, "actions": ax.actions(node),
                    "window": window_title, "window_index": window_index,
                    "path": path}
            if isinstance(value, (str, bool, int, float)):
                meta["value"] = value
            if image_only:
                meta["image_only"] = True
                if image_src:
                    meta["image_src"] = image_src
            if ax.attr(node, "AXFocused"):
                meta["focused"] = True
            if ax.attr(node, "AXSelected"):
                meta["selected"] = True
            out.append(Element(role, str(label), point[1], point[2], size[1], size[2],
                               "ax", 1.0, meta))
        for index, kid in enumerate(ax.children(node)):
            visit(kid, level + 1, window_index, window_title, path + (index,), clip)

    for index, root in enumerate(roots):
        title = ax.attr(root, "AXTitle")
        clip = None
        if screen is not None:
            point = ax.attr(root, "AXPosition")
            size = ax.attr(root, "AXSize")
            if (isinstance(point, tuple) and point[0] == "point"
                    and isinstance(size, tuple) and size[0] == "size"
                    and _finite_geometry(point, size) and size[1] > 0 and size[2] > 0):
                x, y, w, h = point[1], point[2], size[1], size[2]
                x0, y0 = max(0, x), max(0, y)
                x1, y1 = min(int(screen[0]), x + w), min(int(screen[1]), y + h)
                if x1 > x0 and y1 > y0:
                    clip = (x0, y0, x1 - x0, y1 - y0)
        visit(root, 1, index, str(title or ""), (), clip)
    return out


class MacDriver(ForegroundGate, Driver):
    """The real thing on this Mac, with every OS call injectable for tests."""

    name = "macos"

    def __init__(self, ax=None, events=None, display=None, idle=None, session=None, *,
                 settle: float = 0.15, probe_capture: bool = True,
                 allow_foreground: bool = False, min_idle: int = 120,
                 input_source=None):
        self.ax = ax if ax is not None else CtypesAX()
        self.events = events if events is not None else CtypesEvents()
        self.display = display if display is not None else CtypesDisplay()
        self.idle = idle if idle is not None else CtypesIdle()
        self.session = session if session is not None else CtypesSession()
        self.input_source = input_source if input_source is not None else CtypesInputSource()
        # Seconds of HID silence required before foreground input may begin.
        self.min_idle = min_idle
        self._session: float | None = None
        self.settle = settle
        self.probe_capture = probe_capture
        # Pointer and keyboard input land in whatever is in front, which on a
        # machine someone is using means stealing their foreground. Off by
        # default; the caller has to ask for it explicitly.
        self.allow_foreground = allow_foreground
        self._caps: Capabilities | None = None
        self._shot: Path | None = None
        self.last_app: str = ""
        self.last_foreground_seconds: float = 0.0

    def capabilities(self) -> Capabilities:
        if self._caps is not None:
            return self._caps
        trusted = bool(self.ax.trusted())
        can_input = trusted and self.allow_foreground
        capture_ok = shutil.which("screencapture") is not None
        reason = []
        if trusted and not self.allow_foreground:
            reason.append("input gated off (allow_foreground=False): clicks and keys would "
                          "take the foreground from whoever is using this machine")
        elif trusted:
            reason.append(f"foreground input also needs {self.min_idle}s of HID idle and an "
                          "unlocked screen at the moment it starts, and restores the "
                          "previous app afterwards")
        if not capture_ok:
            reason.append("screencapture is not on PATH")
        if not trusted:
            reason.append(
                "Accessibility is not granted to this process (AXIsProcessTrusted() is false): "
                "System Settings > Privacy & Security > Accessibility, enable the app that "
                "hosts the shell, then restart it")
        if capture_ok and self.probe_capture:
            try:
                shot = self.capture()
                capture_ok = shot.stat().st_size > 1024
                if not capture_ok:
                    reason.append("screencapture wrote no pixels")
            except Exception as exc:  # noqa: BLE001 - a denied grant is a capability answer
                capture_ok = False
                reason.append(f"screencapture failed: {type(exc).__name__}: {exc}")
        try:
            scale = float(self.display.scale())
        except Exception:  # noqa: BLE001
            scale = 1.0
        self._caps = Capabilities("macos", capture_ok, trusted, can_input, scale=scale,
                                  reason="; ".join(reason))
        return self._caps

    def capture(self, path: Path | None = None, window: int | None = None) -> Path:
        """A frame. `window` grabs one window by CGWindowID, without raising it."""
        target = Path(path) if path else Path(tempfile.mkstemp(suffix=".png")[1])
        args = ["screencapture", "-x", "-t", "png"]
        if window:
            args += ["-l", str(int(window))]
        args.append(str(target))
        subprocess.run(args, check=True, timeout=20, capture_output=True)
        self._shot = target
        return target

    def window_id(self, app: str | None = None) -> int | None:
        """CGWindowID of an app's frontmost ordinary window, for `-l` captures."""
        pid = self.ax.pid_named(app) if app else self.ax.front_pid()
        if pid is None:
            return None
        for win in self.ax.window_list():
            if win["pid"] == pid and win["layer"] == 0 and win.get("id"):
                return win["id"]
        return None

    def _app_element(self, app: str | None = None):
        if app:
            pid = self.ax.pid_named(app)
            if pid is None:
                raise Unsupported(f"no running application named {app!r}")
        else:
            pid = self.ax.front_pid()
            if pid is None:
                raise Unsupported("could not identify the frontmost application")
        return self.ax.app(pid), pid

    def elements(self, *, depth: int = 8, limit: int = 400, app: str | None = None,
                 window: str | None = None, clip: bool = True) -> list[Element]:
        caps = self.capabilities()
        if not caps.tree:
            raise Unsupported(caps.reason or "accessibility tree is unavailable")
        element, _pid = self._app_element(app)
        name = self.ax.attr(element, "AXTitle") or (app or "")
        self.last_app = str(name)
        if window:
            roots = self._window_roots(element, window, _pid) or [element]
            roots = self._bound_roots(roots, window, str(name or app or ""), _pid)
        else:
            windows = self.ax.attr(element, "AXWindows")
            roots = windows if isinstance(windows, list) and windows else [element]
        screen = None
        if clip:
            try:
                screen = self.display.size()
            except Exception:  # noqa: BLE001 - an unreadable display only skips the clip
                screen = None
        return flatten(self.ax, roots, app_name=str(name), depth=depth, limit=limit,
                       screen=screen)

    def menu_elements(self, app: str | None = None) -> list[Element]:
        """The app's menu-bar items as Elements that AXPress can invoke.

        Menu items are outside a window-bound read, and while their menu is
        closed they report zero size so `flatten` drops them. They are read
        only as a fallback when no window element answers a query.
        """
        element, _pid = self._app_element(app)
        name = str(self.ax.attr(element, "AXTitle") or (app or ""))
        bar = self.ax.attr(element, "AXMenuBar")
        if bar is None:
            bar = next((kid for kid in self.ax.children(element)
                        if self.ax.attr(kid, "AXRole") == "AXMenuBar"), None)
        if bar is None:
            return []
        out: list[Element] = []

        def visit(node, level: int, path: tuple) -> None:
            if level > 8 or len(out) >= 600:
                return
            role = self.ax.attr(node, "AXRole")
            title = self.ax.attr(node, "AXTitle")
            if (role in ("AXMenuItem", "AXMenuBarItem")
                    and isinstance(title, str) and title.strip()):
                actions = self.ax.actions(node) or []
                if "AXPress" in actions:
                    out.append(Element(
                        "menuitem", title.strip(), 0, 0, 0, 0, "ax", 1.0,
                        {"handle": node, "app": name, "actions": actions,
                         "menu": True, "menubar": role == "AXMenuBarItem",
                         "path": path}))
            for index, kid in enumerate(self.ax.children(node)):
                visit(kid, level + 1, path + (index,))

        visit(bar, 0, ())
        return out

    def _window_roots(self, element, window: str, pid: int | None = None) -> list:
        """AXWindows, re-read briefly while the bound window's title is unreadable.

        An accessibility read can answer None for AXTitle, or omit the
        standard windows entirely (only the desktop root), for a moment after
        a window is raised, created or closed; an incomplete read is not
        proof that the bound window is gone. A blank AXTitle is also resolved
        through the window server's title for the same window.
        """
        deadline = time.time() + 1.5
        while True:
            windows = self.ax.attr(element, "AXWindows")
            roots = list(windows) if isinstance(windows, list) else []
            standards = [r for r in roots if self._is_standard(r)]
            if self._matched_bound(roots, window, pid) is not None:
                return roots
            unreadable = (not standards
                          or any(not self._window_title(r) for r in standards))
            if not unreadable or time.time() >= deadline:
                return roots
            time.sleep(0.1)

    def _window_title(self, root) -> str:
        return str(self.ax.attr(root, "AXTitle") or "")

    def _is_standard(self, root) -> bool:
        subrole = self.ax.attr(root, "AXSubrole")
        if subrole in (None, ""):
            return self.ax.attr(root, "AXRole") in (None, "AXWindow")
        return subrole == "AXStandardWindow"

    def _window_server_titles(self, pid: int | None) -> list[str] | None:
        """The app's ordinary windows' titles from the window server, front to back.

        The window server keeps the title even when a freshly raised Finder
        window answers AXTitle with None. Both lists run front to back, so a
        title can be paired with its accessibility window by position.
        """
        if pid is None:
            return None
        lister = getattr(self.ax, "window_list", None)
        if not callable(lister):
            return None
        try:
            wins = lister()
        except Exception:  # noqa: BLE001 - no window server answer is no fallback
            return None
        if not isinstance(wins, list):
            return None
        return [str(w.get("title") or "") for w in wins
                if isinstance(w, dict) and w.get("layer") == 0 and w.get("pid") == pid]

    def _matched_bound(self, roots, window: str, pid: int | None = None):
        """The bound standard window, by AXTitle or, when blank, window-server title."""
        wanted = window.strip().lower()
        standards = [r for r in roots if self._is_standard(r)]
        match = next((r for r in standards
                      if wanted in self._window_title(r).lower()), None)
        if match is not None:
            return match
        titles = self._window_server_titles(pid)
        if not titles or len(titles) != len(standards):
            return None
        for root, title in zip(standards, titles):
            if not self._window_title(root) and wanted in title.lower():
                return root
        return None

    def bound_window_open(self, app: str, window: str) -> bool | None:
        """True while the app still lists a standard window bearing the bound title."""
        element, windows = self._app_windows(app)
        if element is None:
            return None
        pid = self.ax.pid_named(app)
        return self._matched_bound(list(windows), window, pid) is not None

    def _bound_roots(self, roots, window: str, app_name: str,
                     pid: int | None = None) -> list:
        """Roots belonging to the bound window, refusing a different front window.

        Panels and dialogs (anything that is not a standard window) stay in the
        tree: the View Options panel belongs to the bound window's task even
        while it is the frontmost window of the app.
        """
        match = self._matched_bound(roots, window, pid)
        if match is None:
            titles = [self._window_title(r) for r in roots]
            raise WindowMismatch(
                f"bound window {window!r} is not open in {app_name!r}; "
                f"open windows are {titles}")
        standards = [r for r in roots if self._is_standard(r)]
        front = standards[0] if standards else None
        if front is not None and front is not match:
            raise WindowMismatch(
                f"bound window {window!r} is not the front window of {app_name!r}; "
                f"the front window is {self._window_title(front)!r}")
        return [r for r in roots if r is match or not self._is_standard(r)]

    def _app_windows(self, app: str):
        pid = self.ax.pid_named(app)
        if pid is None:
            return None, []
        element = self.ax.app(pid)
        windows = self.ax.attr(element, "AXWindows")
        return element, list(windows) if isinstance(windows, list) else []

    def _raise_bound_window(self, app: str, window: str) -> None:
        element, windows = self._app_windows(app)
        pid = self.ax.pid_named(app) if element is not None else None
        if element is not None:
            windows = self._window_roots(element, window, pid)
        match = self._matched_bound(windows, window, pid)
        if match is None:
            titles = [self._window_title(w) for w in windows]
            raise WindowMismatch(
                f"bound window {window!r} is not open in {app!r}; open windows are {titles}")
        self.ax.perform(match, "AXRaise")
        time.sleep(self.settle)

    def _front_window_title(self, app: str) -> str | None:
        _element, windows = self._app_windows(app)
        standards = [w for w in windows if self._is_standard(w)]
        return self._window_title(standards[0]) if standards else None

    def front_window_title(self, app: str | None = None) -> str | None:
        """The title of an app's frontmost standard window, if it has one."""
        name = app
        if name is None:
            pid = self.ax.front_pid()
            if pid is None:
                return None
            name = str(self.ax.attr(self.ax.app(pid), "AXTitle") or "")
        return self._front_window_title(name)

    def frontmost(self) -> str:
        pid = self.ax.front_pid()
        if pid is None:
            raise Unsupported("could not identify the frontmost application")
        element = self.ax.app(pid)
        return str(self.ax.attr(element, "AXTitle") or pid)

    def _is_activated(self, app: str, window: str | None) -> bool:
        try:
            if not same_app(app, self.frontmost()):
                return False
            if window:
                front_title = self._front_window_title(app) or ""
                return window.strip().lower() in front_title.lower()
            return True
        except Unsupported:
            return False

    def activate(self, app: str, window: str | None = None) -> dict:
        """Bring an app to the front. Only when the caller opted in and idle.

        With `window`, the app's standard window bearing that title is raised
        deterministically (AXRaise) and verified to be the front window; a
        different window (say Finder's Recents) is a refusal, not a fallback.
        An app with no standard window (Finder after its last window closed)
        ignores AppleScript `activate` while still returning 0, so opening a
        window with `open -a` is what actually brings it forward.
        """
        self._guard_foreground()
        if not self.allow_foreground:
            raise Unsupported(
                "activate gated off (allow_foreground=False): raising an app takes the "
                "foreground from whoever is using this machine")
        _element, before_windows = self._app_windows(app)
        had_standard = any(self._is_standard(w) for w in before_windows)
        activated = activate_app(app, frontmost=self.frontmost, ax=self.ax)
        if not self._is_activated(app, None):
            try:
                front_name = self.frontmost()
            except Unsupported:
                front_name = None
            if window:
                raise ActivationFailed(
                    f"{app!r} is not frontmost after activation "
                    f"(frontmost is {front_name!r}); via={activated.get('via')!r}")
            return {"app": app, "frontmost": False, "via": activated.get("via"),
                    "attempts": activated.get("attempts"), "frontmost_app": front_name}
        if window:
            self._raise_bound_window(app, window)
            deadline = time.time() + 3.0
            while time.time() < deadline:
                if self._is_activated(app, window):
                    return {"app": app, "frontmost": True, "via": activated.get("via"),
                            "window": window}
                time.sleep(0.1)
            front_title = self._front_window_title(app)
            raise WindowMismatch(
                f"bound window {window!r} is not the front window of {app!r}; "
                f"the front window is {front_title!r}")
        receipt = {"app": app, "frontmost": True, "via": activated.get("via")}
        if not had_standard:
            receipt["window_opened"] = True
        return receipt

    def open_app(self, name: str) -> dict:
        """Launch an app in the background (`open -g`): no foreground change."""
        subprocess.run(["open", "-g", "-a", name], check=False, timeout=15, capture_output=True)
        deadline = time.time() + 5.0
        pid = None
        while time.time() < deadline:
            pid = self.ax.pid_named(name)
            if pid:
                break
            time.sleep(0.1)
        if not pid:
            raise Unsupported(f"{name!r} did not come up")
        time.sleep(self.settle)
        return {"opened": name, "pid": pid}

    def screen_locked(self) -> bool | None:
        """True while the login window owns the keyboard."""
        return self.session.screen_locked()

    def _restore(self, app: str) -> dict:
        """Give the front back with an activation that is verified, never assumed."""
        activated = activate_app(app, frontmost=self.frontmost, ax=self.ax)
        deadline = time.time() + 3.0
        while time.time() < deadline:
            with contextlib.suppress(Unsupported):
                if app.lower() in self.frontmost().lower():
                    return {"restored": app, "frontmost": True,
                            "via": activated.get("via")}
            time.sleep(0.1)
        return {"restored": app, "frontmost": False, "failed": True,
                "via": activated.get("via"), "attempts": activated.get("attempts")}

    def click(self, x: int, y: int, *, button: str = "left", double: bool = False) -> dict:
        self._guard_foreground()
        receipt = self.events.click(x, y, button=button, double=double)
        time.sleep(self.settle)
        return receipt

    def press(self, element: Element) -> dict:
        handle = element.meta.get("handle")
        if handle is None:
            raise Unsupported(f"{element.label!r} carries no accessibility handle")
        err = self.ax.perform(handle, "AXPress")
        if err != 0:
            raise Unsupported(f"AXPress on {element.label!r} failed with AX error {err}")
        time.sleep(self.settle)
        return {"pressed": element.label, "via": "AXPress"}

    def focus(self, element: Element) -> dict:
        handle = element.meta.get("handle")
        if handle is None:
            raise Unsupported(f"{element.label!r} carries no accessibility handle")
        err = self.ax.focus(handle)
        if err != 0:
            raise Unsupported(f"focusing {element.label!r} failed with AX error {err}")
        time.sleep(self.settle)
        return {"focused": element.label}

    def set_value(self, element: Element, text: str) -> dict:
        """Write text by setting AXValue, staying in the background.

        No keyboard events and no pointer: the process does not need to be
        frontmost, so someone else's front window keeps its focus. Works on
        fields that accept AXValue (TextEdit's text area, NSTextField search
        fields); verification is still a read-back.
        """
        handle = element.meta.get("handle")
        if handle is None:
            raise Unsupported(f"{element.label!r} carries no accessibility handle")
        setter = getattr(self.ax, "set_value", None)
        if not callable(setter):
            raise Unsupported("this accessibility backend cannot set AXValue")
        err = setter(handle, text)
        if err != 0:
            raise Unsupported(f"setting AXValue on {element.label!r} failed with AX error {err}")
        time.sleep(self.settle)
        return {"set": text, "via": "AXValue"}

    def focused(self, element: Element) -> bool:
        """System-wide focus identity against the element's own handle.

        AXFocused on the element is the fallback; comparing the system-wide
        AXFocusedUIElement is the stronger claim, because it says the
        keystrokes would land here rather than only that the element thinks it
        is focused.
        """
        handle = element.meta.get("handle")
        if handle is None:
            raise Unsupported(f"{element.label!r} carries no accessibility handle")
        current = self.ax.focused_element()
        if current is not None:
            return bool(self.ax.equal(current, handle))
        return bool(self.ax.attr(handle, "AXFocused"))

    def read_text(self, element: Element) -> str:
        """The control's text: AXValue, else its subtree text, else the focused control.

        This is what makes a `type` verifiable instead of merely posted: the
        receipt from `CtypesEvents` says what was sent, this says what arrived.
        TextEdit's text area does not always answer AXValue with a plain
        string, so the subtree's text values and the system-wide focused
        control are tried before giving up with `Unsupported`.
        """
        handle = element.meta.get("handle")
        if handle is None:
            raise Unsupported(f"{element.label!r} carries no accessibility handle")
        for candidate in (handle, self.ax.focused_element()):
            if candidate is None:
                continue
            value = self.ax.attr(candidate, "AXValue")
            if isinstance(value, str):
                return value
            text = self.subtree_text(candidate)
            if text:
                return text
        raise Unsupported(f"{element.label!r} exposes no readable AXValue")

    def subtree_text(self, handle, *, depth: int = 4, limit: int = 200) -> str:
        """Text held under a control: string AXValues of descendants, and
        static-text titles, joined. A button's own description is not its text."""
        found: list[str] = []
        seen = [0]

        def walk(node, level: int) -> None:
            if level > depth or seen[0] >= limit:
                return
            for kid in self.ax.children(node):
                seen[0] += 1
                if seen[0] >= limit:
                    return
                value = self.ax.attr(kid, "AXValue")
                if isinstance(value, str) and value.strip():
                    found.append(value)
                elif normalise_role(self.ax.attr(kid, "AXRole")) == "text":
                    title = self.ax.attr(kid, "AXTitle") or self.ax.attr(kid, "AXDescription")
                    if isinstance(title, str) and title.strip():
                        found.append(title)
                walk(kid, level + 1)

        walk(handle, 0)
        return "\n".join(found)

    def type_text(self, text: str) -> dict:
        self._guard_foreground()
        switched = self.input_source.select_ascii()
        restored = None
        try:
            if switched.get("switched"):
                # let the layout switch settle; typing during it drops characters
                time.sleep(0.15)
            receipt = self.events.type_text(text)
        finally:
            if switched.get("switched"):
                restored = self.input_source.restore(switched.get("previous") or "")
        time.sleep(self.settle)
        receipt["input_source"] = switched
        if restored is not None:
            receipt["input_source_restored"] = restored
        return receipt

    def key(self, combo: str) -> dict:
        self._guard_foreground()
        receipt = self.events.key(combo)
        time.sleep(self.settle)
        return receipt

    def scroll(self, dy: int, dx: int = 0) -> dict:
        self._guard_foreground()
        receipt = self.events.scroll(dy, dx)
        time.sleep(self.settle)
        return receipt
