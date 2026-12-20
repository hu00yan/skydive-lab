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
python3 -m unittest discover -s tests -v     # 14 tests, stdlib only
python3 -m agentpipeline.bench --ticks 27    # latency + $/hour, mock model
python3 -m agentpipeline.bench --source screen   # macOS, needs Screen Recording permission
python3 -m agentpipeline.providers               # which model endpoints this shell can reach
python3 -m agentpipeline.bench --provider dashscope --ticks 8   # real model instead of mock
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

## What is not here

Transport, UI, input injection, multi-display composition, and model quality.
Those are the parts that decide whether the thing feels alive, and they are
platform work rather than algorithm work. `--source screen` is wired but
returns nothing until the host process holds Screen Recording permission.
