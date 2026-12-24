# Policy frontier fix: `te_smallest_button` (2026-12-24, basis `snapshot`)

Snapshot `2026-12-23T16:16:33Z`, pins `results/policy-pins.json`. Every number
below is `basis: snapshot` — the deciders ran against the same frozen trees;
nothing was sent and no window was read. The ms columns are the deciders' own
wall clock (the on-device model and the pruner), not a live task clock.

## What the step actually names

`Click the smallest button.` is pinned to `role=button, label="font size"`,
`(498, 83, 19, 13)`, area 247 px², path `(1,5,0)`. The pinned selector is
`role="button", order="area", index=0, require_unique=True` — the same rule
`harness/tests/test_pins.py` protects with `test_smallest_button_ignores_menubuttons`.

The rich.rtf toolbar holds three exact `button` nodes and two `menubutton`
nodes:

| node | role | box | area |
| --- | --- | --- | ---: |
| `document actions` | menubutton | 12×18 | 216 |
| `font size` | button | 19×13 | 247 |
| `text color` | button | 22×22 | 484 |
| `text background color` | button | 22×22 | 484 |
| `list style` | menubutton | 48×22 | 1056 |

## Root cause

`harness/prune.py::_role_ok` matched a role word as a *substring* of the tree's
role (`role in got or got in role`), so asking for `button` put both
`menubutton` rows into the pool. `document actions` (216 px²) is legitimately
smaller than `font size` (247 px²), so the pruner ordered it first; the
two-readings guard then downgraded the answer to `assumed` (19×13 is wider and
shorter than 12×18), and `pruner_pick` refused to commit. That refusal is the
one failure in every 8/9 cell: the step was **declined**, not mis-clicked.

## Fix

Role words now name a role, not a syllable: `_role_ok` normalises both sides
(strip, lowercase, drop spaces/hyphens/underscores and an `ax` prefix) and
requires equality. Space-normalising keeps `menu item` ≡ `menuitem`.
`harness/tests/test_prune.py::test_smallest_button_does_not_include_a_menubutton`
locks it in; the "refuse instead of guess" paths (area tie, two readings,
missing role) are unchanged.

After the fix the pool is the three exact buttons; `font size` is the unique
minimum, and the ambiguity guard is silent because every rival is larger in
both dimensions. The step now resolves `certain` in 0.1 ms with 0 model calls.

## Per-step re-run, before → after

### `ax-visible-model-first-ondevice` (the frontier cell) — 8/9 → 9/9

| step | before | ms | calls | after | ms | calls |
| --- | --- | ---: | ---: | --- | ---: | ---: |
| `te_focus` | landed | 216.7 | 1 | landed | 221.6 | 1 |
| `te_type` | landed | 133.4 | 1 | landed | 135.2 | 1 |
| `te_second_checkbox` | landed | 133.8 | 1 | landed | 133.6 | 1 |
| `te_leftmost_checkbox` | landed | 139.6 | 1 | landed | 137.7 | 1 |
| `te_smallest_button` | **declined** | 134.0 | 1 | **landed** | 133.3 | 1 |
| `finder_file` | landed | 418.8 | 1 | landed | 361.3 | 1 |
| `finder_back` | landed | 212.5 | 1 | landed | 214.9 | 1 |
| `finder_share` | landed | 210.2 | 1 | landed | 218.8 | 1 |
| `finder_listview` | landed | 209.6 | 1 | landed | 221.6 | 1 |
| **cell** | **8/9** | p50 209.6 | 1.00 | **9/9** | p50 214.9 | 1.00 |

The other eight steps chose the same pinned node in both runs; only ms moved
with the clock. The model is still asked first in this split (0 tokens, local),
and only `te_smallest_button` changes outcome.

### `ax-visible-rules-ondevice` (geometry only) — 2/9 → 3/9

