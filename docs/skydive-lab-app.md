# SkyDiveLab — menu-bar quantum of voice commands

SkyDiveLab is a macOS menu-bar app (Swift/AppKit, no Electron) that owns the
whole local Skydive chain: the menu bar icon, the status pill, the hotkey
(`ctrl+alt+space`), the mode switch and a settings pane. It does not
re-implement the agent: it launches the existing harness as a child process
(`python -m harness.voice_command listen --json --mode …`) and renders the
JSON event stream as the pill.

- Build: `app/SkyDiveLab/build.sh` (writes `~/Applications/SkyDiveLab.app`)
- Open: double-click `~/Applications/SkyDiveLab.app`
- Settings: menu bar icon → Settings… (mode, local model, cloud base URL +
  model, API key in Keychain, Python interpreter, repo folder, min idle,
  STT engine)

## Modes

Every mode runs the deterministic fast path first: instant grammar
(`harness/instant.py`) and the templates in `TemplatePlanner` (with the greedy
`open-app` template tightened so compound tasks reach the model). A model is
asked only for an unknown instruction.

| Mode | Planner chain | Network | Speech |
| --- | --- | --- | --- |
| Local only | deterministic → local GGUF via `llama-server` | none | local whisper / mlx |
| Hybrid | deterministic → local model → cloud model | only when cloud is needed | local |
| Cloud API | deterministic → cloud model (OpenAI-compatible + key) | planner only | local |

The local model is a llama.cpp GGUF (default MiniCPM4-0.5B, ~266 MB) served by a
warm `llama-server` child on `127.0.0.1:18181`. The cloud planner route is
chosen with `planner_provider`:

- `magpie` (default) — local Magpie gateway on `127.0.0.1:3425`
  (`prime-inference/PrimeIntellect/INTELLECT-4-free`, key from the Keychain).
- `antseed` — local Antseed gateway on `127.0.0.1:8379`, default model
  `nvidia-nemotron-3-5-lightning-30b-a3b`, bearer key read from
  `~/.config/antseed/key.txt`. Kept running by
  `~/Library/LaunchAgents/com.antseed.gateway.plist`.

The app's Settings pane has a Cloud planner popup and Antseed base URL / model
/ key-file fields alongside the Magpie fields; any OpenAI-compatible endpoint
still works through `cloud_base_url` + `cloud_model` + API key.

Config lives in `~/Library/Application Support/SkyDiveLab/config.json`; the
cloud API key is kept in the macOS Keychain (`ai.skydivelab.app`) and passed to
the child as `SKYFALL_API_KEY`.

## CLI

```bash
python3 -m harness.skyfall_agent "open Calculator and compute 7 plus 8" --mode local
tools/skydive talk --mode hybrid
python3 -m harness.voice_command probe --mode hybrid
experiments/skyfall_modes_eval.py --plan-only   # planner-only comparison
experiments/skyfall_modes_eval.py --live        # 10-task slice on the real screen
```

Every result JSON now carries `planner_calls`, `planner_network`,
`planner_backends` and `planner_ms`; the voice event stream carries the same
fields on `done`.

## Measurement

See `results/skyfall-modes-report.md` for the per-mode table on the fixed
10-task slice (E1, E5, E9, E11, E13, E17, T21, T24, T26, T33) and
`results/skyfall-modes-plan.json` / `results/skyfall-modes-live.json` for the
raw rows.
