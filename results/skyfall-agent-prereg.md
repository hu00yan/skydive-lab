# Skyfall agent — pre-registration (2026-12-25)

Written before any live run. Offline results in this file were measured on the
synthetic Finder/TextEdit device (no screen access); the live predictions below
are frozen and will not be edited after the first live attempt.

## What is built

`harness/skyfall_agent.py`: instruction -> small plan (templates first, model
only when no template fits) -> per step, `cua_policy` decides the target and
`SkyfallLoop` runs observe -> decide -> barge-in gate -> act -> re-read verify
-> on failure, replan (planner repair or a stale-flow fallback) -> on success,
record the verified flow in lane 1's memory layer (`harness.skyfall_memory`,
used as given: `save_flow(name, states=, transitions=)`, recalled with
`recall_flow(name=...)`; an N-step plan is stored as the state chain
`s0 -> s1 -> ... -> sN` with each transition's `action` holding the plan step).
No lane 1 file was edited; `--flows PATH` selects a JSONL file instead, and
`--flows none` disables the flow library.

CLI offline (fake event stream, synthetic Finder/TextEdit):

    python -m harness.skyfall_agent "打开 Finder 的下载文件夹"
    python -m harness.skyfall_agent "在 TextEdit 新建文稿并输入 hello"
    python -m harness.skyfall_agent "打开 Finder 的下载文件夹" --json --flows /tmp/flows.jsonl

## Offline measurements (measured)

- `harness/tests/test_skyfall_agent.py`: **35/35** green (3 use the real
  `harness.skyfall_memory.Memory` on a temp sqlite file); full harness suite
  **303/303** green, `cua_policy/tests` **31/31** green.
- CLI offline on `打开 Finder 的下载文件夹`: done 2/2 steps, 0 model calls,
  0 replans, 0 tokens, ~5 ms wall. Step 1 `open Finder` (direct, frontmost
  verified); step 2 `click 下载` decided by the deterministic policy at
  0 model calls, verified by the window title re-read. The flow is recorded
  into the memory layer; a second run plans from memory (`plan_source=memory`,
  no new record).
- CLI offline on `在 TextEdit 新建文稿并输入 hello`: done 4/4 (open, click
  `新建文稿`, focus `editable area`, type `hello` read back from the editor).
- Policy refusal (sidebar without the folder) issues **no click** and records
  **no flow** (status failed). A click whose re-read tree is unchanged is
  unverified and not recorded. A barge-in event during observe cancels the
  first attempt and the step verifies exactly once.

## Live protocol (not run yet — console may lock)

    python -m harness.skyfall_agent "打开 Finder 的下载文件夹" --live --min-idle 0

The CLI takes `~/.capy/locks/screen.lock` itself with `fcntl.flock`
(`--lock-timeout 600`), refuses while `CGSSessionScreenIsLocked`, and holds
the foreground through `MacDriver.foreground(budget=60)` so the previous app
is restored on exit. Do **not** wrap it in an outer `flock` (the module's own
lock would wait on the outer one).

One pass, then stop (per the live-experiment rule):

1. **L1**: first run (no `skyfall:…` flow for the instruction in the memory
   layer yet).
2. **L2**: the identical command again immediately after L1.

## Live predictions (pre-registered)

| id | prediction | falsifier |
| --- | --- | --- |
| P1 | L1 ends `status: done`, 2/2 steps verified, 0 model calls, 0 tokens, 0 replans | any failed step, or a model call |
| P2 | L1 step 2 (`click 下载`) is decided deterministically (`by: pruner`) in ≤ 5 ms (cua_policy pruner if the tree is English, unique-label fallback if it is Chinese) | `by: none`, or decide > 5 ms |
| P3 | L1 wall ≤ 6 s (Finder tree read 0.9–1.9 s × 2 steps + activate wait) | wall > 6 s |
| P4 | L1 records one flow; L2 hits it (`plan_source: memory`, `reused: true`), re-verifies 2/2, and adds no second flow | L2 replans, fails, or the flow count grows |
| P5 | Click verification comes from a fresh tree re-read (`tree re-read: …` or `expected state present: …` on a `window`/`heading`/`title` element), not from the act receipt | verify reason is a bare receipt |

## Expected failure surface (what each falsifier means)

- **F1** — both `下载` and `Downloads` are refused (`no element matches` / `does not say which`):
  the Finder AX tree read through `driver.elements(depth=6, limit=400)` does
  not expose the sidebar rows (collapsed sidebar, localized label not in the
  pair, or row label empty). The policy refused instead of guessing; no click
  was issued. Fix is the tree read, not the policy.
- **F2** — step 0 (`open Finder`) fails "not frontmost": `open -a Finder` did
  not raise Finder within 3 s, or `frontmost` reports a name outside
  `Finder`/`访达` (already accepted as alias). If so, L1 stops with no click.
- **F3** — step 1 fails with `tree re-read unchanged`: the sidebar click did
  not change the flattened tree and the window title does not contain the
  folder name (e.g. selection state is not captured by `flatten`). No flow is
  recorded; the tree shape is the gap.
- **F4** — the click lands elsewhere (coordinate offset): the tree re-read
  will show a different change and the flow would record the wrong target;
  the recorded `steps[1].target` (role/label/rect) plus the pre-click tree is
  the evidence to check before anything else is attempted.

Not measured today: any live step, real Finder tree shape, real click
latency, or flow reuse on the real machine.
