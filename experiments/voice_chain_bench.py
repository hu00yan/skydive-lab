#!/usr/bin/env python3
"""Whole voice chain: WAV -> Groq STT -> planner (cloud, Antseed) -> first action.

    SKYFALL_STT=groq SKYFALL_GROQ_PROXY=http://127.0.0.1:7890 \
    SKYFALL_PLANNER_PROVIDER=antseed \
    python3 experiments/voice_chain_bench.py --limit 20 --mode cloud

Replays each corpus WAV in real time through the same loop the hotkey drives
(`harness.voice_command.VoiceCommandLoop`: endpoint -> STT -> cleaned
transcript -> `skyfall_agent --mode cloud`), and records:

  stt_ms                    Groq request (upload + decode + download)
  end_to_transcript_ms      last speech frame -> transcript (includes 420 ms
                            endpoint silence)
  first_action_ms           transcript -> the first step starting: runner
                            spawn + plan (model call) + step 0 at_ms
  planner_ms                the model call(s) the planner made
  status / plan_source / steps verified / wall

Offline by default (the same loop with the synthetic demo device, so planning
and timing are real, execution is not). `--live` runs the agent on the screen.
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

from harness.skyfall_audio import discover_engine, read_pcm_wav, WavCapture  # noqa: E402
from harness.voice_command import (AgentRunner, AudioListenSession, ListHotkeys,  # noqa: E402
                                   VoiceCommandLoop)

DEFAULT_CORPUS = Path.home() / ".capy/work/barge-eval"


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, max(0, int(round(q / 100.0 * (len(ordered) - 1)))))], 1)


def stats(values: list[float]) -> dict:
    return {"n": len(values), "p50": _pct(values, 50), "p95": _pct(values, 95), "max": max(values) if values else None}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="voice_chain_bench.py")
    parser.add_argument("--corpus", default=str(DEFAULT_CORPUS))
    parser.add_argument("--langs", default="en,zh")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--mode", default="cloud")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--min-idle", type=int, default=0)
    parser.add_argument("--out", default=str(ROOT / "results/voice-chain-bench.json"))
    parser.add_argument("--silence-ms", type=float, default=420.0)
    parser.add_argument("--pace", type=float, default=0.0,
                        help="seconds to sleep between items (Groq free tier is RPM-limited)")
    args = parser.parse_args(argv)

    corpus = Path(args.corpus).expanduser()
    manifest = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))
    langs = [x for x in args.langs.split(",") if x]
    items = [m for m in manifest if m.get("kind") == "ordinary" and m.get("lang") in langs]
    # interleave en / zh so a partial run covers both
    en = [m for m in items if m["lang"] == "en"]
    zh = [m for m in items if m["lang"] == "zh"]
    mixed: list[dict] = []
    for i in range(max(len(en), len(zh))):
        if i < len(en):
            mixed.append(en[i])
        if i < len(zh):
            mixed.append(zh[i])
    items = mixed[:args.limit] if args.limit else mixed

    engine = discover_engine()
    ok, why = engine.available()
    if not ok:
        print("STT unavailable:", why, file=sys.stderr)
        return 2

    rows: list[dict] = []
    for i, item in enumerate(items, 1):
        lang = "zh" if item["lang"] == "zh" else "en"
        runner = AgentRunner(live=args.live, min_idle=args.min_idle, mode=args.mode)
        loop = VoiceCommandLoop(
            ListHotkeys(["press"]),
            lambda path=item["wav"], lg=lang: AudioListenSession(
                engine, lambda: WavCapture(path, realtime=True), silence_ms=args.silence_ms,
                language=lg),
            runner, listen_timeout_s=60.0)
        # AudioListenSession takes language on the segmenter-agnostic daemon; pass it through
        started = time.perf_counter()
        events = loop.run(max_instructions=1)
        wall = (time.perf_counter() - started) * 1000.0
        transcript = next((e for e in events if e["kind"] == "transcript"), {})
        done = next((e for e in events if e["kind"] == "done"), {})
        outcome = loop.last
        raw = (outcome.raw if outcome is not None else {}) or {}
        steps = raw.get("steps") or []
        agent_wall = float(raw.get("wall_ms") or 0.0)
        elapsed = float(done.get("elapsed_ms") or 0.0)
        at = [round(float(s.get("at_ms") or 0.0), 1) for s in steps]
        spawn = max(0.0, elapsed - agent_wall) if agent_wall else None
        first_action = round(spawn + (at[0] if at else agent_wall), 1) if spawn is not None else None
        row = {
            "id": item["id"], "lang": lang, "ref": item["text"],
            "heard": transcript.get("text", ""), "stt_ms": transcript.get("stt_ms"),
            "end_to_transcript_ms": transcript.get("latency_ms"),
            "first_action_ms": first_action, "spawn_ms": round(spawn, 1) if spawn else None,
            "planner_ms": raw.get("planner_ms") or [],
            "planner_calls": raw.get("planner_calls", 0),
            "planner_network": raw.get("planner_network", False),
            "planner_backends": raw.get("planner_backends") or [],
            "plan_source": done.get("plan_source", ""),
            "status": done.get("status"), "steps": len(steps),
            "steps_verified": sum(1 for s in steps if s.get("verified")),
            "agent_wall_ms": round(agent_wall, 1),
            "wall_ms": round(wall, 1), "reason": (done.get("reason") or "")[:160],
        }
        rows.append(row)
        if args.pace > 0:
            time.sleep(args.pace)
        print(f"[{i}/{len(items)}] {item['id']} stt={row['stt_ms']} end->tr={row['end_to_transcript_ms']} "
              f"first={row['first_action_ms']} plan={row['plan_source']} calls={row['planner_calls']} "
              f"planner_ms={row['planner_ms']} status={row['status']} heard={row['heard']!r}", flush=True)

    payload = {
        "when": time.strftime("%Y-%m-%d %H:%M:%S"), "engine": getattr(engine, "name", "?"),
        "mode": args.mode, "live": args.live, "n": len(rows),
        "stages": {
            "stt_ms": stats([r["stt_ms"] for r in rows if r["stt_ms"] is not None]),
            "end_to_transcript_ms": stats([r["end_to_transcript_ms"] for r in rows
                                           if r["end_to_transcript_ms"] is not None]),
            "first_action_ms": stats([r["first_action_ms"] for r in rows
                                      if r["first_action_ms"] is not None]),
            "planner_ms": stats([m for r in rows for m in r["planner_ms"]]),
            "agent_wall_ms": stats([r["agent_wall_ms"] for r in rows]),
        },
        "planned_by_model": sum(1 for r in rows if r["plan_source"] == "model"),
        "planned_by_template": sum(1 for r in rows if r["plan_source"].startswith("template")),
        "unplanned": sum(1 for r in rows if r["status"] == "unplanned"),
        "done": sum(1 for r in rows if r["status"] == "done"),
        "rows": rows,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    print(json.dumps({k: payload[k] for k in ("n", "stages", "planned_by_model",
                                              "planned_by_template", "unplanned", "done")}, indent=2))
    print("written:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
