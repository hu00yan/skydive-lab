# SkyDiveLab docs

Start with the [top-level README](../README.md) for what SkyDiveLab is, the
architecture diagram, the headline numbers and how to run it.

## Deep reports

| document | what it covers |
| --- | --- |
| [skydive-results.md](skydive-results.md) | current headline numbers (28 Dec 2026), what was fixed, what does not work — each number cited to its results file and commit |
| [skydive-prototype.md](skydive-prototype.md) | the voice prototype: hotkey → mic → local whisper → planner → verified steps, with live timings |
| [skydive-failures.md](skydive-failures.md) | the 34-task hard suite's failure analysis (2026-12-26 pass): T25 permission card, T32 image-only link, T30 slow AX reads |
| [public-benchmark-first-run.md](public-benchmark-first-run.md) | the public macbench benchmark: survey, 8/15 hint-stripped slice, 20/62 wider slice, failure classes and single-task replays |
| [demo-script.md](demo-script.md) | what to screen-record for a 60–90 s clip and the exact commands |
| [launch-thread.md](launch-thread.md) | Chinese X thread draft (6–8 posts) with numbers and one screenshot suggestion |

`results/` holds the raw JSON/log files every number above is read from.

## Technical notes

| document | what it covers |
| --- | --- |
| [voice-command.md](voice-command.md) | the `tools/skydive` entry point, the voice loop design, HUD pill and hotkey helper |
| [skyfall-audio.md](skyfall-audio.md) | microphone capture, energy VAD, whisper.cpp / mlx-whisper engines and measured latency |
| [barge-in.md](barge-in.md) | the always-on "stop / wait / cancel" listener and how it halts the loop |
| [virtual-display.md](virtual-display.md) | background-AX → virtual display → exclusive-screen routing on macOS |
| [drivers.md](drivers.md) | the driver seam: macOS AX + CGEvent, Windows parity (unverified) |
| [benchmarks.md](benchmarks.md) | public benchmark landscape snapshot (OSWorld 2.1, ScreenSpot-Pro) |
| [approaches.md](approaches.md), [landscape.md](landscape.md), [cua-conclusions.md](cua-conclusions.md) | comparison with other computer-use systems and conclusions |
| [notify-prereg.md](notify-prereg.md) | pre-registration for the AX notification-stream experiment |
| [baseline-protocol.md](baseline-protocol.md), [simular-surface.md](simular-surface.md), [zerodive-review.md](zerodive-review.md) | external comparison notes (Simular box, ZeroDive) |
| [layerfs-workspaces.md](layerfs-workspaces.md) | how this repo is worked on with LayerFS |
| [project-reference.md](project-reference.md) | the earlier project reference: `skydive-lite` modules and pipeline commands |
