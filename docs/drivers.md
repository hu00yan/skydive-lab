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
read_text()     what a control holds now          -- the verification half
focused()       is keyboard focus on this element -- the verification half
```

`act()` is the single entry point the loop calls; each verb returns a receipt
dict, so a step's log line is the platform's own answer rather than ours.

## The contract, verb by verb

A receipt says what the driver *sent*. It never says what arrived: the event
backend cannot know. So every verb below states what it guarantees and what it
refuses, and the two verbs that can be checked are checked by reading the
platform back (`read_text`, `focused`).

| Verb | Guarantees | Refuses when |
| --- | --- | --- |
| `click(x, y)` | events posted, or backend called; receipt carries the point and button | the foreground gate is closed, the machine is busy or locked, or the session budget is spent (`ForegroundBusy`); no pointer input at all on this platform (`Unsupported`) |
| `press(e)` | the element's own accessibility action ran (`AXPress`, `InvokePattern`), no pointer moved, the window need not be front | the element carries no handle, has no action pattern, or the OS returns a non-zero error (`Unsupported`). **Not gated**: it cannot steal the foreground |
| `focus(e)` | an accessibility attribute was set, or `SetFocus` called; on Windows the receipt carries `verified` from a re-read | the element carries no handle, or the call fails (`Unsupported`). **Not gated** for the same reason as `press`. A focus that does not land is reported (`verified: false`), not raised |
| `type(text)` | printable characters were posted as real keycodes with an explicit shift flag; non-ASCII falls back to unicode events | the foreground gate is closed, busy, or locked; no keyboard input on this platform |
| `key(combo)` | one keycode plus modifier flags, pressed and released | same as `type`; an unknown key name is a `ValueError` from `parse_combo`, before anything is sent |
| `scroll(dy, dx)` | a scroll-wheel event at the current pointer | same gate as `type` |
| `open(name)` | the app is launched **in the background** (`open -g`), the window is never raised; receipt carries the pid | the app never comes up (`Unsupported`) |
| `read_text(e)` | the control's current text from the platform (`AXValue`, `ValuePattern.Value`, `TextPattern`) | the element has no handle or exposes no readable value — never an empty string as a stand-in for "cannot read" |
| `focused(e)` | a fresh read of where keyboard focus actually is | the element has no handle |
| `activate(app)` | the app is raised | the gate is closed, busy or locked — the same conditions as `type`, because raising an app is taking the screen |

Two exception types, and the difference matters to a caller:

* `Unsupported` — this host cannot do that at all. Retrying is pointless.
* `ForegroundBusy` — this host could, but someone is using it. Retry later, or
  never; it is not an error in the caller's logic.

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
            "frontmost": {"ok": true, "app": "Safari"},
            "idle": {"ok": true, "seconds": 52, "needed_for_foreground": 120}}}
```

`input` is a promise about the *driver's own gate*, not about the OS: a driver
constructed with `allow_foreground=False` reports `input=False` even though
every grant is present and the machine is idle.

## The foreground gate

Pointer and keyboard input land in whatever is in front. On a machine somebody
is using, that means taking their screen. `ForegroundGate` (in `driver.py`) is
the one place either platform decides whether that is allowed, so the rule is
identical on macOS and Windows:

```python
driver = MacDriver(allow_foreground=True)
with driver.foreground(budget=30) as session:   # refuses unless the machine is free
    driver.act("type", None, "skydive-lab")     # real key events
# on the way out, the app that was in front gets re-activated
```

Three conditions, all of which must hold to *start* a session:

1. **Opted in.** `allow_foreground=True`. Without it `input` is `False` and
   every pointer or keyboard verb raises `Unsupported`.
2. **Idle, measured now.** `HIDIdleTime` (macOS) or `GetLastInputInfo` minus
   `GetTickCount64` (Windows), in whole seconds, at least `min_idle` (120 s by
   default). An unreadable idle time refuses: blind is not allowed. Our own
   posted events reset the clock, so this can only be a check on starting —
   re-checking per keystroke would fail on the second one.
3. **Unlocked.** `CGSSessionScreenIsLocked` must be false. A locked console
   gives the keyboard to the login window, so posted keystrokes would be
   aimed at a password field. This is not a heuristic: it is checked, and it
   refuses with `ForegroundBusy("the screen is locked ...")`.

**The gate refuses on exactly three conditions — a locked screen, an idle time
below `min_idle`, or an idle time it cannot read — and nothing is sent in any
of them.** "Nothing was sent" is a literal claim: the check happens before the
first event, so a refusal leaves the machine byte-for-byte as it was found, with
no window raised, no app launched and no keystroke queued. That is why the
live check can be handed to someone else to run: it asks the same three
questions read-only *before* it launches TextEdit.

Inside a session only the time budget applies; when it is spent, further input
raises `ForegroundBusy` instead of running. On exit — normally or through an
exception — the previously frontmost app is re-activated, and the elapsed
foreground time lands in `driver.last_foreground_seconds`.

What this means for a caller:

* Reading (`capture`, `elements`, `read_text`, `focused`) is never gated. Read
  as much as you like.
