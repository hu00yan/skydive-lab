# Cross-platform computer-use conclusions

Transferable findings from the frozen-snapshot CUA work on skydive-lab, written for a
macOS + Windows implementation. Every number was earned on one machine unless its
label says otherwise.

**Basis labels used throughout**

- **measured (snapshot)** — decision evaluated against frozen accessibility trees
  captured at one instant; nothing clicked or typed.
- **measured (live)** — action, read-back, or timing observed on the running Mac.
- **source-read** — taken from another project's source or docs, not run by us.
- **derived** — computed from measured per-step costs; not stop-watched.

Only the macOS surface has live numbers. The Windows driver's pure layer is
unit-tested headless against a fake backend, its COM client and capture do not exist,
and Linux has no implementation; nothing marked *assumed* below is a measurement.

## Conclusions

1. **The unit of truth is a pin, not a sentence.** A pin is
   `{role, label, tree path from window root, rect}` captured once from the live
   tree together with the mechanical rule that selected it, and re-verified against
   the fresh tree at run time. If the rule no longer points at the same node the
   step is excluded as `stale`, `ambiguous`, or `missing` — an excluded step is
   not a miss. **9/9 steps** survive this bar. The failure it prevents is concrete:
   "the smallest button" read strictly is a 19×13 `font size` button, read loosely
   (including menubuttons) it is a 12×18 `document actions` control; both readings
   are kept as tests. **Measured (live tree, build time).**

2. **Geometry before models.** A deterministic geometry pruner decides relational
   steps in **0.2 ms** with zero model calls and returns nothing (a refusal) for
   semantic ones. The on-device policy decides in **209 ms p50**, zero tokens, $0.
   A free text-only model takes **~0.75–1.24 s** and about **$0.00018–0.00031 per
   step** at list price. The cheapest configuration that lands the script is
   clipped tree + pruner for geometry + on-device model for semantics: **8/9 at
   209–221 ms**, $0. **Measured (snapshot).**

3. **Clip candidates to the visible rect; do not re-rank them.** Restricting the
   candidate window to nodes whose centres fall inside both the target window and
   the display turns **4/9 into 8/9** on-device (best cell 209 ms) and **5/9 into
   9/9** with the free text model (3/3 runs). The whole target window fits the
   51-slot alphabet once clipped (22 nodes in TextEdit, 48 in Finder); tree order
   had put the toolbar at slot 60+. Re-ranking by the pruner's word-overlap score
   was *negative* value (**4/9** — it evicts the real target), and block-scoring
   the whole window reached the same 8/9 at **+18–21% per-task cost** while
   breaking a model that emits prose (9/9 → 5/9). **Measured (snapshot).**

4. **Observation, not decision, is the budget.** One Finder tree read is
   **0.9–1.9 s** live, **885 ms p50** in a poll loop whose 400 ms target became an
   effective **953 ms period**; the corresponding decision is 209 ms and the
   pruner 0.2 ms. An attribute read-back is **1–5 ms**. A per-step observe loop
   therefore spends ~10× more time reading than deciding. **Measured (live partial
   session; read costs measured, per-task ledgers derived).**

5. **Verify after acting by reading platform state back.** A receipt says what the
   driver sent, not what landed. Read the value, focus, or selection out of the
   accessibility tree after each action; a step succeeds only when that check
   passes. Focus and typed-text verification ran **live** on macOS (read back
   `skydive-lab`, focus verdict true); attribute checks cost 1–5 ms
   (**derived**). loomhand does the same for grounded clicks with crop/zoom/full
   probability thresholds 0.9/0.65/0.95 (**source-read**); Agent S has no verifier
   at all (**source-read**). The six live acting arms that would score task
   completion were frozen but not run (locked console). **Measured (live macOS
   verbs) / derived (loop).**

6. **Amortise observation: plan once, replan on failure.** Observe each surface
   once (two reads for a nine-step two-surface task), plan over the pinned tree,
   then confirm each transition with a cheap attribute check; only a failed check
   triggers re-observation and re-decision for that one step. From measured read
   and decision costs, a reactive nine-step task is **~12.7 s** and plan-once
   **~4.3 s** (**derived**); on the frozen snapshot the decisions and call count
   are identical while derived task time drops **7561 → 3201 ms**, with
   plan-once-replan at **4039 ms and +0.5 calls** (**measured (snapshot)** for
   decisions, **derived** for time). Agent S built a DAG planner in S1 and deleted
   it in S3 for latency (**source-read**): a pin already carries the dependency.
   **Measured (snapshot) / derived.**

