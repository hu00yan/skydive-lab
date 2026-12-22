"""Windows, behind the same interface as macOS -- with the proof boundary marked.

This module exists so the driver surface cannot quietly become mac-shaped. The
verbs, the `Element` contract, the receipts and the foreground gate are the
same as `MacDriver`; what differs is how much of it has been run.

Nothing here has executed on a Windows host. So the driver is split in two:

* the part that is *logic* -- which control pattern to use, how the tree
  flattens, how name and automation id are matched, what "the type landed"
  means, when input is refused -- lives in `harness/uia.py` and in this class,
  and is unit-tested headless by `tests/test_driver_windows.py` against a fake
  `UiaBackend`;
* the part that is *COM* -- `IUIAutomation` over `ctypes` -- is not written,
  because a client written blind is not evidence. The exact call chain it must
  follow is below and in `UIA_CHAIN`, and `capabilities()` keeps saying `tree`
  is missing until that client exists and has run on Windows.

| verb      | Windows implementation                              | state |
| --------- | --------------------------------------------------- | ----- |
| click     | `SendInput` mouse (`SetCursorPos` + down/up)        | unverified |
| type      | `SendInput` `KEYBDINPUT` + `KEYEVENTF_UNICODE`      | unverified |
| scroll    | `SendInput` `MOUSEEVENTF_WHEEL`                     | unverified |
| open      | `cmd /c start "" <name>`                            | unverified |
| key       | not written (virtual-key table)                     | missing |
| press     | `IUIAutomationInvokePattern.Invoke` via the backend | tested headless |
| focus     | `IUIAutomationElement::SetFocus` via the backend    | tested headless |
| tree      | `flatten_uia` over a `UiaBackend`; COM client       | logic tested, COM missing |
| read_text | `ValuePattern.Value` / `TextPattern` via backend    | tested headless |
| capture   | not written: GDI `BitBlt` / Desktop Duplication     | missing |

The UI Automation call chain, in the order a COM backend must follow it:

1. `SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)`
   (`user32`, context `-4`) **before** anything else, so that
   `BoundingRectangle` and `SetCursorPos` are both physical pixels and
   `Capabilities.scale` is meaningless on this platform (1.0, one space).
2. `CoInitializeEx(None, COINIT_APARTMENTTHREADED /* 0x2 */)`; accept `S_OK`
   and `S_FALSE`, treat `RPC_E_CHANGED_MODE` as "someone else owns the
   apartment, keep going".
3. `CoCreateInstance(CLSID_CUIAutomation {FF48DBA4-60EF-4201-AA87-54103EEF594E},
   None, CLSCTX_INPROC_SERVER /* 1 */, IID_IUIAutomation
   {30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}, &p)`. No pywin32, no comtypes.
4. `IUIAutomation::get_ControlViewWalker` -> `IUIAutomationTreeWalker`
   (`GetFirstChildElement`, `GetNextSiblingElement`). That walk is the direct
   analogue of `AXChildren`, and it is what keeps `depth`/`limit` honest
   across platforms. `ElementFromHandle(GetForegroundWindow())` roots it, or
   `GetFocusedElement`.
5. Per node: `get_CurrentControlType` (`UIA_ControlTypePropertyId` 30003),
   `get_CurrentName` (30005), `get_CurrentAutomationId` (30011),
   `get_CurrentBoundingRectangle` (30001), `get_CurrentIsEnabled` (30010),
   `get_CurrentIsOffscreen` (30022), `get_CurrentHasKeyboardFocus` (30008) --
   via `GetCurrentPropertyValue` into a `VARIANT` or the typed getter, the
   latter being what a `ctypes` client should use (`BSTR` in, `BSTR` out, freed
   with `SysFreeString`). Patterns are detected with the availability
   properties (`UIA_IsInvokePatternAvailablePropertyId` 30031,
   `UIA_IsValuePatternAvailablePropertyId` 30043) or by a failed
   `GetCurrentPattern(UIA_*PatternId, &p)`, and each node becomes a `UiaNode`
   with `handle = IUIAutomationElement*`.
6. `press` -> `GetCurrentPattern(UIA_InvokePatternId /* 10000 */)` ->
   `IUIAutomationInvokePattern::Invoke()`; for `selectionitem` / `toggle` /
   `expandcollapse` the same shape with `Select()` / `Toggle()` / `Expand()`.
   `click` stays a real pointer click through `SendInput` so both platforms
   keep the same pointer-versus-action split.
7. `focus` -> `IUIAutomationElement::SetFocus()`, then re-read
   `get_CurrentHasKeyboardFocus` on the same element -- the verification, not
   the call, is the proof.
8. `read_text` -> `IUIAutomationValuePattern::get_CurrentValue` for edits, or
   `IUIAutomationTextPattern::get_DocumentRange` +
   `IUIAutomationTextRange::GetText(-1, &bstr)` for documents. Both fold into
   `UiaNode.value`, which is what makes a `type` verifiable on this platform.
9. Capture, when it is written: `GetDC(NULL)` + `BitBlt` into a 32-bit DIB for
   the screen, or `PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT /* 2 */)` for
   one window, written out as PNG through `WIC` (`IWICImagingFactory` ->
   `CreateBitmapFromMemory` -> `CreateStreamFromMemory` -> encoder).

Vtable indices and `BSTR` ownership are read from `UIAutomationClient.idl` on
the first Windows host rather than guessed here: a wrong slot is a silent
crash, and the interface order is stable enough that the IDL is the only
source worth trusting. Until steps 1-9 have run there, `verified` stays
`False` and no task result from this driver may be reported as a Windows
result.
"""

