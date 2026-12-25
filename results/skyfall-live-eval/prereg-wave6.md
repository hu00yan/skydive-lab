# Wave 6 pre-registration — offline fixes for the wave-5 failure surface

Written before any live re-run. The 10 task instructions and their 36 steps
are unchanged (`results/skyfall-live-eval/tasks.json`). The `setup` block now
states the starting state explicitly, and the runner recreates and verifies
it (stopping before the first task if it cannot).

## What changed (offline)

1. **Modifiers: correct Shift bit + released after every chord.**
   - `harness/driver_macos.py`: the Shift flag was coded `0x200000`, which is
     not a CGEventFlags modifier bit (Shift is `0x20000`); so `cmd+shift+n`
     went out without Shift. Fixed in `MODIFIERS` and in `type_text`.
   - A chord now posts its key-up with flags `0`, then posts key-up events for
     the modifier keycodes (55/56/58/59) it used and re-reads
     `CGEventSourceFlagsState`. `type_text` releases first, **refuses**
     (`RuntimeError` -> a clean step failure) when a modifier is still held
     afterwards, and stamps every character event with explicit flags so no
     state is inherited.
   - Live verification of the mechanism (read-only apart from key-ups): the
     HID source was actually stuck at `0x20100000` (Command set), and posting
     the modifier key-ups cleared it to `0x20000000`.
2. **Bound windows for live steps.**
   - `python -m harness.skyfall_agent ... --window Finder=skyfall-eval
     --window TextEdit=scratch.txt` (repeatable `APP=TITLE`). Observations
     read only the bound window and raise `WindowMismatch` when another
     standard window of that app is in front (Finder's `Recents` is a refusal,
     never a click target). `open` raises the bound window via `AXRaise` and
     verifies it is the front standard window; panels/dialogs (View Options)
     stay readable over it.
   - The runner passes the `setup.windows` bindings to every task except E10,
     which opens its own new Finder window and therefore runs unbound.
3. **Default AX depth 8 (was 6).** At depth 6 Finder's sidebar `Tags`
   section is cut off; at depth 8 `绿色` is an `AXStaticText` in the tree and
   the pruner picks it. Confirmed on the live Finder window (read-only
   observation) before pre-registration.
4. **Repeatable scratch setup (`harness/skyfall_setup.py`, used by the
   runner).** Creates/restores `~/Documents/skyfall-eval` (`alpha.txt`,
   `beta.txt`, empty `scratch.txt`, `archive/`; removes `gamma*`,
   `wave4-scratch`, `Pasted *.fileloc`), clears the flow library (backup in
   `~/.capy/work/skyfall-eval/`), closes Finder windows/panels, opens one
   `skyfall-eval` window on the folder in icon view, closes TextEdit documents
   and opens the empty `scratch.txt`; then verifies folder contents, exactly
   one front Finder window in icon view, no panel, exactly one TextEdit
   document. A failed verify aborts the pass.

Offline suite state: `cua_policy` 38/38 (36-step snapshot still 34/36, 0
wrong, 2 refused), `harness` 335/335.

## Pre-registered expectations for the next re-run

| id | wave 5 | expected wave 6 | reason |
| --- | --- | --- | --- |
| E1 | pass | pass (2/2) | unchanged, now bound to `skyfall-eval` |
| E2 | pass | pass (3/3) | unchanged |
| E2r | pass (memory) | pass (3/3, reused) | unchanged |
| E3 | fail (2/4, wrong paste) | pass (4/4) if Finder's rename field exposes the typed text, else clean refusal at the type step | Shift bit fixed, chord released; no `.fileloc` paste, no stray window |
| E4 | pass | pass (5/5) | panel stays readable over the bound window |
| E5 | fail (2/3) | pass (3/3) | Command released/all flags explicit; bound to `scratch.txt` |
| E6 | fail (2/3) | pass (3/3) | same, unicode fallback with flags 0 |
| E7 | fail (1/5) | pass (5/5) | front Finder window is `skyfall-eval`; `alpha.txt` in the depth-8 tree |
| E8 | fail (1/3) | pass (3/3) | `gamma.txt` left by E7; `cmd+delete` released after |
| E9 | pass | pass (2/2) | unchanged |
| E10 | fail (2/3) | pass (3/3) if the new Finder window is front and the sidebar tag resolves, else clean refusal | unbound new window; `绿色` at depth 8 |

Predicted aggregate if the two named causes were the whole failure surface:
**10/10 tasks, 36/36 steps**, 0 model calls, 0 replans, 0 stale clicks.
Conservative floor: **9/10** (E3 or E10 refusing a target that is not in the
tree). No step can pass without a witness; a refusal is a clean failure.