7. **Refuse rather than guess.** The pruner declines semantic instructions and
   lands only the geometry it can prove (**2/9** acting alone); the on-device model
   answers `none` rather than inventing a coordinate; pin rules return
   `tie`/`ambiguous`/`stale`/`missing` instead of picking arbitrarily.
   Refusals are the correct output, and forcing a non-scoring model into a scoring
   shape (block margins) cost **4 of 9 steps**. **Measured (snapshot).**

8. **Relational tasks need geometry.** "leftmost", "second from the left",
   "smallest" are sorted predicates over rectangles, not properties of a label.
   Sorting candidates by x/area settles both checkbox steps in **0.2 ms** with zero
   calls; the size-relational smallest-button step is the one step every 8/9 cell
   and the loomhand replay miss, because neither a label-only model prompt nor a
   grounder carries coordinates or sizes. Under the loose reading of "button" the
   same cell is 9/9. **Measured (snapshot); loomhand replay measured with
   substituted models.**

9. **What the two baselines showed.**
   - **Agent S (source-read, not measured head-to-head).** A flat loop: the DAG
     belongs to legacy S1, and current S3 says it "uses no hierarchy for less
     inference time". A second model grounds each free-text element description
     into a coordinate on a 0–1000 grid (first two integers in the reply); no
     structured tree, no rects, no verifier. **2–3 planner + 1 grounder calls per
     step**, **4.8k–13k tokens**, **31–309 s/step** on the free tier; list price
     ~**$0.0006–0.0013/step** (derived). Their planned task on our nine pins was
     never run (permissions and a locked console), so their score column has no
     measured value.
   - **loomhand (measured replay, models substituted).** AX snapshot with
     role/name/bounds/states, tree resolution before any model, four model roles
     (decide, verify, ground, ask), and action-level verification after grounded
     clicks. On the same nine pins: **6/9** at **mean 7.3 s/step** (p50 7.4 s),
     **1.3 model calls/step**, **1,477 in / 131 out tokens**, $0 free tier. Their
     tree resolver was **6/6** where a candidate reached it; misses were the
     smallest button, an image excluded from the click pool, and a 5 s latency cap.
     Their paid slots ran on a free Gemini model, which is labelled.
   - **Ours on the same pins:** **8–9/9** at **209 ms** on-device, $0 and zero
     tokens. The gap is structured perception plus clipping, not a larger model.

## Mapping the same concepts across platforms

Status: **verified** means run on a real host by us; **headless** means the pure
logic is unit-tested against a fake backend but no OS client exists; **assumed**
means read from documentation or source only, never run.

