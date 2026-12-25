# cua_policy

Deterministic target selection for computer-use agents. Pure Python, stdlib
only: give it an instruction string and a tree of nodes (`role`, `label`,
`rect`, `path`, `state`) and it returns either the chosen node (id, rect, role,
label, reason) or a refusal that says why the tree does not decide.

On the frozen 36-step macOS snapshot (`results/policy-trees.json`) this package
reproduces the pruner arm exactly: **34/36 landed, 0 wrong, 2 refused** (the
two scroll steps below the visible fold), **0 model calls**, ~0.2 ms per
decision.

## Getting started (10 lines)

```python
from cua_policy import choose, Rect, TreeNode

nodes = [
    TreeNode("a", "button", "Approve", Rect(100, 300, 120, 40)),
    TreeNode("b", "button", "Reject",  Rect(260, 300, 120, 40)),
    TreeNode("c", "button", "Delete",  Rect(420, 300, 120, 40)),
]
decision = choose("Click the second button from the left.", nodes)
assert decision.ok
print(decision.node_id, decision.rect, decision.reason)   # b (260, 300, 120, 40) number 2 of 3 in reading order

refusal = choose("Click the button.", nodes)
assert refusal.refused
print(refusal.reason)   # 3 candidates and the instruction does not say which (...)
```

Run the tests:

```bash
python3 -m unittest discover -s cua_policy/tests -t .
```

## Public API

| Name | What it does |
| --- | --- |
| `choose(instruction, tree, *, adapter=None, model=None, min_confidence="certain", pointer=None, ...)` | One decision: deterministic pruner first, optional model fallback after a refusal. |
| `Policy(model=None, ...)` | Same, as a stateful object with `.choose(...)`, `.model_calls`, `.summary()`. |
| `Decision` | `status` (`"chosen"`/`"refused"`), `node_id`, `role`, `label`, `rect`, `path`, `reason`, `by` (`"deterministic"`/`"model"`/`"none"`), `confidence`, `ms`, `model_calls`, `p`, `notes`, `.ok`, `.refused`, `.as_dict()`. |
| `TreeNode(id, role, label, rect, path=(), state={})` | One element. `state` may hold `enabled`, `visible`, `actions`, and `color`/`fill`/`bg`. |
| `Rect(x, y, w, h)` / `Tree(nodes, window=None, screen=(1440, 900))` | Geometry types. Rect origin is top-left pixels, as both AX and UIA report. |
| `ModelChoice(node_id, p=None, reason="")` | What a fallback hook returns. |
| `MacAXAdapter` / `WindowsUiaAdapter` / `adapt(raw, platform="ax"|"uia")` | Pure-data adapters. |
| `explain(decision)` | One log line. |

### Deterministic path

`choose` runs the relational pruner over the tree: comparatives
(`smaller/larger`, `leftmost/rightmost`, `nearest to X`), superlatives
(`smallest`, `widest`, `longest label`), negation (`not the Save button`),
counting (`second from the left`, `last`), colours when the tree reports them
(`state["fill"]`), and semantic role + label matching. It refuses — never
guesses — on ties, ambiguous candidates, unverifiable exclusions, and
out-of-range ordinals.

`min_confidence="certain"` is the default: a result that depends on an
unverifiable assumption (e.g. colour absent from the tree, or area vs width
disagreeing on "smaller") is returned as a refusal. Pass
`min_confidence="assumed"` to accept it; `Decision.confidence` then says
`"assumed"` and `Decision.notes` says what was assumed.

### Optional model fallback

Pass `model=` (a callable or an object with `.decide`). It is called only when
the deterministic path refuses, with the pruner's scored shortlist (capped at
51 candidates). It may return:

- `ModelChoice(node_id, p=...)`, an `int` index or a node id string;
- `None` to decline;
- an object with `.index` (index into the shortlist) such as skydive's
  on-device `Decision`.

A fallback answer is accepted only if it names a node in the supplied tree;
otherwise `choose` refuses with `"not in the tree"`.

## Tree adapters (pure data; no COM, no PyObjC)

Adapters translate your host's accessibility dump into `TreeNode`s. Nothing
here touches an OS API.

### macOS AX (`MacAXAdapter`)

Each record is a dict of AX attributes, either flat (each with an optional
`path`) or nested with `children`.

