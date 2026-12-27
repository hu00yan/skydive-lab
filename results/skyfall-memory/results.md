# Memory lane results — pinned replay, session summary, prefix (measured 2026-12-26)

Pre-registration: `results/skyfall-memory/prereg.md` (written before coding).
Raw numbers: `results/skyfall-memory/measure.json` (`python3 results/skyfall-memory/measure_memory.py`).

## Offline replay vs fresh (same 3-step task, deterministic fake Finder, 0.15 s per read)

| arm | planner calls | steps verified | reads | pins reused | pinned steps | wall ms |
| --- | --- | --- | --- | --- | --- | --- |
| fresh | 1 | 3/3 | 4 | 0 | — | 989.7 |
| replay | 0 | 3/3 | 3 | 2 | 2 (`by=pin`) | 804.8 |

- Replay skips planning entirely (planner raises if called; 0 calls) and resolves both
  clicks from pins stored by the fresh run (`plan_source=memory`, `reused=true`).
- Reads drop 4 → 3 (-25%): the fresh arm does `observe` + verify re-read for each of
  the two clicks; the replay arm carries the verify re-read of click 1 as click 2's
  snapshot (accepted only if under 2.0 s old), so it reads once for click 1 (observe
  before + verify after) and once for click 2 (verify after only). Wall time fell
  184.9 ms ≈ one read + skipped policy on the same run.
- A pin that misses (decoy pin with the right label but wrong role, or an ambiguous
  label with no path/rect match) is never clicked: the step falls back to the normal
  loop and still completes (`test_stale_pin_falls_back_to_the_loop_and_still_completes`,
  `test_ambiguous_pin_is_not_clicked`).

## Cross-session (two separate `python -m harness.skyfall_agent --json` processes, one sqlite DB)

| run | reused | plan_source | reads | pins reused | summary id |
| --- | --- | --- | --- | --- | --- |
| process 1 | false (recorded) | template:finder-folder | 2 | 0 | `run-20261226T004908-b785ca` |
| process 2 | true | memory | 2 | 1 | `run-20261226T004908-d8a12c` |

Process 2's `memory_prefix` (369 chars, within the 320-token budget) contained:
`# Skydive memory` / `## Recent sessions` with process 1's task line / `## Pins` /
`## Flows`. Store after two runs: 2 summaries (4 lines each, within the 3–5 bound),
1 flow, 1 pin. The same check passes in the unit suite
(`test_cross_session_new_process_sees_previous_summary`), and the model planner test
confirms the prefix text reaches the planning prompt
(`test_memory_prefix_reaches_the_model_prompt`).

## What changed (`harness/skyfall_agent.py`, lane-1 `skyfall_memory.py` untouched)

- `SkyfallMemoryLibrary` wraps lane 1's `memory_prefix`, `pins`, `remember_pin`,
  `remember_summary`; all are optional capability calls, so a plain flow library
  (JSONL or a fake with only lookup/record) still works without them.
- Pins are learned on every verified targeted step (app, window key from the device's
  window binding or `*`, role, label, path, rect). On a flow hit, a targeted step
  first tries the pin: matches role+label in the observed tree (unique or
  identity-matched by path/rect), acts without the policy, verifies with the same
  `_verify_for` check, and falls back to the loop on any miss.
- Every run writes one 4-line session summary (task / outcome+reads / memory / next
  hint) to lane 1's summaries.
- At run start `memory_prefix` is read from lane 1, stored on
  `AgentResult.memory_prefix`, logged, and passed to planners (`prefix=` kwarg,
  TypeErrors from custom planners fall back to `plan(instruction)`); `ModelPlanner`
  puts it in the plan prompt.
- `AgentResult` reports `reads`, `pins_reused`, `pins_learned`, `summary_id`,
  `memory_prefix`; flow `by` counts include `pin`.

## Pre-registration vs measured

Offline table: predicted fresh 4 reads / replay 3 reads / pins reused 2 / planner 0 —
matched exactly. Cross-session: predicted process 2 reused, prefix present — matched.
Live (E2 4 reads → E2r 3 reads) was NOT run by this lane; the queued live pass will
report the fields automatically.

## Test suites

harness 371/371 OK (6 new tests in `harness/tests/test_skyfall_agent.py`), pipeline
`tests` 17/17 OK, `cua_policy` 38/38 OK.

## Memory-layer upgrade (2026-12-27): task working memory, prefs, query retrieval, revision/TTL

`harness/skyfall_memory.py` now also holds `prefs` (scope global/app -> key -> value, injected
whole ahead of every other section) and `task_state` + `task_items` (goal, rules, plan revision,
committed step, next hint, status; per-session notes capped at 64). Every write bumps a store
revision and accepts `base_revision` (stale base raises `RevisionConflict`). Pins carry
`verified_at` and `fails`: `lookup_pin`/`pins` accept `max_age` (agent uses 7 days) and two
consecutive misses tombstone a pin or flow until it is verified again. `memory_prefix(query=...,
session_id=...)` ranks pins, flows and summaries by query-token overlap and packs whole lines
only (never clips a line). `SkyfallAgent` writes task state on plan, on every verified step and
on every replan, records pin misses, and passes the instruction as the prefix query.

Replay after the change (same script, `measure.json`): fresh 4 reads / 1 planner call, replay
3 reads / 0 planner calls, 2 pins reused (2/2 targeted steps = 100% pin hit); cross-session
process 2 reused=true, reads 2, pins_reused 1 (1/1 targeted step). Store after the offline run:
2 summaries, 2 pins, 1 flow, 2 task_state. Harness suite 522/522 OK (20 new tests in
`harness/tests/test_skyfall_memory.py`, 1 in `harness/tests/test_skyfall_agent.py`).
