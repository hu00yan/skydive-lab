# Virtual display and the background-first route (macOS)

Direction (the owner, 2026-12-27): Skydive should run in the background while he
uses the Mac, and only fall back to the exclusive screen when background fails.
The priority order is now background (AX actions + window-scoped capture) ->
virtual display -> exclusive screen.

**Status of this pass.** The code, the offline probes and the unit tests are
done. Live measurement on this Mac was **stopped and not run**: the Captain
called off all screen access while the owner was at the machine, so every number
marked *pending* below has a frozen script waiting for an idle window.

## What was measured (offline, read-only)

| probe | result |
| --- | --- |
| macOS / hardware | macOS 27.2 (build 26B123), Apple M1 Pro (MacBookPro18,3), 32 GB |
| displays online (`vdisplay list`) | 1 (built-in, id 1, 1512x982 pt, 3024x1964 px, main) |
| `CGVirtualDisplayDescriptor`, `CGVirtualDisplayMode`, `CGVirtualDisplaySettings`, `CGVirtualDisplay` | all four classes present in the loaded CoreGraphics image (objc runtime class lookup) |
| `harness/vdisplay.m` | compiles with CLT clang; `vdisplay list` emits JSON |
| `harness/sck_probe.swift` | compiles with CLT swiftc; `list` returns SCShareableContent displays + windows |
| accessibility trust of this shell | `AXIsProcessTrusted() == true` |
| unit suite after this change | 640 tests OK (includes `test_vdisplay.py`, new `set_value` tests) |

## The three options

### 1. CGVirtualDisplay (chosen)

The private CoreGraphics class BetterDisplay, DeskPad and the open-source
`vdisplay`/`VScreen` tools use. It creates a real compositor target with no
physical screen; apps, AX, and ScreenCaptureKit treat it as a monitor.

- **Headless on Apple Silicon**: the classes exist here; creation, HiDPI modes
  and simultaneous head count are *pending* (probe phase `vd`).
- **Capture**: ScreenCaptureKit `SCScreenshotManager` by display id
  (`sck_probe display`), and by window id (`sck_probe window`), both wired.
  `CGDisplayStream` is obsoleted on macOS 15 and known to return nothing for
  virtual displays, which is why this uses ScreenCaptureKit only.
- **AX tree**: an app does not "run on" a display; you move its window there
  (`AXUIElementSetAttributeValue` `AXPosition`) and the tree follows the
  window. Probe phase `app` measures exactly that, then reads/writes the
  window through AX and captures it by id.
- **Cost**: ~250 lines ObjC (`vdisplay.m`) + ~160 lines Swift
  (`sck_probe.swift`), compiled on demand with the Command Line Tools, no
  App Store sandbox, no paid spend. Runtime cost of a 1440x900@2 head is
  *pending* (expect a few MB of compositor memory).
- **The hard caveat**: macOS has one hardware pointer across all displays.
  Synthetic `CGEventPost` clicks at virtual-display coordinates move the
  visible cursor and can change the front app. A virtual head therefore only
  becomes "does not touch his screen" if (a) input lands through AX actions
  (already background-safe), or (b) per-process delivery works —
  `CGEventPostToPid` for keys and mouse, measured in probe phase `app`.

### 2. A second Space (desktop)

Not viable as built: macOS exposes no supported API to create or switch a
Space; the tools that do it (yabai) need SIP disabled and private Space APIs.
A Space shares the single pointer, the menu bar and the console focus, and
ScreenCaptureKit only captures on-screen windows, so an off-Space window is
not capturable. It solves none of the conflicts a virtual head solves.
(`AeroSpace.app` is installed on this Mac, but it tiles windows on the current
display rather than providing an isolated head.)

### 3. A headless window-server session

The Windows analogue is a second RDP login session (what MiniMax Code's
"background desktop" does for Hercules). macOS has no supported equivalent
for the same logged-in user: a second session means a different login user
and Fast User Switching, which switches the console away from the owner — the
opposite of the goal. A virtual display inside his session is the macOS
equivalent and is what we build.

