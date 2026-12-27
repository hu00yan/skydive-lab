# Virtual display and the background-first route (macOS)

Direction (the owner, 2026-12-27): Skydive should run in the background while he
uses the Mac, and only fall back to the exclusive screen when background fails.
The priority order is now background (AX actions + window-scoped capture) ->
virtual display -> exclusive screen.

**Status of this pass.** Live measurements were run on 2026-12-27 09:56–09:58
(+0800) under the `capyres screen` lease (owner-away window), one phase at a
time, released after each. Raw JSON: `results/vdisplay-probe.json`; shots in
`~/.capy/work/vdisplay-probe/shots/`.

## Measured (live, on this Mac: macOS 27.2, M1 Pro)

| probe | measured |
| --- | --- |
| `CGVirtualDisplay` classes present | all four found in CoreGraphics (objc lookup) |
| create 1440x900 head, HiDPI requested | `applySettings` true, display id 6, **online in 368 ms** |
| online list with head | built-in (main) + `Skydive-VD` at x=-1440, 1440x900, scale 1 (HiDPI flag did not produce 2x because maxPixels == mode size), main still id 1 |
| his windows / cursor / frontmost during head lifetime | identical before/after (windows list unchanged; cursor (262,302); front Safari) |
| ScreenCaptureKit capture of the head | 1440x900 PNG, 2.12 MB, 441 ms, mean luma 146.8 (desktop) |
| `screencapture -x -D 2` of the head | 1440x900 PNG, 2.12 MB, 215 ms, luma 146.8 |
| **second head at the same time** | fails: `initWithDescriptor returned nil` (a second CGVirtualDisplay cannot be created while one is held) |
| TextEdit scratch window moved onto the head via `AXPosition` | (250,102) -> (-1360,80), err 0; AX tree readable there (`AXTextArea` at -1360,112 size 656x384) |
| `MacDriver.set_value` on that text area | 103.5 ms, read-back exact (`vd 后台文字 42`) |
| window-scoped capture (SCK, fixed with `NSApplication.shared`) | main-display window 198x202 px, 14.5 KB, 332 ms; `screencapture -l` same window 210x224 px, 145 ms |
| `CGEventPostToPid` key + click to the (not frontmost) TextEdit window | **no effect**: AXValue unchanged, focus unchanged, cursor/frontest unchanged |
| Finder background test: `open -g` + AXPress the "icon view" AXRadioButton then "list view" | radio values flipped 1->0->1 as expected, 567 / 590 ms per press, cursor (762,525) and frontmost unchanged, window closed cleanly |
| Finder menu-bar AXPress ("as Icons"/"as List") | returns 0 but did **not** change the view (radio buttons are the working route) |
| TextEdit background test: AXValue write | 307 ms, read-back `bg 后台输入 42`, cursor and frontmost unchanged, closed cleanly |
| Notes background test: AXValue on the search field | **ignored** (value and title stay `skyfall`, also after AXFocused) — Notes search needs focus + typed keys, so E11 is re-labelled `vd` |

Consequences for the design:
- The virtual head is real, capturable and AX-addressable, and creating it
  took 368 ms while leaving his screen state untouched. Limit: one head at a
  time. HiDPI needs `maxPixels` = 2x the mode.
- The background AX route is verified for exactly the shapes it was designed
  for: button/radio AXPress (Finder view switch), AXValue text writes
  (TextEdit), window-scoped capture by window id.
- `CGEventPostToPid` did not deliver input to a non-frontmost window, so the
  virtual display does **not** by itself give a pointer-free input channel;
  pointer/key steps still need the exclusive screen (or further work on
  making a background app's window key first). This is the decision fork the
  probe was set up to settle.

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
| `bg_ax` — `open -g`, AXPress / menu-item press, AXValue write, window close | **22** | 65% |
| `vd` — needs synthetic pointer or key chords (virtual head first, then exclusive) | **12** | 35% |
| `exclusive` — no virtual head and VD not possible | 0 | 0% |

The 11 needing pointer/keys: E3 (new-folder chord), E7/T27/T28 (inline rename with Return), E8 + E19 (cmd+a / cmd+delete), E20 (cmd+a / cmd+d), T23 (Solo
Arcanum webview click), T25 (cmd+l URL entry), T26 (cmd+shift+g sheet),
T30 (scroll). Eight of the 22 `bg_ax` tasks (E15/E16/T24/T32/T33 Safari web AX, E13 Preview toolbar, E4 menu/checkbox,
E12 Notes editor) are labeled from the AX model rather than measured, and are
the first to re-check if a live failure appears there.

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

## The bg_ax path in `skyfall_agent`

`python -m harness.skyfall_agent "<instruction>" --live --background --json --plan <plan>`
runs the same planner/verifier with `DriverDevice(background=True)`:

| step | background behaviour |
| --- | --- |
| `open` | `open -g -a <app>` via `MacDriver.open_app`, then reads the app's tree by name; the frontmost app is never consulted or raised (`frontmost_untouched: true`) |
| `click` / `press` | AXPress on the resolved element when it exposes `AXPress` (buttons, radio buttons, menu items); otherwise `BackgroundRefused` — never a pointer click |
| `focus` | resolves the target element and hands it on; the background app is not key, so AXFocused is not set — not needed because the next step writes AXValue to that element |
| `type` | `AXValue` write via `MacDriver.set_value`, verified by read-back (`driver.read_text`) |
| `key cmd+w` | AXPress on the target app's front standard window's `AXCloseButton` |
| `key` (other) / `scroll` | `BackgroundRefused` (falls back to virtual display / exclusive screen) |

14 unit tests in `harness/tests/test_background_mode.py` cover the dispatch
(AXPress vs pointer, AXValue vs keys, cmd+w vs other chords, focus resolution,
pointer-only refusal, end-to-end agent runs).

### Live check (2026-12-27 13:23 +0800, quiet-slot run): 3 of the bg_ax tasks

Command: `python3 -m experiments.bg_livecheck` (runs `harness.skyfall_agent
--live --background --json` for E1, E5, E9). Raw: `results/bg-livecheck.json`.

| task | result | steps (ms) | effect | cursor | frontmost |
| --- | --- | --- | --- | --- | --- |
| E1 Finder list view | done | open 785, click 479 | list-view radio 1.0, icon 0.0 | 273,294 -> 273,294 | Finder -> Finder |
| E5 TextEdit type | done | open 728, focus 19, type 211 | text = `wave4 line one` | 273,294 -> 273,294 | Finder -> Finder |
| E9 Finder close window | done | open 828, key 3681 | window gone (AXCloseButton) | 273,294 -> 273,294 | Finder -> Finder |

A run a minute earlier overlapped a sibling live pass that took the screen
lease and its job raised Finder (`front Safari -> Finder` only on E9, not from
this route); the quiet-slot rerun shows no front change on any of the three.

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

## How to re-run the live probe

When the Captain says the Mac is free again (idle >= 300 s at acquire time, or an explicit owner-away window):

```bash
cd ~/mycode/skydive-lab
capyres acquire screen --holder <thread-code> --ttl 300 &&
flock -w 600 ~/.capy/locks/screen.lock python3 -m experiments.vdisplay_probe \
  --phases vd,app,bg --out results/vdisplay-probe.json
capyres release screen --holder <thread-code>
```

The script itself refuses to start unless `HIDIdleTime >= 300 s`; `--allow-active` is only for an explicit owner-away window from the Captain.
It writes raw JSON to `results/vdisplay-probe.json` and shots to
`~/.capy/work/vdisplay-probe/shots/`. Phases can be run one at a time
(`--phases vd`, `--phases bg`).
