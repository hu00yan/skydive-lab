"""End-to-end latency/cost harness.

Runs the perception loop against a frame source and a model adapter and
reports where the milliseconds go, plus a $/active-hour estimate for the
frame-sampling policy it just measured.
"""

from __future__ import annotations

import argparse
import statistics
import time
from dataclasses import dataclass, field

from .budget import TileBudgetScaler
from .dsl import Interpreter, StreamParser
from .model import MockVLM, OpenAICompatVLM
from .sampler import TileDiffSampler

SYSTEM_PROMPT = """You drive a desktop. Output ONLY line DSL, one command per line.
begin <seq>
act click <x> <y>
act type <text>
act key <combo>
inspect <x0> <y0> <x1> <y1>
overlay note <x> <y> <text>
ready <seq>
Coordinates are picture pixels of the frame you were given."""

SCRIPT = """begin s1
think toolbar then panel
act click 1408 412
act type report
act key cmd+s
overlay note 620 180 saved
ready s1
"""


@dataclass
class Stage:
    name: str
    samples: list[float] = field(default_factory=list)

    def add(self, ms: float) -> None:
        self.samples.append(ms)

    def summary(self) -> str:
        if not self.samples:
            return f"{self.name:<22} -"
        p50 = statistics.median(self.samples)
        p95 = sorted(self.samples)[min(len(self.samples) - 1,
                                       int(len(self.samples) * 0.95))]
        return f"{self.name:<22} p50 {p50:7.1f} ms   p95 {p95:7.1f} ms  n={len(self.samples)}"