## Background path (priority 1): AX actions + window-scoped capture

Already in the driver: `press` (AXPress), `focus` (AXFocused), `open` (`open -g`),
window capture by id (`screencapture -l`), tree reads for a named app without
raising it. Added in this pass:

- `CtypesAX.set_value(element, text)` and `MacDriver.set_value(element, text)`:
  writes `AXValue` with no key events and no pointer; `verify_typed` reads it
  back. This is how a text field is filled in the background.
- `sck_probe window <id>`: ScreenCaptureKit single-frame capture of one window
  (does not raise the window; works across Spaces and on a virtual head).

### How many of the 34 tasks can run that way?

`experiments/vdisplay_routes.py` classifies the 34 unique tasks in
`results/skyfall-live-eval/tasks36.json` (E2r is a repeat and excluded) by
their recorded steps:

| route | tasks | share |
| --- | ---: | ---: |
| `bg_ax` — `open -g`, AXPress / menu-item press, AXValue write, window close | **23** | 68% |
| `vd` — needs synthetic pointer or key chords (virtual head first, then exclusive) | **11** | 32% |
| `exclusive` — no virtual head and VD not possible | 0 | 0% |

The 11 needing pointer/keys: E3 (new-folder chord), E7/T27/T28 (inline rename with Return), E8 + E19 (cmd+a / cmd+delete), E20 (cmd+a / cmd+d), T23 (Solo
Arcanum webview click), T25 (cmd+l URL entry), T26 (cmd+shift+g sheet),
T30 (scroll). Seven of the 23 `bg_ax` tasks (E15/E16/T24/T32/T33 Safari web AX,
E13 Preview toolbar, E4 menu/checkbox) are labeled from the AX model rather
than measured, and are the first to re-check if a live failure appears there.

Three representative background tests were frozen in
`experiments/vdisplay_probe.py` phase `bg` (not yet run, per the stop):

1. **Finder click** — `open -g` on `~/Documents/skyfall-eval`, AXPress the
   "as List" toolbar button (fallback: View > as List menu item), assert the
   outline appears, close the window we opened.
2. **TextEdit type via AX value set** — open one plain-text scratch document
   (`~/.capy/work/vdisplay-probe/scratch-vd.txt`), `set_value` on its text
   area, read back, take a window-scoped SCK shot; reset and close cleanly.
3. **Notes search** — `open -g -a Notes`, `set_value("skyfall")` on the search
   field, count matching AX rows, clear the field, close the window.

Every step records cursor position and frontmost app before and after; the
pass/fail gate is "AX action + state change verified + cursor unchanged +
frontmost app unchanged".

## Default and fallback rules

1. **Background by default.** If a step resolves to a target that exposes
   AXPress (or is a text field that accepts AXValue), act on it through AX and
   verify by re-reading the tree. Never move the pointer for that.
2. **Virtual display when a step needs pointer or keys.** Put the target app's
   window on the virtual head, capture the head or the window by id, and send
   input only if per-process delivery is verified; otherwise it is pointer
   work and takes the exclusive path.
3. **Exclusive screen is the last resort** — foreground gate, idle check and
   the existing `~/.capy/locks/screen.lock` lease rules are unchanged. A
   virtual head does not change lease rules or the idle gate.
4. A step that cannot be done by 1 or 2 falls through to 3, never silently.

## How to run the pending live probe

When the Captain says the Mac is free again (idle >= 300 s at acquire time):

```bash
cd ~/mycode/skydive-lab
capyres acquire screen --holder <thread-code> --ttl 300 &&
flock -w 600 ~/.capy/locks/screen.lock python3 -m experiments.vdisplay_probe \
  --phases vd,app,bg --out results/vdisplay-probe.json
capyres release screen --holder <thread-code>
```

The script itself refuses to start unless `HIDIdleTime >= 300 s` (override only
with `--allow-active`, which is never to be used while he is at the machine).
It writes raw JSON to `results/vdisplay-probe.json` and shots to
`~/.capy/work/vdisplay-probe/shots/`. Phases can be run one at a time
(`--phases vd`, `--phases bg`).
