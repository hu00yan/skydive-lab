#!/usr/bin/env python3
"""Voice demo: spoken and typed instructions through the real screen.

Runs each task through the same chain `tools/skydive` uses — a WAV as if it had
been spoken after a hotkey press (whisper.cpp -> template plan -> skyfall_agent
live), and one typed instruction straight into skyfall_agent — and writes the
run log to results/voice-demo.json.

    python3 experiments/voice_demo.py --live --min-idle 0

The live agent takes the screen lock itself (harness.skyfall_agent.screen_lock)
and the foreground gate refuses input inside `--min-idle` seconds of the last
HID event, so `--min-idle 0` only makes sense when the Mac is ours.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.skyfall_audio import discover_engine  # noqa: E402
from harness.voice_command import (AgentRunner, AudioListenSession,  # noqa: E402
                                   ListHotkeys, VoiceCommandLoop, WavCapture)

FIXTURES = Path.home() / ".capy/work/skydive-voice/fixtures"

SPOKEN = [
    ("finder-downloads", "t1.wav"),
    ("finder-documents", "t5.wav"),
    ("textedit-new-doc", "v1.wav"),
    ("notes-search", "t4.wav"),
]
TYPED = ("typed-textedit", "TextEdit, new document, type typed line one")


def spoken_task(name: str, wav: Path, engine, *, live: bool, min_idle: int) -> dict:
    runner = AgentRunner(live=live, min_idle=min_idle, budget=90.0)
    loop = VoiceCommandLoop(
        ListHotkeys(["press"]),
        lambda: AudioListenSession(engine, lambda: WavCapture(wav, realtime=False)),
        runner,
        listen_timeout_s=30.0,
    )
    started = time.perf_counter()
    events = loop.run(max_instructions=1)
    elapsed = (time.perf_counter() - started) * 1000.0
    transcript = next((e for e in events if e["kind"] == "transcript"), {})
    done = next((e for e in events if e["kind"] == "done"), {})
    outcome = loop.last
    steps = (outcome.raw.get("steps") if outcome is not None else []) or []
    step_ms = [round(float(s.get("ms", 0.0)), 1) for s in steps]
    return {
        "name": name, "kind": "spoken", "wav": wav.name, "live": live,
        "transcript": transcript.get("text", ""), "stt_ms": transcript.get("stt_ms"),
        "speech_end_to_transcript_ms": transcript.get("latency_ms"),
        "transcript_to_first_action_ms": round(float(done.get("elapsed_ms", 0.0)), 1),
        "status": done.get("status"), "plan_source": done.get("plan_source"),
        "steps": len(steps), "steps_verified": sum(1 for s in steps if s.get("verified")),
        "step_ms": step_ms,
        "step_p50_ms": (sorted(step_ms)[len(step_ms) // 2] if step_ms else None),
        "stale_clicks": None,
        "reason": done.get("reason", ""),
        "wall_ms": round(elapsed, 1),
        "log": done.get("instruction", ""),
    }


def typed_task(name: str, instruction: str, *, live: bool, min_idle: int) -> dict:
    runner = AgentRunner(live=live, min_idle=min_idle, budget=90.0)
    t0 = time.perf_counter()
    outcome = runner(instruction)
    elapsed = (time.perf_counter() - t0) * 1000.0
    steps = (outcome.raw.get("steps") or [])
    step_ms = [round(float(s.get("ms", 0.0)), 1) for s in steps]
    return {
        "name": name, "kind": "typed", "instruction": instruction, "live": live,
        "transcript": instruction, "stt_ms": None,
        "status": outcome.status, "plan_source": outcome.plan_source,
        "steps": len(steps), "steps_verified": sum(1 for s in steps if s.get("verified")),
        "step_ms": step_ms,
        "step_p50_ms": (sorted(step_ms)[len(step_ms) // 2] if step_ms else None),
        "stale_clicks": None,
        "reason": outcome.reason,
        "wall_ms": round(elapsed, 1),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="voice_demo.py")
    parser.add_argument("--live", action="store_true", help="act on the real screen")
    parser.add_argument("--min-idle", type=int, default=0)
    parser.add_argument("--fixtures", default=str(FIXTURES))
    parser.add_argument("--out", default=str(ROOT / "results/voice-demo.json"))
    parser.add_argument("--only", default=None, help="run one task by name")
    args = parser.parse_args(argv)

    engine = discover_engine()
    fixtures = Path(args.fixtures)
    rows: list[dict] = []
    for name, wav_name in SPOKEN:
        if args.only and name != args.only:
            continue
        rows.append(spoken_task(name, fixtures / wav_name, engine,
                                live=args.live, min_idle=args.min_idle))
    if not args.only or args.only == TYPED[0]:
        rows.append(typed_task(TYPED[0], TYPED[1], live=args.live, min_idle=args.min_idle))

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {"when": time.strftime("%Y-%m-%d %H:%M:%S"), "live": args.live,
               "min_idle": args.min_idle, "tasks": rows}
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False))

    for r in rows:
        print(f"{r['name']:18} {r['status']:8} steps {r['steps_verified']}/{r['steps']} "
              f"plan {r['plan_source'] or '-':22} stt {r['stt_ms'] or '-'} "
              f"wall {r['wall_ms']:.0f} ms  {r['reason'][:60]}")
    print(f"written: {out}")
    return 0 if all(r["status"] == "done" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
