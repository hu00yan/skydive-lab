#!/usr/bin/env python3
"""One real human press + one real spoken sentence through the voice loop.

Nobody has to sit and watch: run this, press the hotkey once, say the sentence
it prints, and it writes the log when the task finishes (or after the timeout).

    SKYFALL_STT=groq SKYFALL_GROQ_PROXY=http://127.0.0.1:7890 \
        python3 experiments/voice_human_check.py

It is the same loop `tools/skydive` runs (hotkey helper -> mic -> endpoint ->
whisper -> planner -> agent -> pill). What is different from the synthetic
smoke (`experiments/voice_hotkey_smoke.py`) is what feeds it: a physical key
down on the keyboard (CGEventTap, real event) and a human voice in the room
microphone, not a CGEvent + `say`.

Log: results/voice-human.json; screenshot of the pill on `done`:
results/voice-human-shots/. The record carries `"source": "human"` for the one
run of this script, so a table can tell it apart from every synthetic number.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.skyfall_audio import discover_engine, mic_status  # noqa: E402
from harness.voice_command import (AgentRunner, AudioListenSession, HotkeyProcess,  # noqa: E402
                                   MicCapture, VoiceCommandLoop, ensure_hotkey_binary)

DEFAULT_SENTENCE = "TextEdit, new document, type hello from skydive"
SHOTS = ROOT / "results/voice-human-shots"


def summarize_events(pressed: list[float], events: list[dict], *, reference: str,
                     engine: str, combo: str, screenshot: str | None = None) -> dict:
    """Latency row for one human run: press (perf_counter) -> speech end ->
    transcript -> first action -> done. All event `at` values are perf_counter."""
    transcript = next((e for e in events if e.get("kind") == "transcript"), None)
    done = next((e for e in events if e.get("kind") == "done"), None)
    row: dict = {"when": time.strftime("%Y-%m-%d %H:%M:%S"), "source": "human",
                 "engine": engine, "combo": combo, "reference": reference,
                 "pressed": bool(pressed),
                 "heard": transcript.get("text") if transcript else None,
                 "stt_ms": transcript.get("stt_ms") if transcript else None,
                 "status": done.get("status") if done else None,
                 "plan_source": done.get("plan_source") if done else None,
                 "summary": done.get("summary") if done else None,
                 "screenshot": screenshot}
    if pressed and transcript is not None:
        tr_at = transcript.get("at")
        latency_ms = transcript.get("latency_ms") or 0.0
        speech_end = tr_at - latency_ms / 1000.0
        row["press_to_speech_end_ms"] = round((speech_end - pressed[0]) * 1000.0, 1)
        row["speech_end_to_transcript_ms"] = latency_ms
        row["press_to_transcript_ms"] = round((tr_at - pressed[0]) * 1000.0, 1)
    if pressed and done is not None:
        row["transcript_to_first_action_ms"] = done.get("elapsed_ms")
        row["press_to_done_ms"] = round((done.get("at") - pressed[0]) * 1000.0, 1)
    return row


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="voice_human_check.py")
    parser.add_argument("--text", default=DEFAULT_SENTENCE,
                        help="the sentence to say (printed; the reference)")
    parser.add_argument("--language", default="auto",
                        help="STT language hint: auto (default), en, zh")
    parser.add_argument("--combo", default="ctrl+alt+space")
    parser.add_argument("--mode", default="cloud")
    parser.add_argument("--provider", default="antseed,magpie")
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--out", default=str(ROOT / "results/voice-human.json"))
    parser.add_argument("--no-hud", action="store_true")
    args = parser.parse_args(argv)

    engine = discover_engine()
    ok, why = engine.available()
    if not ok:
        print("STT unavailable:", why, file=sys.stderr)
        return 2
    parts = args.combo.split("+")
    hotkeys = HotkeyProcess(ensure_hotkey_binary(), key=parts[-1], mods=",".join(parts[:-1]))
    runner = AgentRunner(live=True, min_idle=0, mode=args.mode, provider=args.provider)
    make_session = lambda: AudioListenSession(engine, MicCapture, language=args.language)  # noqa: E731
    events: list[dict] = []

    def emit(event: dict) -> None:
        events.append(event)
        print(f"  {event.get('kind')}: {event.get('text') or event.get('summary') or event.get('reason') or ''}",
              flush=True)

    loop = VoiceCommandLoop(hotkeys, make_session, runner, emit=emit, listen_timeout_s=args.timeout)

    print(f"STT engine: {engine.name}; microphone: {mic_status()}")
    print(f"\n  Press {args.combo} once, then say:\n      \"{args.text}\"\n  (pause when done; the pill shows the transcript and the result)\n",
          flush=True)

    import threading
    thread = threading.Thread(target=loop.run, kwargs={"max_instructions": 1}, daemon=True)
    thread.start()
    started = time.perf_counter()
    while thread.is_alive() and time.perf_counter() - started < args.timeout:
        time.sleep(0.1)

    pressed = list(getattr(hotkeys, "presses_mono", []))
    done = next((e for e in events if e["kind"] == "done"), None)
    shot = None
    if done is not None and done.get("status") == "done":
        SHOTS.mkdir(parents=True, exist_ok=True)
        shot = SHOTS / f"pill-{time.strftime('%Y%m%d-%H%M%S')}.png"
        subprocess.run(["screencapture", "-x", str(shot)], check=False)
        if shot.exists() and shot.stat().st_size == 0:
            shot = None
    row = summarize_events(pressed, events, reference=args.text, engine=engine.name,
                           combo=args.combo, screenshot=str(shot) if shot else None)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"rows": [row], "events": events}, indent=2, ensure_ascii=False))
    print(json.dumps({k: row[k] for k in row if k not in ("summary",)}, indent=2))
    print("written:", out)
    return 0 if row.get("status") == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
