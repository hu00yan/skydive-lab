# skydive-lite

A minimal, dependency-free reference for the cheap half of a real-time
computer-use agent: change-driven screen sampling, a two-tier visual token
budget, a line DSL that executes while it is still being decoded, and a
latency/cost harness that tells you where the milliseconds and the dollars go.

Personal experiment repo for the plan in `docs/skydive-plan.html`; `research/` holds a
mirror of the Skydive-Research dissection it is based on.

It is deliberately *not* a Skydive clone. It is the skeleton you swap a real
model into once the latency budget is understood.

```bash
python3 -m unittest discover -s tests -v     # pipeline tests, stdlib only
python3 -m unittest discover -s harness/tests -t .   # shell + drivers, headless
python3 -m agentpipeline.bench --ticks 27    # latency + $/hour, mock model
python3 -m agentpipeline.bench --source screen   # macOS, needs Screen Recording permission
python3 -m agentpipeline.providers               # which model endpoints this shell can reach
python3 -m agentpipeline.bench --provider dashscope --ticks 8   # real model instead of mock

python3 -m harness.cli --doctor                  # what this host can actually do
python3 -m harness.cli --window Calculator --observe-only   # read + grab one window, no raise
python3 -m harness.cli --foreground --app Calculator --live  # opt into real input
```

Sample output on an M-series MacBook, synthetic 2560x1440 source, mock model
with a 320 ms time-to-first-token:

```
capture                p50     2.9 ms   p95    10.4 ms  n=27
tile-diff              p50    12.6 ms   p95    15.5 ms  n=27
budget plan            p50     0.0 ms   p95     0.1 ms  n=7
model TTFT             p50   325.1 ms   p95   331.0 ms  n=7
first action           p50   325.2 ms   p95   331.3 ms  n=7
full reply             p50   663.0 ms   p95   665.3 ms  n=7
```

`first action == model TTFT` is the point of the line DSL: the first click
executes on the first newline, not when the response finishes.

## Modules

| File | Role |
| --- | --- |
| `agentpipeline/frames.py` | `Frame` type, stdlib BMP parser, synthetic desktop, macOS `screencapture` backend |
| `agentpipeline/sampler.py` | 32 px tile luma diff, changed-region bbox, action-receipt and speech heartbeats |
| `agentpipeline/budget.py` | pixels <-> tokens at 32x32 px/token, cruise (768) vs inspect (2048) plans, region crops |
| `agentpipeline/dsl.py` | streaming line parser (`begin`/`act`/`inspect`/`ready`) plus interpreter with click pacing and stale-context NACK |
| `agentpipeline/model.py` | `MockVLM` and an OpenAI-compatible streaming adapter (works with local vLLM/SGLang too) |
| `agentpipeline/bench.py` | end-to-end harness: per-stage p50/p95, frames/hour, tokens/hour, $/active-hour |
| `harness/driver.py` | the platform seam: `capabilities/capture/elements/act`, plus a headless `FakeDriver` |
| `harness/driver_macos.py` | macOS hands and eyes: Accessibility tree, CGEvent input, per-window `screencapture`, via `ctypes` only |
| `harness/driver_windows.py` | the same interface for Windows: `SendInput` written, UI Automation planned, everything reported unverified |

## Input is real now

`harness/` used to observe through `osascript` and had no working input path.
It now drives a `Driver` (`harness/driver.py`): the macOS implementation reads
the Accessibility tree and posts CoreGraphics events with `ctypes`, so there is
nothing to install. It can click, press, focus, type, send keys, scroll, launch
in the background, and grab a single window without raising it.

Two things are deliberately conservative:

- **capabilities are measured.** `--doctor` prints what the OS admits to right
  now, including *which* grant is missing and where to give it. An empty element
  list is never the answer to a denied permission.
