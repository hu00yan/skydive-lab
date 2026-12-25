# Wave 5 pre-registration — offline fixes for the four wave-4 gaps

Written before any live re-run. The wave-4 snapshot is unchanged
(`results/skyfall-live-eval/tasks.json`, 10 tasks, 36 steps, 34/36 snapshot
landed, 0 wrong).

## What changed (offline)

1. Finder file icons: `cua_policy._pruner` treats `image` elements that allow
   `AXOpen`/`AXPress` as actionable, so a plain label query (`alpha.txt`,
   `gamma.txt`, `绿色`) can resolve them; ambiguous labels still refuse. The
   Element adapter now forwards `actions` to cua_policy.
2. Typing verification: macOS read-back falls back from `AXValue` to the
   control's subtree text / the system-wide focused control, and the agent
   independently diffs tree text before/after typing. A type step with no
   witness refuses instead of claiming success.
3. Checkbox steps verify on the checkbox's `AXValue` flipping (0 <-> 1) or the
   re-read digest; on any failed step that left a sheet/dialog/extra window
   open, the agent sends `escape` before failing/replanning.
4. Ambiguous `editable area`: prefer the focused editor, else the one in the
   frontmost window, else the largest; still tied -> refuse.

## Pre-registered expectations for a re-run of the 10 tasks

| id | wave 4 | expected wave 5 | reason |
| --- | --- | --- | --- |
| E1 | pass | pass | unchanged |
| E2 | pass | pass | unchanged |
| E2r | pass (memory) | pass (memory) | unchanged |
| E3 | fail (2/4) | pass (4/4) if Finder's rename field exposes its text in the tree, else fail cleanly at the type step | typing now verified by tree text diff; refuses without a witness |
| E4 | fail (2/5) | pass (5/5) | Show item info verifies on value flip; panel closed by cmd+j |
| E5 | fail (2/3) | pass (3/3) | typing read back via subtree/focused AX text or tree diff |
| E6 | fail (1/3) | pass (3/3) | editable area disambiguated (focused / frontmost / largest) |
| E7 | fail (1/5) | pass (5/5) | alpha.txt image resolves; no leftover panel |
| E8 | fail (1/3) | pass (3/3) | gamma.txt image resolves; no leftover panel |
| E9 | pass | pass | unchanged |
| E10 | fail (2/3) | pass (3/3) if `绿色` is an actionable row/menu item in the new Finder window, else clean refusal | CJK label + icon pool + no leftover panel |

Predicted aggregate if the four gaps were the only causes: **10/10 tasks
(100%), 36/36 steps**, 0 wrong clicks, 0 model calls. Conservative floor:
9/10 (E3 or E10 refusing a target that is not in the tree). No step can pass
without a witness: a refusal is a clean failure, never a silent success.
