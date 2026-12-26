# Memory lane pre-registration — pinned replay, session summary, prefix (2026-12-26)

Written before any code change. Scope: `harness/skyfall_agent.py` memory paths and
tests. Lane 1's `harness/skyfall_memory.py` is used as given (never edited).

## Baseline (measured, existing runs)

`results/skyfall-live-eval/runs/E2.json` (fresh) and `E2r.json` (flow hit) each show
**4 tree reads** for 3 steps: 2 targeted steps, each doing `observe` before + `verify`
re-read after. E2r took 4.74 s vs E2 4.45 s (no faster), `plan_source=memory`,
`reused=true`. No pins were stored, no session summary was written, and no memory
prefix reached the planner.

## What changes

1. **Pins are learned and reused.** Every verified targeted step stores a pin
   (`app`, window key, `role`, `label`, `path`, `rect`) through lane 1's
   `remember_pin`. On a replay (flow hit), a targeted step resolves its element from
   the pin in a fresh tree instead of running the policy (`by="pin"`); if the pin is
   absent or the action does not verify, the step falls back to the normal loop. The
   verify re-read of a verified pinned step is carried as the next pinned step's
   snapshot if it is under 2.0 s old, so a replay of N targeted steps does N+1 reads
   instead of 2N.
2. **Session summary per run (3–5 lines).** `remember_summary` gets one 4-line entry
   per run: task, outcome (status/plan source/steps/reads/replans/calls), memory
   (pins reused/learned, flow id reused/recorded), and next-step hint.
3. **Memory prefix injected.** At run start the agent reads `memory_prefix` from
   lane 1 and stores it on `AgentResult.memory_prefix`; `ModelPlanner` puts it in the
   planning prompt. Template/script planning logs it but needs no prompt.
4. **Reads are counted** on every `observe` call and reported as `AgentResult.reads`.

## Pre-registered expectations

Offline (deterministic fake Finder/TextEdit, same 3-step task: `open Finder` +
`click 下载`; synthetic 150 ms per-read cost only for latency comparison):

| arm | planner calls | verified steps | reads | pins reused | plan_source |
| --- | --- | --- | --- | --- | --- |
| fresh | 1 | 3/3 | 4 | 0 | template/script |
| replay | 0 | 3/3 | 3 | 2 | memory |

- Replay must not call the planner (`ExplodingPlanner` passes).
- Replay latency must drop by about one read cost vs fresh (>= 100 ms at 150 ms/read),
  and never increase.
- Pin miss (stale pin) falls back to the loop and still completes; a stale layout does
  not silently click (wrong label/role -> no pin match -> normal policy/refusal).

Cross-session (two separate `python -m harness.skyfall_agent` processes, one
`SKYDIVE_MEMORY_DB` file, DemoDevice):

- Process 1: status done, `recorded=true`, `plan_source` not memory.
- Process 2: `reused=true`, `plan_source=memory`, `memory_prefix` non-empty and
  contains `## Recent sessions` plus the process-1 task line; `summary_id` differs
  from process 1; memory now has 2 summaries, 1 flow, >= 1 pin.

Live expectation (for the Captain's queued pass, not run by this lane): on a pass
where E2 precedes E2r, E2 has 4 reads and E2r has 3 reads with 2 pinned steps; no
re-planning on E2r. If the live pin misses and falls back, E2r reads return to 4 and
that is reported as measured, not re-run.
