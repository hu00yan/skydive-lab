# Drivers: what actually moves the mouse

`harness/driver.py` is the seam between the deterministic shell and the
operating system. Everything above it speaks `Element`; a driver is the only
code that knows how a platform turns an element into a pixel, an accessibility
node or a key event.

```
capabilities()  what this host can do right now, and why not
capture()       a screenshot (full screen, or one window by id)
elements()      the accessibility tree, flattened to Elements
act()           click | press | focus | type | key | scroll | open
```

`act()` is the single entry point the loop calls; each verb returns a receipt
dict, so a step's log line is the platform's own answer rather than ours.

## Capabilities are asked, never declared

```python
Capabilities(name, capture, tree, input, scale, reason)
```

`reason` is the part that matters. A denied permission and a blank screen look
identical if a driver returns an empty list, and that ambiguity is exactly what
made the old AppleScript path report `elements: []` on a Mac where
Accessibility was in fact granted.

```
$ python3 -m harness.cli --doctor
{"capabilities": {"driver": "macos", "capture": true, "tree": true,
                  "input": false, "scale": 2.0, "ready": false, "missing": ["input"],
                  "reason": "input gated off (allow_foreground=False): ..."},
 "probes": {"capture": {"ok": true, "bytes": 2734829},
            "tree": {"ok": true, "count": 23, "first": ["Calculator", "7", "8", ...]},
            "frontmost": {"ok": true, "app": "Safari"}}}
```

## macOS (`harness/driver_macos.py`)

No dependency: `ctypes` against the frameworks that ship with the OS.

| Need | How |
| --- | --- |
| element tree | `AXUIElementCreateApplication(pid)` → `AXWindows` → `AXChildren` walk, with `AXRole/AXTitle/AXDescription/AXValue/AXPosition/AXSize` |
| click | `CGEventCreateMouseEvent` + `CGEventPost` at the HID tap |
| press | `AXUIElementPerformAction(el, "AXPress")` — no pointer, works on a background window |
| focus | `AXUIElementSetAttributeValue(el, "AXFocused", true)` |
| typing | per-character `CGEventCreateKeyboardEvent` with real keycodes and an explicit shift flag; unicode events only for non-ASCII |
| keys | `cmd+shift+s` → keycode + `CGEventSetFlags` |
| screenshot | `screencapture -x`, or `screencapture -x -l <CGWindowID>` for one window |
| frontmost app | first `layer == 0` window in `CGWindowListCopyWindowInfo` |

### Two grants, and which process owns them

Both are per-process, and a child inherits the grant of its responsible parent:

| Permission | Needed for | Where it is requested |
| --- | --- | --- |
| Accessibility | `tree`, `click`, `type`, `key`, `scroll`, `focus` | System Settings → Privacy & Security → Accessibility |
| Screen Recording | `capture` | System Settings → Privacy & Security → Screen & System Audio Recording |

On the machine this was built on, the app hosting the shell holds both, while
`osascript` does not — `osascript` carries its own TCC identity, so the same
tree that is readable through `AXUIElement` fails through AppleScript with
`-25211 (not allowed assistive access)`. That is why `screen.observe()` now goes
through the driver and keeps `ax_elements()` only as a legacy fallback.

### Two coordinate spaces

`Element` coordinates are **screen points**; screenshots are **pixels**.
`Capabilities.scale` is the ratio (`2.0` on a Retina display, read from
`CGDisplayModeGetPixelWidth / CGDisplayModeGetWidth`), and OCR boxes are
divided by it so both sources land in one space.

### The foreground gate

`MacDriver(allow_foreground=False)` is the default. Reading a tree and grabbing a
window are safe; moving the pointer and typing are not, because they land in
whatever is in front — which on someone's working machine means taking their
screen from them. With the gate closed, `capabilities().input` is `False`,
`click`/`type`/`key`/`scroll` raise `Unsupported`, and `activate()` refuses.
`open_app()` launches with `open -g` so it never raises a window.

