# Clipped-target scroll into view — E10 as originally written (2026-12-28)

`tasks-e10-only.json` (E10 straight from `tasks36.json`: open Finder, `cmd+n`, click `绿色`).

| replay | result | steps | p50 step | wall |
| --- | --- | --- | --- | --- |
| 1 | done | 3/3 | 739.8 ms | 6.85 s |
| 2 | done | 3/3 | 742.3 ms | 6.87 s |
| 3 | done | 3/3 | 718.6 ms | 6.99 s |

3/3, 0 model calls. Step 2 verifies as `tree re-read: tree changed, text:'绿色' still
present (confidence 0.50) (scrolled into view)`.

## What was missing

The `绿色` tags row sits at y≈864 while the new Finder window ends at y≈661, so the
screen-clipped tree (the cheap read the policy sees) does not contain it and the step
failed honestly. The harness now looks for a name it could not resolve in the unclipped
tree, and if the row exists, scrolls the hosting window until the clipped read shows it
(`DriverDevice.scroll_into_view`: AXScrollToVisible when the element exposes it, else a
wheel scroll at the window's bottom edge in the row's own column), re-reads and retries
the step once. Unit test: `test_a_row_below_the_fold_is_scrolled_into_view_then_clicked`.