from __future__ import annotations

import subprocess
import sys
import time

from .driver import Capabilities, Driver, ForegroundGate, Unsupported
from .elements import Element
from .uia import (UiaNode, check_focused, flatten_uia, plan, press_pattern,
                  text_of)

UIA_PLAN = (
    "CoInitializeEx -> CoCreateInstance(CLSID_CUIAutomation) -> "
    "ElementFromHandle(GetForegroundWindow) -> ControlViewWalker children -> "
    "role/name/bounds per node -> InvokePattern for press"
)

UIA_CHAIN = (
    {"step": 1, "call": "user32.SetProcessDpiAwarenessContext(-4)",
     "why": "UIA rectangles and SetCursorPos in one space: physical pixels"},
    {"step": 2, "call": "ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)",
     "why": "the apartment every later call needs"},
    {"step": 3, "call": "ole32.CoCreateInstance(CLSID_CUIAutomation, None, "
                        "CLSCTX_INPROC_SERVER, IID_IUIAutomation)",
     "why": "the automation object itself"},
    {"step": 4, "call": "IUIAutomation::get_ControlViewWalker -> "
                        "GetFirstChildElement / GetNextSiblingElement",
     "why": "the AXChildren analogue; keeps depth/limit honest"},
    {"step": 5, "call": "get_CurrentControlType / CurrentName / CurrentAutomationId / "
                        "CurrentBoundingRectangle / CurrentIsEnabled / CurrentIsOffscreen",
     "why": "one UiaNode per element"},
    {"step": 6, "call": "GetCurrentPattern(UIA_InvokePatternId) -> Invoke()",
     "why": "press without a pointer"},
    {"step": 7, "call": "IUIAutomationElement::SetFocus + CurrentHasKeyboardFocus",
     "why": "focus, then verify it"},
    {"step": 8, "call": "IUIAutomationValuePattern::CurrentValue / "
                        "TextPattern::DocumentRange.GetText(-1)",
     "why": "read a control back, so `type` is verifiable"},
    {"step": 9, "call": "GetDC(NULL)+BitBlt | PrintWindow(PW_RENDERFULLCONTENT) -> WIC PNG",
     "why": "capture, still unwritten"},
)

VERBS = {
    "click": "SendInput mouse via SetCursorPos + MOUSEEVENTF_LEFTDOWN/UP",
    "press": "IUIAutomationInvokePattern.Invoke through the uia backend",
    "focus": "IUIAutomationElement::SetFocus through the uia backend",
    "type": "SendInput KEYBDINPUT with KEYEVENTF_UNICODE",
    "key": None,
    "scroll": "SendInput MOUSEEVENTF_WHEEL",
    "open": 'cmd /c start "" <name>',
    "tree": "flatten_uia over a uia backend (COM client not written)",
    "read_text": "ValuePattern.Value / TextPattern through the uia backend",
    "capture": None,
}