Opting in is two conditions, not one:

```python
driver = MacDriver(allow_foreground=True)
with driver.foreground(budget=30) as session:   # refuses unless the machine is idle
    driver.act("type", None, "skydive-lab")     # posts real key events
# on the way out, the app that was in front gets re-activated
```

1. **Idle, measured now.** Before the first event the driver reads
   `ioreg -c IOHIDSystem` → `HIDIdleTime` and raises `ForegroundBusy` when the
   machine has been idle for less than `min_idle` (120 s by default): "nothing
   was sent". An unreadable idle time also refuses — blind is not allowed.
2. **Bounded, and given back.** `foreground(budget=…)` remembers the frontmost
   app, stops further input once the budget is spent, and re-activates the
   previous app on exit, including when the body raises.

The idle clock is reset by our own posted events, so the check applies to
*starting* a session, not to every verb inside it — re-checking per keystroke
would fail on the first one. `press` and `focus` are not gated at all: they are
accessibility actions on a named element and never touch the pointer or the
front window.

```bash
python3 -m harness.cli --window Calculator --observe-only    # background read + one-window grab
python3 -m harness.cli --foreground --budget 30 --app TextEdit --steps "..." --live
```

`--doctor` reports the idle reading next to the capabilities, so a refusal is
never a surprise:

```
"idle": {"ok": true, "seconds": 52, "needed_for_foreground": 120}
```

## Windows (`harness/driver_windows.py`) — unverified

Same interface, different amount of proof. `capabilities()` reports
`tree=False, capture=False` and the reason names what is missing; every verb
refuses off Windows, and on Windows the verbs that do have code still refuse
until the driver is constructed with `verified=True`. What exists:

| Verb | Implementation | State |
| --- | --- | --- |
| click / double | `SetCursorPos` + `SendInput` mouse | written, never executed |
| type | `SendInput` `KEYBDINPUT` + `KEYEVENTF_UNICODE` | written, never executed |
| scroll | `SendInput` `MOUSEEVENTF_WHEEL` | written, never executed |
| open | `cmd /c start` | written, never executed |
| key | not written (virtual-key table) | missing |
| tree | not written: UI Automation over ctypes COM | missing |
| capture | not written: GDI `BitBlt` / Desktop Duplication | missing |

The UI Automation plan — the call chain, the properties to read, the
`InvokePattern` for `press`, and the conditions for flipping `verified=True` —
is the module docstring of `harness/driver_windows.py`. Until that runs on a
real Windows host, no result from this driver may be reported as a Windows
result.

## What is verified here, and what is not

| Path | Evidence |
| --- | --- |
| macOS tree, coordinates, roles | live: Calculator's 21 controls read with positions, no window raise |
| macOS click | live: `7`, `Add`, `8`, `Equals` through `AgentLoop` took the display from `0` to `15`, verified against the tree |
| macOS window capture | live: `screencapture -l` of the Calculator window shows `7+8` and `15` |
| macOS `AXPress`, `focus` | live: `AXPress` on `Equals` computed `15`; `AXPress` on a dialog's `Cancel` dismissed the sheet without raising the app |
| macOS typing | keycode path unit-tested (`keycode_for`); posting real keycodes live was **not** confirmed — the earlier unicode-event attempt inserted `Abc` for `abc`, which is why the keycode path replaced it. The idle gate blocked the retry: the machine was in use (45–52 s idle against a 120 s threshold) |
| foreground gate | unit-tested: busy machine refused with zero events sent, unreadable idle refused, session budget enforced, previous app restored on exit and on exception |
| macOS keys (`cmd+n`) | live, but the same run showed keystrokes going to whichever window held focus, so treat the verb as verified and its targeting as the caller's job |
| Windows | nothing; no Windows host |

Everything in the driver modules is also exercised headless:
`harness/tests/test_driver.py` injects a dict-shaped AX tree and a recorder for
events, so `python3 -m unittest discover -s harness/tests -t .` needs no GUI,
no permission and no screen.