* `press` and `focus` are never gated either: they are accessibility actions on
  a named element and work on a background window. **Prefer them over clicks**
  when the tree offers a pattern; the loop already does.
* `open` is never gated: it launches with `open -g`.
* Anything that can refuse must be allowed to refuse. Catching
  `ForegroundBusy` and pressing on is how a shell ends up typing into someone
  else's window.

```bash
python3 -m harness.cli --window Calculator --observe-only    # background read + one-window grab
python3 -m harness.cli --foreground --budget 30 --app TextEdit --steps "..." --live
python3 -m harness.livecheck idle                            # what the gate sees right now
```

## macOS (`harness/driver_macos.py`)

No dependency: `ctypes` against the frameworks that ship with the OS.

| Need | How |
| --- | --- |
| element tree | `AXUIElementCreateApplication(pid)` → `AXWindows` → `AXChildren` walk, with `AXRole/AXTitle/AXDescription/AXValue/AXPosition/AXSize` |
| click | `CGEventCreateMouseEvent` + `CGEventPost` at the HID tap |
| press | `AXUIElementPerformAction(el, "AXPress")` — no pointer, works on a background window |
| focus | `AXUIElementSetAttributeValue(el, "AXFocused", true)` |
| focus check | `AXUIElementCreateSystemWide` → `AXFocusedUIElement`, compared with `CFEqual` against the element's own handle, falling back to `AXFocused` |
| typing | per-character `CGEventCreateKeyboardEvent` with real keycodes and an explicit shift flag; unicode events only for non-ASCII |
| keys | `cmd+shift+s` → keycode + `CGEventSetFlags` |
| text read-back | `AXValue` on the handle |
| screenshot | `screencapture -x`, or `screencapture -x -l <CGWindowID>` for one window |
| frontmost app | first `layer == 0` window in `CGWindowListCopyWindowInfo` |
| idle / lock | `ioreg -c IOHIDSystem` `HIDIdleTime`; `CGSSessionScreenIsLocked` from `IOConsoleUsers` |

### Two grants, and which process owns them

Both are per-process, and a child inherits the grant of its responsible parent:

| Permission | Needed for | Where it is requested |
| --- | --- | --- |
| Accessibility | `tree`, `click`, `type`, `key`, `scroll`, `focus` | System Settings → Privacy & Security → Accessibility |
| Screen Recording | `capture` | System Settings → Privacy & Security → Screen & System Audio Recording |

On the machine this was built on, the app hosting the shell holds both, while
`osascript` does not — `osascript` carries its own TCC identity, so the same
tree that is readable through `AXUIElement` fails through AppleScript with
`-25211 (not allowed assistive access)`. That is why `screen.observe()` goes
through the driver and keeps `ax_elements()` only as a legacy fallback.

### Two coordinate spaces

`Element` coordinates are **screen points**; screenshots are **pixels**.
`Capabilities.scale` is the ratio (`2.0` on a Retina display, read from
`CGDisplayModeGetPixelWidth / CGDisplayModeGetWidth`), and OCR boxes are
divided by it so both sources land in one space.

### Verifying instead of assuming

```python
editor = resolve("editable area", driver.elements(app="TextEdit")).element
driver.act("focus", editor)
driver.verify_focus(editor)        # {"ok": True, "why": "... has keyboard focus"}
driver.act("type", None, "skydive-lab")
driver.verify_typed(editor, "skydive-lab")   # {"ok": True, "seen": "skydive-lab", ...}
```

Two details that cost an evening if learned the hard way:

* Keep the `Element` you typed into. Once a text area holds text its
  accessibility *label* becomes that text, so re-resolving `"editable area"`
  after a successful type finds nothing — which looks like a failure.
* `verify_typed` returns `seen`, always. An empty `seen` and an unreadable
  control are different answers, and only one of them is a bug.

## Windows (`harness/driver_windows.py`) — no Windows host yet

Same interface, different amount of proof. The driver is deliberately split:

| Half | Where | State |
| --- | --- | --- |
| element model, flattening, targeting, pattern choice, type/focus verification, idle arithmetic, the foreground gate | `harness/uia.py` + `WindowsDriver` | implemented, unit-tested headless |
| `IUIAutomation` over `ctypes`, and capture | not written | missing |

`WindowsDriver` takes a `UiaBackend` — the seam that a real COM client and the
test fake both implement (`roots`, `frontmost`, `invoke`, `set_focus`,
`focused`, `read_text`). Tests drive it with a dict-shaped tree, so
`elements()`, `press`, `focus`, `read_text` and `verify_typed` are exercised on
this Mac; nothing about that makes them a Windows result.

What the pure layer fixes, and why it is the part that was worth writing first:

