# Pre-registration: skydive agent on the public macbench suite (first slice)

Written 2026-12-27 before any live task was run.

## Benchmark and source

- macbench, LocalKinAI (https://github.com/LocalKinAI/macbench), MIT licence, checked out at
  `~/.capy/work/bench/macbench`. 379 tasks in `tasks/`, each with `task.json` (prompt, timeout),
  `setup.sh` (plants fixtures under `~/Desktop/kinbench`) and `eval.sh` (exit 0 = pass).
- Published reference numbers (README, v0.2): kinclaw + kinthink + cerebellum + Kimi-K2.6
  **182/379 = 48.0% STRICT**; kinclaw LLM-only v0.1 **112/369 = 30.4%**; reference verifier
  ceiling 156/185 = 84.3% (not an agent).

## Slice (15 tasks, frozen)

Finder 10: 001, 006, 005, 007, 008, 062, 075 (T1/T2) and 081, 082, 083 (T3).
Terminal 5: 024 (T1), 025, 026, 043 (T2), 295 (T3).

Chosen because they are fully sandboxed under `~/Desktop/kinbench` (nothing touches the owner's
personal Notes/Mail/Calendar/Reminders/Music/Photos, no System Settings, no Safari state) and
the apps they need (Finder, Terminal) exist on this Mac. Sources: `results/macbench.slice.json`.

## Agent under test

`python3 -m harness.skyfall_agent <prompt> --live --min-idle 0 --json --flows none
 --planner-model opencode-zen-free/deepseek-v4.1-flash-free --max-replans 2`.
Template planner first, then the free Magpie text model via `ModelPlanner` (names only, never
coordinates); AX-tree policy decides the target; no flow memory across tasks (`--flows none`).
The prompts are passed as published (they contain the benchmark's "Fast path: cerebellum ..."
hint text, which names a competitor CLI this agent does not have).

## Grading and gate

- A task passes iff `eval.sh` exits 0 after setup -> agent -> eval, as in the official runner.
- One pass only; no retries; a failed or timed-out task is recorded as measured.
- Timeout per task: 150 s agent / 60 s eval; screen held under a capyres `screen` lease per task
  (`--owner-away` only while the owner has handed the Mac over; otherwise the run pauses).

## Report

Score = passed / ran (slice rate) and passed / 379 (STRICT rate). Compare against the
published kinclaw numbers above and report every failure with its phase (setup/exec/eval).
