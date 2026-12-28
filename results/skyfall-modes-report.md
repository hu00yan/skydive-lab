# SkyDiveLab — app and planning modes (2026-12-28)

Product: **SkyDiveLab**, a Swift/AppKit menu-bar app at
`app/SkyDiveLab/` → built to `~/Applications/SkyDiveLab.app`. Double-click the
app; the menu bar icon, mode switch, settings pane, status pill and hotkey
(`ctrl+alt+space`) are owned by the app, which launches the existing harness
(`python -m harness.voice_command listen --json --mode <mode>`) as a child
process. Harness modules keep their `skyfall_*.py` names.

## What changed

- `app/SkyDiveLab/` — menu-bar app (AppKit), build script, smoke script,
  Info.plist. Status pill rendered from the harness JSON event stream.
- `harness/skyfall_modes.py` — mode config + planner factory; local GGUF via a
  warm `llama-server` child, cloud via any OpenAI-compatible endpoint; per-run
  `planner_calls` / `planner_network` / `planner_backends` / `planner_ms`.
- `harness/skyfall_agent.py` — `--mode local|hybrid|cloud` and `--config`
  (existing CLI flags untouched); result JSON carries the planner fields.
- `harness/voice_command.py` — `AgentRunner` passes mode/config; `listen`,
  `once`, `probe` accept `--mode` and `--config`; `done` events carry planner fields.
- Deterministic fast path fixes: strict `open-app` (no longer swallows
  compound tasks), `notes-search` accepts “open Notes and search for …”,
  `close the Finder window` matches the instant close grammar, TextEdit
  template no longer types “into the TextEdit scratch document”.
- `harness/tests/test_skyfall_modes.py` — 13 model-free tests (composition,
  strict fast path, local/cloud completion, hybrid fallback & routing).

## Modes

| Mode | Planner chain | Network |
| --- | --- | --- |
| Local only | instant/template → local GGUF (`MiniCPM4-0.5B` via `llama-server`, localhost:18181) | none |
| Hybrid | instant/template → hard instructions to cloud first, simple to local first, either falls back to the other | cloud only for hard plans |
| Cloud API | instant/template → OpenAI-compatible endpoint + key (default: local Magpie gateway free model) | cloud plan calls |

Speech recognition stays local in every mode (mlx-whisper when run under the
skydive-audio venv, else whisper.cpp).

## Fixed 10-task slice

`results/skyfall-live-eval/tasks-modes-slice.json`: E1, E5, E9, E11, E13, E17,
T21, T24, T26, T33 from the 34-task suite (instructions stripped of the
`skylive ID:` prefix). 3 tasks are deterministic (E5, E9, E11) and 7 need a
model. Two offline facts about the local model on this Mac:

- `MiniCPM4-0.5B` Q4_K_M (266 MB, llama.cpp): 0.4–2.1 s/plan, 7/7 parseable.
- `Qwen2.5-1.5B-Instruct` Q4_K_M (1.1 GB): 1.5–4.4 s/plan, 5/7 parseable
  (E1, T24 failed to parse); plans are not better in structure.

### Planner-only (no screen, no execution)

From `results/skyfall-modes-plan.json` (MiniCPM local; cloud =
`prime-inference/PrimeIntellect/INTELLECT-4-free` via Magpie, `max_tokens`
6000 — 2048 returned HTTP 502 on the long prompts):

| mode | tasks planned | model calls (total / per model task) | tasks needing network | plan latency p50 | p95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| local | 10/10 | 7 / 1.0 | 0/10 | 749 ms | 2087 ms |
| hybrid | 10/10 | 7 / 1.0 | 6/10 (all hard plans) | 4666 ms | 15258 ms |
| cloud | 10/10 | 7 / 1.0 | 7/10 (all model plans) | 3425 ms | 12827 ms |

Plan quality (read from the JSON): the cloud planner gets the multi-step plans
structurally right (T21 `7 + 8 =`, T26 Go to Folder, E17 General→About, E13
show/hide markup toolbar, T24 alert lab). MiniCPM4-0.5B produces valid JSON
but frequently wrong labels or missing steps (T21 omits `+`/`=`, E1 produces
a generic hello-text plan), and Qwen2.5-1.5B is not better on these prompts.
So local-only is fast and fully offline, hybrid uses cloud only for the six
multi-step tasks, cloud is the most reliable planner at 3–15 s/call.

### Live (task success, step latency) — not measured

The Mac was in use throughout the day: the HID idle gate never stayed ≥ 300 s
except for one window at 09:44, when another crew run (`macbench_eval.py`) was
already driving the screen and the setup step woke the display, which reset the
in-pass idle check and aborted the pass at tick 0. A second watcher waited for
a quiet idle window for the remaining time without one arriving. No live
task-success number is claimed; `results/skyfall-modes-live.json` is not
present because the pass did not run.

To collect it when the Mac is free (5–10 min, one pass per mode):

```bash
python3 experiments/skyfall_modes_eval.py --live           # all three modes
python3 experiments/skyfall_modes_eval.py --live --modes local
```

The runner uses the suite's own setup/reset/restore discipline, takes the
screen lock through the harness, and writes `results/skyfall-modes-live.json`
with per-task status, verified steps, step ms, planner calls, network flag and
wall time.

## App smoke test

`~/Applications/SkyDiveLab.app` was launched and observed on an idle screen:
the app process started, the harness child emitted `ready` over the JSON pipe,
and the child reported `hotkey helper stopped: CGEvent.tapCreate refused
(Accessibility permission?)` and exited because the app bundle (not the
Terminal-launched helper) does not yet hold the Accessibility grant this app
needs to register the global hotkey. The app surfaces that error in the pill
and its menu has **Grant Accessibility Permission…** which opens the
Accessibility pane; granting it once is the standard first-run step for a
menu-bar hotkey app.

The app bundle built and ran, its settings pane and status pill compile from
`app/SkyDiveLab/Sources/main.swift`, and the config/Keychain paths are
`~/Library/Application Support/SkyDiveLab/config.json` and
`Keychain service ai.skydivelab.app`.
