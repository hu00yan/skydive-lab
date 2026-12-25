# Wave 7 pre-registration — offline fixes for the wave-6 failure surface

Written before the next live re-run. The 10 task instructions and their 36
steps are unchanged (`results/skyfall-live-eval/tasks.json`).

## What changed (offline)

1. **IME-proof ASCII typing (`harness/driver_macos.py`).**
   - New `CtypesInputSource` (HIToolbox TIS): `select_ascii()` reads the current
     input source, and when it is not ASCII-capable selects an ASCII-capable
     keyboard layout (`com.apple.keylayout.ABC` / `US` / `ABC-India` /
     `USExtended`, else the first selectable ASCII-capable keyboard source via
     `TISCreateInputSourceList` + `TISSelectInputSource`). It verifies the
     switch by re-reading the current source; if no ASCII source can be
     selected or the switch does not take, it raises `Unsupported` **before
     any key is posted** (a clean refusal, not garbage text).
   - `MacDriver.type_text` wraps every type in `select_ascii()` / `restore()`
     of the previous source (restored in `finally`, even if posting raises),
     and records `input_source` / `input_source_restored` in the receipt. When
     the current source is already ASCII-capable, nothing is switched.
   - Live read-only verification on this Mac: current source was
     `com.bytedance.inputmethod.doubaoime.pinyin`; `select_ascii()` switched to
     `com.apple.keylayout.ABC` and `restore()` put the Doubao Pinyin source
     back (both verified by `TISCopyCurrentKeyboardInputSource`).
2. **`绿色` tie in two Finder windows (`harness/skyfall_agent.py`).**
   - `flatten()` now records the child-index `path` in each element's `meta`.
   - `unique_label_choice` breaks a label tie only when every match is the
     same role at the same tree path tail and exactly one sits in the
     frontmost window (the same sidebar row mirrored in several windows) —
     then the frontmost window's row is chosen. A tie within one window or
     across different tree positions is still refused as ambiguous; no
     positional guessing.
3. **Finders' new-folder rename sheet (`harness/skyfall_agent.py`).**
   - A `type` step with no editor element to read back is tagged
     `unverified-no-editor`. When the next planned step is `key Return`, the
     agent sends the Return and verifies the rename by the new tree: the typed
     text must become a label that was not there before (polled up to 1.2 s).
     Both the type and Return steps are then recorded verified, with the
     reason naming the new label. If the label never appears (or the next
     step is not Return), the step stays a clean refusal as before.
   - If a focused editable element exists in the pre-type tree it is now used
     for read-back (no target needed).
4. **Frontmost restore (`harness/driver_macos.py`, `run_live_eval.py`).**
   - New `activate_app()` resolves the bundle id (by app name, else by the
     running process name via System Events — `river-pilot` is
     `ai.river.pilot`, which is why `open -a river-pilot` did nothing), then
     activates by bundle id, by name, or via System Events `frontmost`. The
     runner verifies the frontmost app after every restore, prints and records
     a `restore_failures` entry when it does not take, and never assumes.
   - `MacDriver.activate` / `_restore` use the same helper and keep verifying
     the frontmost app. Live read-only checks: `app_bundle_id("river-pilot")`
     -> `ai.river.pilot`; bundle-id activation verified on the current
     frontmost app.

Offline suite state: `harness` **346/346**, pipeline `tests` 17/17,
`cua_policy` 38/38 (including the 36-step replay), and the 36-step frozen
snapshot stays **34/36 landed, 0 wrong, 2 refused** (the two scroll steps).

## Pre-registered expectations for the next re-run

| id | wave 6 | expected next | reason |
| --- | --- | --- | --- |
| E1 | pass | pass (2/2) | unchanged |
| E2 | pass | pass (3/3) | unchanged |
| E2r | pass (memory) | pass (3/3, reused) | unchanged |
| E3 | fail (2/4, no editor read-back) | pass (4/4) if the folder label appears after Return, else clean refusal (2/4) | deferred verification by the new tree |
| E4 | pass | pass (5/5) | unchanged |
| E5 | fail (2/3, IME composed the ASCII) | pass (3/3) | type runs with ABC selected, restored afterwards; read-back should equal `wave4 line one` |
| E6 | fail (1/3, knock-on of E5) | pass (3/3) | unicode fallback under the ASCII source; scratch.txt empty again after setup |
| E7 | pass | pass (5/5) | unchanged |
| E8 | pass | pass (3/3) | unchanged |
| E9 | pass | pass (2/2) | unchanged |
| E10 | fail (2/3, two exact `绿色`) | pass (3/3) if the duplicate is the sidebar row in the two Finder windows, else clean refusal | frontmost-window rule on mirrored rows |

Predicted aggregate: **10/10 tasks, 36/36 steps**, 0 model calls, 0 replans,
0 stale clicks, 0 restore failures. Conservative floor: **9/10, 34/36** (E3
or E10 landing on the refusal branch). No step can pass without a witness; a
refusal is a clean failure. A `绿色` tie inside one window must still refuse
(no regression of the ambiguity rule), and a missing ASCII input source must
refuse before any key is sent.