- **the foreground is gated off by default.** Reading a tree and grabbing a
  window are safe on someone's working machine; moving their pointer and typing
  into their front window is not. `--foreground` (or
  `MacDriver(allow_foreground=True)`) is the opt-in, and even then input only
  starts when the machine has been idle for 120 s (`ioreg` `HIDIdleTime`) and
  the console is unlocked (`CGSSessionScreenIsLocked`), runs inside a time
  budget, and re-activates whoever was in front on the way out.

On macOS every verb has a live run except `scroll`, and typing and focus are
verified by reading the tree back rather than by trusting the receipt:
`python3 -m harness.livecheck typing` is the check, and it refuses to launch
anything when the gate is closed.

Windows is a parity interface, not a claim: the verbs exist behind the same
contract, the UI Automation element model / targeting / verification is
unit-tested headless, the COM client is deliberately unwritten, and nothing
from that driver may be reported until it has run on a Windows host. See
`docs/drivers.md`.

## MCP server: other apps call Skydive directly

`python3 -m harness.skyfall_mcp` is a local **MCP server** over stdio
(newline-delimited JSON-RPC 2.0, no SDK dependency). An MCP client — Claude
Code, Cursor, Codex, any app that speaks MCP — gets the same
observe -> decide -> act -> verify spine instead of its own screenshot loop:

| Tool | What it does |
| --- | --- |
| `status` | mode, Accessibility / Screen Recording / input permissions (with the System Settings pane to enable when missing), screen lock, idle seconds, frontmost app |
| `observe` | the accessibility tree as elements with short-lived refs (`e0`, `e1`, ...); optional `app`, `window`, `limit`, `query` |
| `act` | one `click` / `press` / `focus` / `type` / `key` / `scroll` by `ref`, `query` or `x`/`y`, verified by re-reading the tree (typing verifies by read-back) |
| `task` | a whole instruction through `skyfall_agent` (plan -> verified steps -> result) |
| `listen` | recent audio transcripts from lane B's JSONL store; honest `available: false` until that file exists |

```json
{
  "mcpServers": {
    "skydive": {
      "command": "python3",
      "args": ["-m", "harness.skyfall_mcp", "--live", "--min-idle", "0"],
      "cwd": "/Users/you/mycode/skydive-lab"
    }
  }
}
```

Without `--live` the server runs a synthetic Finder/TextEdit screen (`--demo`),
which is what the tests drive with a fake client over real pipes. With
`--live` every call takes the shared `~/.capy/locks/screen.lock` flock and
goes through `MacDriver`'s foreground gate (unlocked screen, idle/budget,
frontmost app restored on exit). Point `listen` at lane B's store with
`--transcripts PATH` or `SKYDIVE_TRANSCRIPTS`; the format is one JSON object
per line: `{"ts": epoch, "text": "..."}` (optional `speaker`, `final`).

## One hotkey, one spoken instruction

`tools/skydive` registers a global shortcut (ctrl+alt+space), captures one
utterance, transcribes it locally and runs it through `skyfall_agent`; a
non-activating pill shows listening, transcript and result.
`tools/skydive "instruction"` is the typed path and `tools/skydive once
FILE.wav` replays a WAV as if spoken. See `docs/voice-command.md`.

## Background first, virtual display second

`harness/vdisplay.py` creates a headless `CGVirtualDisplay` head (private
CoreGraphics class, same mechanism as BetterDisplay/DeskPad) through
`harness/vdisplay.m`, and captures a display or one window through
ScreenCaptureKit (`harness/sck_probe.swift`). `MacDriver.set_value()` writes a
text control's `AXValue` without any key event or pointer move. The route a
task should take (background AX -> virtual display -> exclusive screen) is
the pure function `vdisplay.choose_mode`. See `docs/virtual-display.md`:
22 of the 34 suite tasks can run purely through AX actions, 12 need pointer
or key input; measured on this Mac (virtual head 368 ms create, SCK capture
works, AX background switches work, one head at a time).

## What is not here

Transport, multi-display composition, and model quality. `--source screen` is
wired but returns nothing until the host process holds Screen Recording
permission.