| Concern | Rule |
| --- | --- |
| control types → roles | `UIA_*ControlTypeId` → the same role strings `normalise_role` produces on macOS (`button`, `field`, `editor`, `window`, …), so targeting and the loop's logs read the same on both platforms |
| labels | `Name`, then `Value` for text-like roles, then the "editable area"/"text field" synthetic labels, then `AutomationId` — the id is a programmer's name for a control, not what is drawn on it |
| flattening | the macOS rules: unnamed containers dropped, zero-area nodes walked but not emitted, `depth`/`limit` counted the same way, offscreen dropped (`keep_offscreen=True` to see them) |
| targeting | `AutomationId` exact match first, then the shared label scorer in `target.py` |
| `press` | the cheapest real pattern: `invoke` → `selectionitem` → `toggle` → `expandcollapse`; `click` stays a pointer click so the pointer-versus-action split matches macOS |
| `type` verification | `ValuePattern.Value` (edits) or `TextPattern` document text, read back after the keys |
| idle | `GetLastInputInfo().dwTime` against `GetTickCount64()`, modulo 2^32 because `dwTime` wraps every 49.7 days |
| foreground gate | the same `ForegroundGate` as macOS, with `ForegroundBusy` on a busy machine and `Unsupported` when the idle time cannot be read |
| coordinates | a DPI-aware process gets physical pixels from UIA, and `SendInput` takes physical pixels, so `scale` is 1.0 here — unlike macOS, where points and pixels differ |

The COM call chain, in the order a client must follow it — `CoInitializeEx`,
`CoCreateInstance(CLSID_CUIAutomation)`, `get_ControlViewWalker` for the
`AXChildren` analogue, the `Current*` property getters, `GetCurrentPattern`
for `Invoke`/`Value`/`Text`, `SetFocus` then `CurrentHasKeyboardFocus`, and
`GetDC(NULL)+BitBlt` / `PrintWindow` → WIC for capture — is written out with
the exact identifiers and interfaces in the module docstring and in
`UIA_CHAIN`. Vtable slots and `BSTR` ownership are to be taken from
`UIAutomationClient.idl` on the first Windows host rather than guessed: a wrong
slot index is a silent crash.

Until that runs on a real Windows host, `verified` stays `False`, `capture`
stays `missing`, and no result produced by this driver may be reported as a
Windows result.

## What is verified here, and what is not

| Path | Evidence |
| --- | --- |
| macOS tree, coordinates, roles | live: Calculator's 21 controls read with positions, no window raise |
| macOS click | live: `7`, `Add`, `8`, `Equals` through `AgentLoop` took the display from `0` to `15`, verified against the tree |
| macOS window capture | live: `screencapture -l` of the Calculator window shows `7+8` and `15` |
| macOS `AXPress` | live: on `Equals` computed `15`; on a dialog's `Cancel` dismissed the sheet without raising the app |
| macOS `focus`, `read_text`, `verify_typed` | unit-tested against an injected AX tree: focus is confirmed by `AXFocusedUIElement` identity, typing by `AXValue`; **no live typing run has succeeded yet** — see below |
| foreground gate | unit-tested: busy machine refused with zero events sent, unreadable idle refused, locked screen refused, session budget enforced, previous app restored on exit and on exception |
| `keycode_for` / `parse_combo` | unit-tested: letters, digits, shifted symbols, non-ASCII fallback, modifier flags |
| Windows logic | unit-tested headless against a fake `UiaBackend`: flattening, ids, pattern choice, focus/type verification, gate |
| Windows COM, capture | nothing; no Windows host, no client written |

The live typing run is the one gap, and it is blocked by the machine rather than
by the code: on 2026-12-23 the console session was **locked**
(`CGSSessionScreenIsLocked: true`) while idle, so `harness.livecheck typing`
refused correctly instead of typing into the login window:

```
{"step": "idle", "seconds": 361, "needed": 120, "screen_locked": true, "gate": "closed",
 "frontmost": "Preview"}
{"step": "refused", "error": "ForegroundBusy: the screen is locked: keystrokes would land
 in the login window; nothing was sent"}
```

The run that has to be repeated on an unlocked, idle machine is one command,
needs no arguments, and takes about ten seconds:

```bash
python3 -m harness.livecheck typing     # new TextEdit document, type, read back, close
```

It exits 3 and touches nothing if the gate is closed, 2 if it cannot find the
text area, 1 if a step failed to verify, 0 only when focus, typing and closing
all verified. It launches TextEdit with `open -g` **after** the gate opens,
types into a document in a fresh temporary directory, verifies through
`AXValue`, closes with `cmd+w` and presses the discard button through
`AXPress`, and re-activates whatever was in front. `--budget` (seconds of
foreground, default 25) and `--min-idle` (default 120) exist for testing the
gate itself; neither is needed for a normal run.

Checked against the locked machine on 2026-12-23:

```console
$ python3 -m harness.livecheck typing; echo "exit=$?"
{"step": "refused", "gate": "locked", "idle": 726, "needed": 120, "reason": "the screen is
 locked: keystrokes would land in the login window; nothing was launched and nothing was sent"}
exit=3
```

TextEdit was not launched by that run (`pgrep TextEdit` empty afterwards), which
is the property that makes it safe to hand over.

Everything in the driver modules is also exercised headless:
`harness/tests/test_driver.py` and `harness/tests/test_driver_windows.py`
inject a dict-shaped tree and a recorder for events, so
`python3 -m unittest discover -s harness/tests -t .` needs no GUI, no
permission and no screen.