STATE = {
    "click": "unverified", "type": "unverified", "scroll": "unverified",
    "open": "unverified", "key": "missing", "press": "tested headless",
    "focus": "tested headless", "tree": "logic tested, COM missing",
    "read_text": "tested headless", "capture": "missing",
}


class UiaBackend:
    """What the driver needs from UI Automation; the fake and COM share it.

    Mirrors `CtypesAX` on macOS: the driver owns the decisions, the backend
    owns the OS calls, and the fake is the one that runs in CI.
    """

    def roots(self, *, depth: int = 6, limit: int = 400) -> tuple[str, list[UiaNode]]:
        """(front window title, root nodes) of the foreground application."""
        raise NotImplementedError

    def frontmost(self) -> str:
        raise NotImplementedError

    def invoke(self, node: UiaNode, pattern: str = "invoke") -> None:
        raise NotImplementedError

    def set_focus(self, node: UiaNode) -> None:
        raise NotImplementedError

    def focused(self, node: UiaNode) -> bool:
        raise NotImplementedError

    def read_text(self, node: UiaNode) -> str:
        return text_of(node)


class WindowsDriver(ForegroundGate, Driver):
    """Same interface as macOS. Reports itself unverified, always, until proven."""

    name = "windows"

    def __init__(self, *, uia: UiaBackend | None = None, events=None, idle=None,
                 allow_foreground: bool = False, min_idle: int = 120,
                 verified: bool = False, settle: float = 0.15):
        self.uia = uia
        self.events = events
        self.idle = idle
        self.allow_foreground = allow_foreground
        self.min_idle = min_idle
        self.verified = verified
        self.settle = settle
        self._session: float | None = None
        self.last_app = ""
        self.last_foreground_seconds = 0.0

    # --- what this host can do --------------------------------------------

    def capabilities(self) -> Capabilities:
        hosted = sys.platform == "win32"
        tree = self.uia is not None
        input_ok = self.allow_foreground and (hosted or self.events is not None)
        reason: list[str] = []
        if not tree:
            reason.append("tree missing: no UI Automation backend (the ctypes COM client "
                          "is not written); pass uia=<UiaBackend> to drive a tree you own")
        reason.append("capture missing: GDI BitBlt / Desktop Duplication not written")
        if not self.allow_foreground:
            reason.append("input gated off (allow_foreground=False): clicks and keys would "
                          "take the foreground from whoever is using this machine")
        elif not input_ok:
            reason.append(f"input needs a Windows host for SendInput (this is "
                          f"{sys.platform}); inject events= to drive the gate headless")
        else:
            reason.append(f"foreground input also needs {self.min_idle}s of input idle at "
                          "the moment it starts, and gives the front back afterwards")
        if not self.verified:
            reason.append("unverified: no Windows host has run this driver")
        return Capabilities("windows", False, tree, input_ok, scale=1.0,
                            reason="; ".join(reason))

    def describe(self) -> dict:
        """What a Windows host would do, for `--doctor` on any platform."""
        return {"driver": self.name, "platform": sys.platform, "verified": self.verified,
                "verbs": VERBS, "state": STATE, "uia_plan": UIA_PLAN,
                "uia_chain": list(UIA_CHAIN)}

    def _require(self, verb: str) -> None:
        if self.uia is None:
            raise Unsupported(
                f"windows {verb}: no UI Automation backend on this run (the ctypes COM "
                "client is not written; see docs/drivers.md)")

    # --- eyes --------------------------------------------------------------

    def elements(self, *, depth: int = 6, limit: int = 400, app: str | None = None) -> list[Element]:
        caps = self.capabilities()
        if not caps.tree:
            raise Unsupported(caps.reason)
        self._require("elements")
        title, roots = self.uia.roots(depth=depth, limit=limit)
        self.last_app = app or title
        return flatten_uia(roots, app=self.last_app, depth=depth, limit=limit)

    def frontmost(self) -> str:
        self._require("frontmost")
        return str(self.uia.frontmost())

    def _restore(self, app: str) -> dict:
        """Give the front back. Written for a Windows host, never run on one."""
        if sys.platform != "win32":
            raise Unsupported("windows restore: not on win32")
        import ctypes
        hwnd = ctypes.windll.user32.FindWindowW(None, app)
        if not hwnd:
            return {"restored": app, "frontmost": False}
        ctypes.windll.user32.SetForegroundWindow(hwnd)
        return {"restored": app, "frontmost": True}

    def capture(self, path=None, window: int | None = None):
        raise Unsupported("windows capture: not written; the GDI/WIC path is in "
                          "docs/drivers.md, step 9 of the UI Automation chain")

    # --- hands -------------------------------------------------------------

    def click(self, x: int, y: int, *, button: str = "left", double: bool = False) -> dict:
        self._guard_foreground()
        if self.events is not None:
            return {"clicked": self.events.click(x, y, button=button, double=double),
                    "x": x, "y": y, "button": button, "double": double}
        if sys.platform != "win32":
            raise Unsupported(f"windows click: this host is {sys.platform}, not win32")
        import ctypes
        user32 = ctypes.windll.user32
        user32.SetCursorPos(int(x), int(y))
        down, up = (0x0002, 0x0004) if button == "left" else (0x0008, 0x0010)
        for flag in (down, up) * (2 if double else 1):
            user32.mouse_event(flag, 0, 0, 0, 0)
        return {"x": x, "y": y, "button": button, "double": double}

    def press(self, element: Element) -> dict:
        node = element.meta.get("handle")
        pattern = press_pattern(element)
        if node is None or pattern is None:
            raise Unsupported(
                f"{element.label!r} has no invokable UI Automation pattern "
                f"(patterns: {sorted(element.meta.get('patterns') or ())})")
        self._require("press")
        self.uia.invoke(node, pattern)
        time.sleep(self.settle)
        return {"pressed": element.label, "via": f"uia:{pattern}"}

    def focus(self, element: Element) -> dict:
        node = element.meta.get("handle")
        if node is None:
            raise Unsupported(f"{element.label!r} carries no UI Automation element")
        self._require("focus")
        self.uia.set_focus(node)
        time.sleep(self.settle)
        check = self.verify_focus(element)
        return {"focused": element.label, "verified": check["ok"], "why": check["why"]}

    def focused(self, element: Element) -> bool:
        node = element.meta.get("handle")
        if node is None:
            raise Unsupported(f"{element.label!r} carries no UI Automation element")
        self._require("focus")
        return bool(self.uia.focused(node))

    def read_text(self, element: Element) -> str:
        node = element.meta.get("handle")
        if node is None:
            raise Unsupported(f"{element.label!r} carries no UI Automation element")
        self._require("read_text")
        return self.uia.read_text(node)

    def type_text(self, text: str) -> dict:
        self._guard_foreground()
        if self.events is not None:
            return self.events.type_text(text)
        if sys.platform != "win32":
            raise Unsupported(f"windows type: this host is {sys.platform}, not win32")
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
        self._guard_foreground()
        raise Unsupported("windows key: virtual-key table not written")

    def scroll(self, dy: int, dx: int = 0) -> dict:
        self._guard_foreground()
        if sys.platform != "win32":
            raise Unsupported(f"windows scroll: this host is {sys.platform}, not win32")
        import ctypes
        ctypes.windll.user32.mouse_event(0x0800, 0, 0, int(dy) * 120, 0)
        return {"dy": dy}

    def open_app(self, name: str) -> dict:
        if sys.platform != "win32":
            raise Unsupported(f"windows open: this host is {sys.platform}, not win32")
        subprocess.Popen(["cmd", "/c", "start", "", name], shell=False)
        return {"opened": name}

    def plan(self, element: Element) -> dict:
        """Which verb this element wants, before anything is sent."""
        return plan(element)
