#!/usr/bin/env python3
"""Voice demo: spoken and typed instructions through the real screen.

Runs each task through the same chain `tools/skydive` uses — a WAV played in
real time as if it had been spoken after a hotkey press (whisper.cpp ->
template plan -> skyfall_agent live), and one typed instruction straight into
skyfall_agent — and writes the run log to results/voice-demo.json.

    python3 experiments/voice_demo.py --live --min-idle 0

The live agent takes the screen lock itself (harness.skyfall_agent.screen_lock)
and the foreground gate refuses input inside `--min-idle` seconds of the last
HID event, so `--min-idle 0` only makes sense when the Mac is ours.

Stages recorded per task (all ms):
  stt_ms                      whisper child wall time for the utterance
  speech_end_to_transcript_ms daemon latency: last speech frame -> transcript
                              (includes the 420 ms endpoint silence)
  first_action_ms             transcript -> the first step starting: runner
                              spawn + plan + step 0's at_ms
  step_ms[]                   per-step ms from the agent's records
  agent_wall_ms               the agent's own wall time, transcript -> done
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
    ("finder-documents", "t5.wav"),
    ("textedit-new-doc", "v1.wav"),
    ("notes-search", "t4.wav"),
]
TYPED = ("typed-textedit", "TextEdit, new document, type typed line one")


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, min(len(ordered), int(round(q / 100.0 * len(ordered) + 0.4999))))
    return round(ordered[rank - 1], 1)


def summarize(rows: list[dict]) -> dict:
    steps: list[float] = []
    for row in rows:
        steps.extend(row.get("step_ms") or [])

    def stats(values: list[float]) -> dict:
        return {"n": len(values), "p50": _pct(values, 50), "p95": _pct(values, 95),
                "p99": _pct(values, 99), "max": round(max(values), 1) if values else None}

    return {
        "stt_ms": stats([r["stt_ms"] for r in rows if r.get("stt_ms") is not None]),
        "speech_end_to_transcript_ms": stats([r["speech_end_to_transcript_ms"] for r in rows
                                              if r.get("speech_end_to_transcript_ms") is not None]),
        "first_action_ms": stats([r["first_action_ms"] for r in rows
                                  if r.get("first_action_ms") is not None]),
        "step_ms": stats(steps),
        "agent_wall_ms": stats([r["agent_wall_ms"] for r in rows if r.get("agent_wall_ms")]),
        "tasks": len(rows),
        "tasks_done": sum(1 for r in rows if r.get("status") == "done"),
    }


def spoken_task(name: str, wav: Path, engine, *, live: bool, min_idle: int,
                realtime: bool = True) -> dict:
    runner = AgentRunner(live=live, min_idle=min_idle, budget=90.0)
    loop = VoiceCommandLoop(
        ListHotkeys(["press"]),
        lambda: AudioListenSession(engine, lambda: WavCapture(wav, realtime=realtime)),
        runner,
        listen_timeout_s=60.0,
    )
    events = loop.run(max_instructions=1)
    transcript = next((e for e in events if e["kind"] == "transcript"), {})
    done = next((e for e in events if e["kind"] == "done"), {})
    outcome = loop.last
    raw = (outcome.raw if outcome is not None else {}) or {}
    steps = raw.get("steps") or []
    wall_ms = float(raw.get("wall_ms") or 0.0)
    elapsed_ms = float(done.get("elapsed_ms") or 0.0)
    at_ms = [float(s.get("at_ms") or 0.0) for s in steps]
    spawn_ms = max(0.0, elapsed_ms - wall_ms)
    first_action_ms = round(spawn_ms + (at_ms[0] if at_ms else wall_ms), 1) if wall_ms else None
    step_ms = [round(float(s.get("ms") or 0.0), 1) for s in steps]
    return {
        "name": name, "kind": "spoken", "wav": wav.name, "live": live,
        "transcript": transcript.get("text", ""), "stt_ms": transcript.get("stt_ms"),
        "speech_end_to_transcript_ms": transcript.get("latency_ms"),
        "first_action_ms": first_action_ms, "spawn_ms": round(spawn_ms, 1),
        "agent_wall_ms": round(wall_ms, 1), "transcript_to_done_ms": round(elapsed_ms, 1),
        "status": done.get("status"), "plan_source": done.get("plan_source"),
        "steps": len(steps), "steps_verified": sum(1 for s in steps if s.get("verified")),
        "step_ms": step_ms, "step_at_ms": at_ms,
        "step_p50_ms": (sorted(step_ms)[len(step_ms) // 2] if step_ms else None),
        "reason": done.get("reason", ""), "log": raw.get("log") or [],
    }


def typed_task(name: str, instruction: str, *, live: bool, min_idle: int) -> dict:
    runner = AgentRunner(live=live, min_idle=min_idle, budget=90.0)
    t0 = time.perf_counter()
    outcome = runner(instruction)
    elapsed = (time.perf_counter() - t0) * 1000.0
    raw = outcome.raw or {}
    steps = raw.get("steps") or []
    wall_ms = float(raw.get("wall_ms") or outcome.wall_ms or 0.0)
    at_ms = [float(s.get("at_ms") or 0.0) for s in steps]
    spawn_ms = max(0.0, elapsed - wall_ms)
    step_ms = [round(float(s.get("ms") or 0.0), 1) for s in steps]
    return {
        "name": name, "kind": "typed", "instruction": instruction, "live": live,
        "transcript": instruction, "stt_ms": None, "speech_end_to_transcript_ms": None,
        "first_action_ms": round(spawn_ms + (at_ms[0] if at_ms else wall_ms), 1),
        "spawn_ms": round(spawn_ms, 1), "agent_wall_ms": round(wall_ms, 1),
        "transcript_to_done_ms": round(elapsed, 1),
        "status": outcome.status, "plan_source": outcome.plan_source,
        "steps": len(steps), "steps_verified": sum(1 for s in steps if s.get("verified")),
        "step_ms": step_ms, "step_at_ms": at_ms,
        "step_p50_ms": (sorted(step_ms)[len(step_ms) // 2] if step_ms else None),
        "reason": outcome.reason, "log": raw.get("log") or [],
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
    warmup_ms = None
    if hasattr(engine, "transcribe"):
        t0 = time.perf_counter()
        try:
            engine.transcribe(b"\x00\x00" * 16000, 16000)
            warmup_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        except Exception as exc:  # noqa: BLE001 - warmup is best effort
            warmup_ms = f"error: {type(exc).__name__}: {exc}"
    fixtures = Path(args.fixtures)
    rows: list[dict] = []
    for name, wav_name in SPOKEN:
        if args.only and name != args.only:
            continue
        rows.append(spoken_task(name, fixtures / wav_name, engine,
                                live=args.live, min_idle=args.min_idle))
    if not args.only or args.only == TYPED[0]:
        rows.append(typed_task(TYPED[0], TYPED[1], live=args.live, min_idle=args.min_idle))

    payload = {"when": time.strftime("%Y-%m-%d %H:%M:%S"), "live": args.live,
               "min_idle": args.min_idle, "engine": getattr(engine, "name", "?"),
               "engine_warmup_ms": warmup_ms, "tasks": rows, "stages": summarize(rows)}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False))

    for r in rows:
        print(f"{r['name']:18} {r['status']:8} steps {r['steps_verified']}/{r['steps']} "
              f"plan {r['plan_source'] or '-':22} stt {r['stt_ms'] or '-'} "
              f"first {r['first_action_ms']} wall {r['agent_wall_ms']:.0f} ms  "
              f"{r['reason'][:60]}")
    print(json.dumps(payload["stages"], indent=2))
    print(f"written: {out}")
    return 0 if all(r["status"] == "done" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
