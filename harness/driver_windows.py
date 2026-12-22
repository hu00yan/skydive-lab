"""Windows, behind the same interface as macOS -- with the proof boundary marked.

This module exists so the driver surface cannot quietly become mac-shaped. The
verbs, the `Element` contract and the receipts are identical to `MacDriver`;
what differs is how much of it has been run. Nothing here has executed on a
Windows host, so `capabilities()` reports `verified: False` and every verb
refuses on a non-Windows machine instead of pretending.

What is written, and what it would take to prove it:

| verb      | Windows implementation                          | state |
| --------- | ----------------------------------------------- | ----- |
| click     | `user32.SetCursorPos` + `SendInput` (mouse)     | unverified |
| type/key  | `SendInput` with `KEYBDINPUT` scan codes        | unverified |
| scroll    | `SendInput` with `MOUSEEVENTF_WHEEL`            | unverified |
| open      | `os.startfile` / `subprocess open` on the exe   | unverified |
| capture   | not written: needs GDI `BitBlt` or the Desktop Duplication API | missing |
| tree      | not written: UI Automation, see the plan below  | missing |

The UI Automation plan, in the order it should be built:

1. `CoInitializeEx(None, COINIT_APARTMENTTHREADED)` through `ctypes`, then
   `CLSID_CUIAutomation` -> `IUIAutomation` by `CoCreateInstance`. No pywin32,
   no comtypes: the three interfaces needed are `IUIAutomation`,
   `IUIAutomationElement` and `IUIAutomationTreeWalker`.
2. `GetForegroundWindow` -> `ElementFromHandle` for the app the user is looking
   at, then `ControlViewWalker.GetFirstChildElement` / `GetNextSiblingElement`
   to walk the control view. That is the direct analogue of `AXChildren`, and
   it is what keeps `depth`/`limit` honest across platforms.
3. Per node: `CurrentControlType`, `CurrentName`, `CurrentAutomationId`,
   `CurrentBoundingRectangle`, `CurrentIsEnabled`, `CurrentIsOffscreen` and
   `GetCurrentPattern(UIA_InvokePatternId)`. Map control types to the same
   `role` strings `normalise_role` already produces, and keep the pattern
   pointer in `Element.meta["handle"]` exactly as macOS keeps the AXUIElement.
4. `press` -> `IUIAutomationInvokePattern.Invoke()`; `click` stays a real
   pointer click through `SendInput` so both platforms keep the same
   pointer-versus-action split.
5. Screenshots: `GetDC(NULL)` + `BitBlt` into a DIB, written as PNG through
   `WIC`, or -- cheaper to write first -- `powershell -c` with
   `System.Drawing.Graphics.CopyFromScreen`, which is one process launch per
   frame and therefore only good enough for `doctor()`.

Until steps 1-5 run on a real Windows host, `verified` stays `False` and no
task result from this driver may be reported as a Windows result.
"""

from __future__ import annotations

import subprocess
import sys

from .driver import Capabilities, Driver, Unsupported
from .elements import Element

UIA_PLAN = (
    "CoInitializeEx -> CoCreateInstance(CLSID_CUIAutomation) -> "
    "ElementFromHandle(GetForegroundWindow) -> ControlViewWalker children -> "
    "role/name/bounds per node -> InvokePattern for press"
)

IMPLEMENTED = {
    "click": "SendInput mouse via SetCursorPos + MOUSEEVENTF_LEFTDOWN/UP",
    "press": "IUIAutomationInvokePattern.Invoke (needs the tree first)",
    "type": "SendInput KEYBDINPUT with KEYEVENTF_UNICODE",
    "key": "SendInput KEYBDINPUT with virtual-key codes",
    "scroll": "SendInput MOUSEEVENTF_WHEEL",
    "open": "os.startfile",
    "capture": None,
    "tree": None,
}


class WindowsDriver(Driver):
    """Same interface as macOS. Reports itself unverified, always, until proven."""

    name = "windows"

    def __init__(self, *, verified: bool = False):
        self._verified = verified

    def capabilities(self) -> Capabilities:
        if sys.platform != "win32":
            return Capabilities("windows", False, False, False,
                                reason="not running on Windows; the Windows driver "
                                       "cannot be exercised from this host")
        missing = [verb for verb, how in IMPLEMENTED.items() if how is None]
        reason = ("unverified: no Windows host has run this driver"
                  if not self._verified else "")
        if missing:
            reason = (reason + "; " if reason else "") + "missing: " + ", ".join(missing)
        return Capabilities("windows", False, False, True, reason=reason)

    def _require_windows(self, verb: str) -> None:
        if sys.platform != "win32":
            raise Unsupported(f"windows {verb}: this host is {sys.platform}, not win32")
        if not self._verified:
            raise Unsupported(
                f"windows {verb}: implemented but never executed on a Windows host; "
                "set verified=True only after running the parity tasks from "
                "docs/baseline-protocol.md there")

    def capture(self, path=None):
        self._require_windows("capture")

    def elements(self, *, depth: int = 6, limit: int = 400) -> list[Element]:
        self._require_windows("elements")

    def click(self, x: int, y: int, *, button: str = "left", double: bool = False) -> dict:
        self._require_windows("click")
        import ctypes
        user32 = ctypes.windll.user32
        user32.SetCursorPos(int(x), int(y))
        down, up = (0x0002, 0x0004) if button == "left" else (0x0008, 0x0010)
        for flag in (down, up) * (2 if double else 1):
            user32.mouse_event(flag, 0, 0, 0, 0)
        return {"x": x, "y": y, "button": button, "double": double}

    def type_text(self, text: str) -> dict:
        self._require_windows("type")
        import ctypes
        from ctypes import wintypes

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG))]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("ki", KEYBDINPUT),
                        ("padding", ctypes.c_ubyte * 8)]

        user32 = ctypes.windll.user32
        for char in text:
            for flags in (0x0004, 0x0004 | 0x0002):  # KEYEVENTF_UNICODE, +KEYUP
                inp = INPUT(type=1, ki=KEYBDINPUT(0, ord(char), flags, 0, None))
                user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        return {"typed": text, "characters": len(text)}

    def key(self, combo: str) -> dict:
        self._require_windows("key")
        raise Unsupported("windows key: virtual-key table not written")

    def scroll(self, dy: int, dx: int = 0) -> dict:
        self._require_windows("scroll")
        import ctypes
        ctypes.windll.user32.mouse_event(0x0800, 0, 0, int(dy) * 120, 0)
        return {"dy": dy}

    def open_app(self, name: str) -> dict:
        self._require_windows("open")
        subprocess.Popen(["cmd", "/c", "start", "", name], shell=False)
        return {"opened": name}

    def frontmost(self) -> str:
        self._require_windows("frontmost")
        import ctypes
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        return str(hwnd)

    def describe(self) -> dict:
        """What a Windows host would do, for `--doctor` on any platform."""
        return {"driver": self.name, "platform": sys.platform, "verified": self._verified,
                "verbs": IMPLEMENTED, "uia_plan": UIA_PLAN}