| Concern | macOS AX | Windows UIA | Linux AT-SPI | Status |
| --- | --- | --- | --- | --- |
| Tree source | `AXUIElementCreateApplication(pid)` → `kAXWindowsAttribute` → `kAXChildrenAttribute` walk | `IUIAutomation::GetRootElement` / `ElementFromHandle`, `get_ControlViewWalker` → `GetFirstChild` / `GetNextSibling` | `org.a11y.atspi.Accessible` over D-Bus: registry `GetDesktopList`, `GetChildren` / `GetChildAtIndex`; `Cache` for bulk reads | macOS verified; Windows & Linux assumed |
| Node identity | `AXUIElement` handle + path of child indices from window root | `IUIAutomationElement` + walker path; `AutomationId` is a programmer name, not a drawn label | `AtspiAccessible` + child-index path | macOS verified; Windows headless (roles/labels/flattening); Linux assumed |
| Rects | `AXPosition` + `AXSize` in screen **points**; multiply by display scale (2.0 on Retina) for pixels | `CurrentBoundingRectangle` in **physical pixels** for a DPI-aware process; `scale = 1.0` | `Component.GetExtents(coord_type)` screen coordinates; scaling depends on X11/Wayland and output | macOS verified; Windows headless; Linux assumed |
| Roles | `AXRole` normalised to canonical strings (`button`, `menubutton`, `checkbox`, `editor`, …) | `CurrentControlType` (`UIA_*ControlTypeId`) mapped to the same strings | `Accessible.Role` / `GetRoleName` mapped to the same strings | macOS verified; Windows headless; Linux assumed |
| States and read-back | `AXValue`, `AXFocused`, `AXSelected`, `AXEnabled` via attribute copy | `ValuePattern.Value`, `TextPattern`, `CurrentHasKeyboardFocus`, `CurrentIsEnabled`, `TogglePattern` | `GetState` state-set (`FOCUSED`, `CHECKED`, `SELECTED`), `Text.GetText` | macOS verified; Windows headless; Linux assumed |
| Call that returns the tree | `AXUIElementCopyAttributeValue` on `AXChildren` recursively | `Current*` getters + `GetCurrentPattern` per element; event handlers via `AddAutomationEventHandler` / property-changed | `GetChildren` / `GetChildAtIndex` and `Name`/`Role` properties | macOS verified; Windows & Linux assumed |
| Call that acts without a pointer | `AXUIElementPerformAction(el, kAXPressAction)`; focus via `AXUIElementSetAttributeValue(kAXFocusedAttribute, true)` | `InvokePattern.Invoke()`, then `SelectionItem`, `Toggle`, `ExpandCollapse`; `SetFocus()` | `Action.DoAction(index)`; `Component.GrabFocus()` | macOS verified; Windows headless; Linux assumed |
| Pointer / keyboard input | `CGEventCreateMouseEvent` / `CGEventCreateKeyboardEvent` + `CGEventPost` | `SendInput` (physical pixels, real scan codes / unicode) | XTest / compositor input injection; Wayland generally blocks it | macOS verified (click, type, key); Windows headless gate; Linux assumed |
| Verify after acting | re-read `AXValue` / `AXFocusedUIElement`; compare with the element handle | re-read `ValuePattern.Value` / `TextPattern` / `CurrentHasKeyboardFocus` | `Text.GetText` / `GetState` | macOS verified live; Windows headless; Linux assumed |
| Permission / gate | TCC per-process grants: Accessibility + Screen Recording; child inherits responsible parent | UIPI integrity level: a non-elevated process cannot inject into elevated windows; UAC secure desktop | AT-SPI accessibility bus must be enabled; locked/IPC boundaries differ | macOS verified; Windows & Linux assumed |
| Change notification | `AXObserver` + `AXObserverAddNotification`; callback landed **0.2 ms** after the action returned | UIA event handlers (`AddAutomationEventHandler` et al.) | AT-SPI `PropertyChange` / `StateChanged` signals | macOS measured (partial); Windows & Linux assumed |

## What does not transfer

- **The coordinate scale.** macOS mixes points and pixels (scale 2.0 on Retina);
  Windows UIA rectangles and `SendInput` are both physical pixels, so `scale` is
  1.0. Multi-monitor mixed-DPI and negative-origin displays still need a real
  per-display transform on both; do not copy the macOS /2 path.
- **Role names are not a shared vocabulary.** The entire smallest-button failure
  came from `menubutton` vs `button` on macOS. Windows separates `Button`,
  `SplitButton`, `Hyperlink`; AT-SPI has its own role table. Pin the normalised
  role and keep a per-platform test for any rule that says "the smallest".
- **The label is not stable after you type.** On macOS a text area's accessibility
  label becomes the typed text, so re-resolving "the editable area" after a
  successful type finds nothing. On Windows `AutomationId` is a developer name,
  not the visible caption. Keep the element handle you acted on for read-back.
- **The permission model is different in kind.** macOS grants two per-process
  toggles (Accessibility, Screen Recording) and a locked console hides every
  window from AX. Windows' equivalent wall is UIPI/UAC integrity: elevated windows
  reject input from a normal-integrity process. Linux needs the accessibility bus
  enabled and Wayland blocks synthetic input outright. A gate tuned to "unlocked
  and idle" needs a Windows-specific integrity check.
- **Tree-read latency is not a constant.** 0.9–1.9 s for a Finder read is a macOS
  cross-process AX cost. Windows UIA also marshals across processes and can be
  slow, but that magnitude has not been measured there; measure the target app on
  the target host before budgeting observation.
- **Capture failures look like model failures.** A window that was not actually
  raised came back as a 156 px thumbnail on macOS; vision scored 0/9 on a broken
  image. Capturing a background window (PrintWindow/BitBlt on Windows, portals or
  X11 on Linux) has different rules; always assert frame size and scale before
  trusting a vision result.
- **Notifications differ in delivery and coalescing.** The 0.2 ms AX callback is a
  macOS figure; UIA event handlers and AT-SPI signals can coalesce, miss, or be
  unsupported per app. Keep polling as a fallback and verify the event actually
  arrived.
- **Clipping needs the platform's display geometry.** "Centre inside the window
  and the display" assumes the local coordinate origin; Windows virtual-desktop
  coordinates go negative on left/top monitors, and Linux multi-head setups differ.
- **The refusal surfaces are ours, not the platform's.** `none`, `stale`,
  `ambiguous`, and `tie` are harness contracts. Port them as policies; the OS
  will happily return a wrong node or an empty tree instead.
