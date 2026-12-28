# Failure recovery: undo, then retry by an alternative

A step that fails verification used to hand the whole problem to the planner (a replan)
or end the run. Most failures are simpler than that: the action went somewhere useless
and left the screen dirty, or the action was delivered the wrong way and the same intent
has another route in.

`harness/skyfall_recover.py` holds the class table; `SkyfallAgent._recover` runs it on a
failed step, before the cleanup/replan path.

## Detection

The verifiers already decide *whether* a step landed (`tree_verify`, the target-tied
verification, checkbox/radio value flips, typed read-back, key settle). Recovery is
driven by the failure outcome they return: the step action plus the reason text
(`tree re-read unchanged`, `still present`, `no element matches`, `read back '...'`,
`tree unchanged after key`).

## Undo, per action class

| step | undo | why |
| --- | --- | --- |
| `click` / `press` | `escape` | a click that opened a sheet, panel or popover leaves it open; Escape closes it. Never sent when the tree is a permission card (`_is_permission_card`) — that card is the task's own target |
| `type` | clear the field (`cmd+a`, `delete`) when the reason says text was read back | a half-typed value would be typed over by the retry |
| `key` | `escape`; `cmd+z` first when the key was an editing key (Return / delete / paste) | a failed commit can have left an edit behind |
| `focus`, `scroll`, `open` | nothing | no state to roll back |

## Alternatives, in order

| alternative | what it does |
| --- | --- |
| `axpress` | act on the element through AXPress instead of the pointer |
| `menu` | press the same name from the menu bar (`_menu_click`) |
| `scroll` | find the target in the unclipped tree, scroll it into view, then act (`_scroll_and_retry`) |
| `refocus` | focus the field again, then retry the step |
| `retype` / `reopen` | retry the very same step (and re-activate the app for `open`) |

The plan per class (`plan_for`):

* `click` → click alternatives `axpress` (+ `scroll`, `menu` when the name was not in the tree)
* `press` → `menu`, `scroll`
* `type` → `refocus`, `retype`
* `key` → `menu`, `retype`
* `focus` → `axpress`, `retype`
* `scroll` → `retype`
* `open` → `reopen`

## When it gives up

Every alternative is tried once. When the list is exhausted the run continues exactly as
before — `_cleanup_after_failure`, then a planner replan, then a failed step — with one
extra log line, `recovery: undo escape: closed a stray panel; alternative axpress failed;
...`, so the failure says what was tried. One recovery pass per failed step, no retry
loops.

## Tests

`harness/tests/test_skyfall_agent.py`:

* `test_recovery_plan_is_per_action_class` — the class table itself
* `test_a_click_that_does_nothing_is_recovered_by_axpress` — a dead pointer click on a
  button that AXPress can press verifies with `[recovered: axpress]`
* `test_recovery_gives_up_and_the_step_still_fails` — nothing works: the step still fails
  and the log carries the `recovery:` line

## Measured

* 10-task slice (`results/skyfall-live-eval/tasks.json`): 11/11 done, no regression
  (`runs-slice10-recover`, p50 step 541–2465 ms), including E10 as written (the `绿色` tag
  row below the fold, recovered by the scroll alternative).
* macbench known-failing classes: see the replay results in
  `results/macbench-recover-check.json`.