| step | before | ms | calls | after | ms | calls |
| --- | --- | ---: | ---: | --- | ---: | ---: |
| `te_focus` | declined | 2.7 | 0 | declined | 2.7 | 0 |
| `te_type` | declined | 0.2 | 0 | declined | 0.2 | 0 |
| `te_second_checkbox` | landed | 0.2 | 0 | landed | 0.2 | 0 |
| `te_leftmost_checkbox` | landed | 0.2 | 0 | landed | 0.2 | 0 |
| `te_smallest_button` | **declined** | 0.1 | 0 | **landed** | 0.1 | 0 |
| `finder_file` | declined | 0.2 | 0 | declined | 0.2 | 0 |
| `finder_back` | declined | 0.2 | 0 | declined | 0.2 | 0 |
| `finder_share` | declined | 0.2 | 0 | declined | 0.2 | 0 |
| `finder_listview` | declined | 0.2 | 0 | declined | 0.2 | 0 |
| **cell** | **2/9** | p50 0.2 | 0.00 | **3/9** | p50 0.2 | 0.00 |

This is the zero-token proof for the step itself: 0.1 ms, 0 model calls, no
network. The five semantic steps still refuse, as they should.

### Other cells that were 8/9 (re-run after the fix only)

| cell | before | after |
| --- | ---: | ---: |
| `ax-visible-relevance-model-first-ondevice` | 8/9 | 9/9 |
| `ax-blocked-hybrid-ondevice` | 8/9 | 9/9 |
| `ax-blocked-model-first-ondevice` | 8/9 | 9/9 |
| `both-visible-model-first-ondevice` | 8/9 | 9/9 |
| `both-visible-relevance-model-first-ondevice` | 8/9 | 9/9 |
| `both-blocked-hybrid-ondevice` | 8/9 | 9/9 |
| `both-blocked-model-first-ondevice` | 8/9 | 9/9 |

`ax-visible-hybrid-ondevice` also gains the step (4/9 → 5/9, calls/step
0.78 → 0.67) because the pruner now resolves it before the model is asked; its
Finder failures are unchanged. Raw rows: `results/policy-frontier-fix-before.json`,
`results/policy-frontier-fix-after.json`, `results/policy-frontier-fix-after-other.json`.

`python3 -m unittest discover -s harness/tests -p 'test_*.py'`: 181 tests OK.

## Does it generalise?

The generalising part is role-token equality: every relational instruction that
names a role can now only see that role (`button` vs `menubutton`, `tab` vs
`table`, `item` vs `menuitem`, `field` vs `text field` was already normalised).
The size rule itself is not new: smallest = min area over the filtered pool, with
the existing two-readings guard and tie refusal.

What would break it:

- **Roles that are not exact tokens.** Web/Windows trees use `ControlType.Button`,
  `splitbutton`, `push button`, `toolbar item`, `toggle`; a literal equality
  misses them, and a substring match is what caused this bug. A per-platform
  role normaliser is the next dependency, not a bigger vocabulary in `ROLES`.
- **The intended control is not the role the human uses.** Here `document
  actions` really is a button the user calls a button; the pin's exact-role
  reading wins only because the label captured it. A task saying "the smallest
  button" on a screen whose only buttons are `menubutton`/`popup` would be
  declined instead of resolved.
- **Decorative/zero-meaning nodes in the same role.** An `image` or `text` icon
  inside the target button is often smaller than the button and shares no
  parent filter; if a role pool contains one, area picks the child.
- **Area is one reading of "smaller".** A 98×96 and a 150×50 control are
  genuinely ambiguous under width×height; the pruner says `assumed` and refuses,
  which is right but means "smallest" will decline on any layout whose two
  dimensions disagree.
- **Visibility/enabled state is not in the pool filter.** Off-screen, clipped
  or disabled controls with small AX frames would win; the `visible` scope
  clipped this snapshot, but the pruner itself only filters by role/label/colour.
- **Localisation.** The vocabulary is English word lists; the geometric core
  would survive a Chinese instruction only if the parser maps its role word to
  the same canonical token.