| AX attribute | Mapping |
| --- | --- |
| `AXRole` | `role` via `AX_ROLES`: `AXButton`→`button`, `AXCheckBox`→`checkbox`, `AXRadioButton`→`radio`, `AXPopUpButton`→`popup`, `AXTextArea`→`editor`, `AXTextField`→`field`, `AXStaticText`→`text`, `AXMenuButton`→`menubutton`, `AXMenuItem`→`menuitem`, `AXImage`→`image`, `AXRow`→`row`, `AXCell`→`cell`, `AXSlider`→`slider`, `AXComboBox`→`combo`, `AXLink`→`link`, `AXWindow`→`window`; unknown `AXFoo` → `foo` |
| `AXTitle` / `AXDescription` / `AXValue` (str) | `label`, first non-empty; an unnamed `editor`/`field` gets the synthetic `"editable area"` / `"text field"` |
| `AXPosition` (`("point", x, y)`, `[x, y]`, or `{x, y}`) + `AXSize` (`("size", w, h)`, `[w, h]`, or `{w, h}`) | `rect`; zero/negative width or height drops the node |
| `AXEnabled`, `AXActions`, `AXVisible` | `state["enabled"]`, `state["actions"]`, `state["visible"]` |
| `children` or `path` | `path` (child indices from the window root) |

### Windows UIA (`WindowsUiaAdapter`)

Each record is a dict of UIA properties, either flat or nested with `children`.
This is what a UIA collector should emit; the adapter itself has no COM.

| UIA property | Mapping |
| --- | --- |
| `ControlType` (integer id or name such as `Button`, `UIA_ButtonControlTypeId`) | `role` via `UIA_ROLES`: 50000→`button`, 50002→`checkbox`, 50003→`combo`, 50004→`field`, 50005→`link`, 50006→`image`, 50007→`item`, 50011→`menuitem`, 50013→`radio`, 50015→`slider`, 50019→`tab`, 50020→`text`, 50024→`row`, 50029→`cell`, 50030→`editor`, 50031→`menubutton`, 50038→`separator`, 50033→`pane`, 50032→`window` |
| `Name` | `label`; if empty, `Value` for `text`/`field`/`editor`, then the synthetic label for unnamed editable roles, then `AutomationId` |
| `BoundingRectangle` ([left, top, right, bottom], `{left,top,right,bottom}`, or `{x,y,w,h}`) | `rect` as `x=left, y=top, w=right-left, h=bottom-top` |
| `IsEnabled`, `Patterns`, `IsOffscreen` | `state["enabled"]`, `state["actions"]`, `state["visible"]`; offscreen nodes are dropped unless `include_hidden=True` |
| `children` or `path` | `path` (child indices) |

## What a Windows CUA developer still has to write

Already in this package and unit-tested on plain data: UIA control-type →
role mapping, label fallback rules, bounding-rectangle conversion, offscreen
filtering, visible-window clipping, the deterministic pruner, and the fallback
hook.

The UIA-side glue that is **not** included (and was not written or run on
Windows):

1. **A tree collector.** Walk the target window with `IUIAutomation` /
   `TreeWalker.ControlViewWalker` (or the C# `System.Windows.Automation` /
   Python `comtypes` UIA client) and emit one dict per element with
   `ControlType` (id or name), `Name`, `BoundingRectangle`
   `{left, top, right, bottom}`, `IsEnabled`, `IsOffscreen`, `AutomationId`,
   `Value` (from `ValuePattern` when available), `Patterns` (list of available
   pattern names), and `path` (child-index tuple from the window root). Put the
   result in `children` order or pass the flat list.
2. **Window/display geometry.** Pass the target window rect
   (`x, y, w, h`) and screen size, either as `Tree(nodes, window=..., screen=...)`
   or `choose(..., window=..., screen=..., visible_only=True)`, to clip to what
   is on screen the way the macOS benchmark does.
3. **A fallback model, if you want one.** Wrap your on-device/HTTP model as a
   callable over `(instruction, candidates)` returning `ModelChoice`/index/
   `None`, or an object with `.decide`.
4. **An executor.** `cua_policy` only decides. Clicking the returned rect,
   invoking a UIA pattern, and verifying the result are the caller's job.

## Tests

- `test_core.py` — API, refusal semantics, confidence, fallback hook.
- `test_adapters.py` — AX and UIA mapping tables and data handling.
- `test_replay_36.py` — replays the frozen 36-step snapshot through the
  library directly and through the AX adapter: 34/36 landed, 0 wrong, the same
  two scroll refusals, 0 model calls; plus parity against `harness/prune.py`.

Fresh-checkout verification (from the repo root):

```bash
python3 -m unittest discover -s cua_policy/tests -t .
python3 -m unittest discover -s harness/tests -t .
```