def run(frames_source, ticks: int, model, *, cruise_tokens: int = 768,
        inspect_tokens: int = 2048, price_in: float = 1.0,
        price_cached: float = 0.05, price_out: float = 5.0,
        context_tokens: int = 8000, image_url: str | None = None) -> dict:
    frame0 = frames_source.capture()
    sampler = TileDiffSampler(frame0.width, frame0.height)
    scaler = TileBudgetScaler(frame0.width, frame0.height, cruise_tokens, inspect_tokens)
    interp = Interpreter()
    stages = {k: Stage(k) for k in ("capture", "tile-diff", "budget plan",
                                    "model TTFT", "first action", "full reply")}
    frames_sent = 0
    tokens_in = 0
    tokens_out = 0
    actions = 0
    session_start = time.perf_counter()

    for tick in range(ticks):
        t0 = time.perf_counter()
        frame = frame0 if tick == 0 else frames_source.capture()
        stages["capture"].add((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter()
        report = sampler.observe(frame, action_receipt=(tick % 4 == 3),
                                 user_speaking=True)
        stages["tile-diff"].add((time.perf_counter() - t0) * 1000)
        if not report.should_send:
            time.sleep(0.05)
            continue
        t0 = time.perf_counter()
        plan = (scaler.inspect(report.bbox) if report.reason == "action receipt"
                and report.bbox else scaler.cruise(report.bbox))
        stages["budget plan"].add((time.perf_counter() - t0) * 1000)
        frames_sent += 1
        tokens_in += plan.tokens + context_tokens // 20  # prompt tail only, prefix cached
        interp.new_frame()

        t_req = time.perf_counter()
        reply = model.stream(frames=[image_url] if image_url else
                             [f"data:image/jpeg;base64,fake{plan.width}x{plan.height}"],
                             prompt=f"frame {plan.tier} {plan.width}x{plan.height} "
                                    f"cursor 812 344 changed_ratio {report.ratio:.2f}")
        parser = StreamParser()
        first_action_ms: float | None = None
        ttft_ms: float | None = None
        for chunk in reply.chunks:
            if ttft_ms is None:
                ttft_ms = (time.perf_counter() - t_req) * 1000
                stages["model TTFT"].add(ttft_ms)
            for cmd in parser.feed(chunk):
                outcome = interp.apply(cmd)
                if cmd.verb not in ("ready", "done") and outcome != "nack":
                    actions += 1
                    if first_action_ms is None:
                        first_action_ms = (time.perf_counter() - t_req) * 1000
                        stages["first action"].add(first_action_ms)
        for cmd in parser.close():
            interp.apply(cmd)
        stages["full reply"].add((time.perf_counter() - t_req) * 1000)
        tokens_out += len(SCRIPT) // 4

    elapsed = time.perf_counter() - session_start
    hours = elapsed / 3600
    sent_per_hour = frames_sent / hours if hours else 0
    tokens_in_per_hour = tokens_in / hours if hours else 0
    tokens_out_per_hour = tokens_out / hours if hours else 0
    cached_share = 0.85
    cost_per_hour = (
        tokens_in_per_hour * (1 - cached_share) * price_in / 1e6
        + context_tokens * sent_per_hour * cached_share * price_cached / 1e6
        + tokens_out_per_hour * price_out / 1e6
    )
    return {
        "stages": {k: v.summary() for k, v in stages.items()},
        "frames_sent": frames_sent,
        "ticks": ticks,
        "frames_per_hour": sent_per_hour,
        "tokens_in_per_hour": tokens_in_per_hour,
        "tokens_out_per_hour": tokens_out_per_hour,
        "cost_per_hour": cost_per_hour,
        "actions": actions,
        "parser_errors": parser.errors,
        "nacks": interp.nacks,
        "elapsed_s": elapsed,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="synthetic", choices=["synthetic", "screen"])
    ap.add_argument("--ticks", type=int, default=40)
    ap.add_argument("--token-ttft-ms", type=float, default=320)
    ap.add_argument("--tps", type=float, default=60)
    ap.add_argument("--cruise-tokens", type=int, default=768)
    ap.add_argument("--price-in", type=float, default=1.0)
    ap.add_argument("--price-out", type=float, default=5.0)
    ap.add_argument("--provider", default=None,
                    help="use a real OpenAI-compatible provider preset instead of the mock")
    ap.add_argument("--model", default=None)
    ap.add_argument("--image", default=None,
                    help="jpeg to send as the visual input when using a real provider")
    args = ap.parse_args()

    if args.source == "screen":
        from .frames import ScreenCaptureCLI
        src = ScreenCaptureCLI()
    else:
        from .frames import SyntheticScene
        src = SyntheticScene()

    if args.provider:
        from .model import from_env
        model = from_env(args.provider, args.model, SYSTEM_PROMPT)
        print(f"provider={args.provider} model={model.model}")
        if not args.image:
            raise SystemExit("--image is required with --provider")
        import base64
        b64 = base64.b64encode(open(args.image, "rb").read()).decode()
        image_url = f"data:image/jpeg;base64,{b64}"
    else:
        model = MockVLM(SCRIPT, ttft_ms=args.token_ttft_ms, tps=args.tps)
        image_url = None
    r = run(src, args.ticks, model, cruise_tokens=args.cruise_tokens,
            price_in=args.price_in, price_out=args.price_out, image_url=image_url)
    print(f"source={args.source} ticks={r['ticks']} frames_sent={r['frames_sent']} "
          f"wall={r['elapsed_s']:.2f}s actions={r['actions']} nacks={r['nacks']}")
    for line in r["stages"].values():
        print("  " + line)
    print(f"  frames/hour          {r['frames_per_hour']:8.0f}")
    print(f"  tokens in/hour       {r['tokens_in_per_hour']:8.0f}")
    print(f"  tokens out/hour      {r['tokens_out_per_hour']:8.0f}")
    print(f"  cost/active-hour     ${r['cost_per_hour']:8.2f}"
          f"   (in ${args.price_in}/M, out ${args.price_out}/M)")
    if r["parser_errors"]:
        print("  parser errors:", r["parser_errors"])


if __name__ == "__main__":
    main()
