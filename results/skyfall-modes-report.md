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

### Live on the real screen (10-task slice, `--mode`, no frozen plan)

`python3 experiments/skyfall_modes_eval.py --live` (setup/reset/restore from the
suite; rows in `results/skyfall-modes-live.json`; raw per-task payloads in
`results/skyfall-modes-runs/<mode>/`).

| mode | task success | steps verified | step p50 / p95 | planner calls | tasks needing network | wall total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| local | 7/10 | 29/32 | 649.1 / 1383.2 | 13 (1.3/task) | 0/10 | 940 s |
| hybrid | 6/10 | 28/32 | 598.3 / 1258.5 | 19 (1.9/task) | 7/10 | 1006 s |
| cloud | 7/10 | 26/32 | 713.7 / 1305.6 | 11 (1.1/task) | 7/10 | 478 s |

Local mode's pass ran while another crew benchmark held the screen lock for
long stretches (wall times include minute-scale lock waits, hence 940 s vs
477 s for cloud). The hybrid pass started under the same contention and its
E11 row, T21/T24 re-runs ran on a quiet screen.

Per-task outcomes (`done` / `failed` / cause):

- **E9 close the Finder window** — done in all three (instant `cmd+w`, 0 calls).
- **E11 open Notes and search for skyfall** — done in all three (template, 0 calls).
- **E5 type wave4 line one into …** — done in all three (template, 0 calls).
- **T21 Calculator 7 plus 8** — local done (1 local call); hybrid failed (5
  cloud calls, the `+` step refused by the element policy; 225.9 s); cloud
  failed (2 calls, `+` refused the same way).
- **T26 Go to Folder archive** — failed in all three; cloud got 4/4 steps but
  the final key hit a `WindowMismatch` because extra Finder windows (Recents,
  Google Drive) were open; local typed the wrong Chinese label.
- **E17 System Settings General → About** — local done (1 call); hybrid failed
  (3 calls, `General` label not in the tree); cloud done (1 call, 10.9 s).
- **E13 Preview markup toolbar** — local failed (wrong local label, 3 calls);
  hybrid and cloud done (1 call each, 12.7 / 13.5 s).
- **T33 Safari vision lab → home** — done in all three (1 call each).
- **E1 Finder list view** — failed in all three (`WindowMismatch`: the bound
  `skyfall-eval` window was missing behind other Finder windows from the
  shared screen).
- **T24 Safari alert lab** — local done (2 calls); hybrid done (1 call, 10.4 s);
  cloud done on the retry (2 calls, 46.6 s; the first run hit ForegroundBusy).

Two harness fixes came out of the live pass: a driver exception
(`ForegroundBusy`) from `skyfall_agent` is now returned as a JSON failure
instead of an empty-stdout traceback, and the voice runner's foreground budget
default is 120 s instead of 60 s.

### Cloud route: Antseed gateway vs Magpie (cloud mode, live 10-task slice)

`planner_provider` now selects the cloud planner: `magpie` (existing
INTELLECT-4-free via 127.0.0.1:3425) or `antseed` (local Antseed gateway
127.0.0.1:8379, default `nvidia-nemotron-3-5-lightning-30b-a3b`, bearer key
read from `~/.config/antseed/key.txt`). The Antseed gateway is kept alive by
`~/Library/LaunchAgents/com.antseed.gateway.plist` (`RunAtLoad`, `KeepAlive`,
log `~/.antseed/gateway.log`).

Same cloud mode, same 10-task slice, same runner; raw rows
`results/skyfall-modes-live-antseed.json`, payloads
`results/skyfall-modes-runs-antseed/cloud/`:

| cloud planner | task success | steps verified | step p50 / p95 | planner calls | tasks needing network | wall total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Magpie INTELLECT-4-free (earlier) | 7/10 | 26/32 | 714 / 1306 ms | 11 | 7/10 | 478 s |
| Antseed nemotron-3-5-lightning-30b | 7/10 | 33/32 | 582 / 1323 ms | 12 | 6/10 | 123 s |

The Antseed run is 3.9x smaller end-to-end wall time (123 s vs 478 s) and
slightly lower step latency, same 7/10 task success. Note the Antseed pass ran
on the current harness after the run, which now has an instant `calc` grammar
for T21: that task passed in 4.9 s with 0 planner calls. Per task with Antseed:
E9 done, E11 done, T21 done (instant:calc), T26 failed (WindowMismatch from
extra Finder windows), E17 done, E13 unplanned (one call returned no parseable
plan), T33 done, E1 done (3 calls, 6/2 steps), E5 done, T24 failed (the
`Close` label was not in the tree; 3 calls).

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
