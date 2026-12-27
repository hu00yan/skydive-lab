#!/usr/bin/env python3
"""Hotkey -> microphone -> pill -> done, end to end, with nobody at the keyboard.

Drives the real `tools/skydive` voice loop:

1. start `python -m harness.voice_command listen --min-idle 0` (HUD on)
2. post a synthetic ctrl+alt+space press (CGEvent), which the Carbon hotkey
   helper receives like a physical one
3. speak the instruction out loud (`say`), so the microphone really hears it
4. wait for the loop's "heard:" / "done:" lines, grab a screenshot of the pill
5. SIGHUP/SIGINT the loop and release the speaker volume it raised

    python3 experiments/voice_hotkey_smoke.py [--text "..."] [--out FILE]
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SHOTS = ROOT / "results/voice-hotkey-shots"


def _volume(value: int | None = None) -> int | None:
    if value is None:
        out = subprocess.run(["osascript", "-e", "output volume of (get volume settings)"],
                             capture_output=True, text=True).stdout.strip()
        return int(out) if out.isdigit() else None
    subprocess.run(["osascript", "-e", f"set volume output volume {int(value)}"],
                   capture_output=True, text=True)
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="voice_hotkey_smoke.py")
    parser.add_argument("--text", default="TextEdit, New Document, Type Hello from Skydive.")
    parser.add_argument("--combo", default="ctrl+alt+space")
    parser.add_argument("--out", default=str(ROOT / "results/voice-hotkey-smoke.json"))
    parser.add_argument("--volume", type=int, default=55)
    parser.add_argument("--no-say", action="store_true", help="do not play TTS (already speaking)")
    parser.add_argument("--startup", type=float, default=2.5)
    parser.add_argument("--timeout", type=float, default=60.0)
    args = parser.parse_args(argv)

    from harness.driver_macos import CtypesEvents

    started = time.perf_counter()
    env = dict(os.environ)
    proc = subprocess.Popen(
        [sys.executable, "-m", "harness.voice_command", "listen", "--min-idle", "0"],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    lines: list[tuple[float, str]] = []

    def reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.append((time.perf_counter(), line.rstrip("\n")))

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()

    def wait_for(needle: str, timeout: float) -> tuple[float, str] | None:
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            for at, line in list(lines):
                if needle in line:
                    return at, line
            time.sleep(0.01)
        return None

    time.sleep(args.startup)
    t_press = time.perf_counter()
    press = CtypesEvents().key(args.combo)

    time.sleep(0.8)
    old_volume = _volume()
    if old_volume is not None and old_volume < args.volume:
        _volume(args.volume)
    try:
        if not args.no_say:
            subprocess.run(["say", "-v", "Samantha", args.text], check=False)
        t_said = time.perf_counter()
        heard = wait_for("heard:", args.timeout)
        shot = None
        done = None
        deadline = time.perf_counter() + args.timeout
        while time.perf_counter() < deadline and done is None:
            for at, line in list(lines):
                if line.startswith(("done:", "failed:", "unplanned:", "error:")):
                    done = (at, line)
                    break
            time.sleep(0.02)
        if done is not None:
            SHOTS.mkdir(parents=True, exist_ok=True)
            shot = SHOTS / f"pill-{time.strftime('%Y%m%d-%H%M%S')}.png"
            subprocess.run(["screencapture", "-x", str(shot)], check=False)
            time.sleep(0.3)
            if shot.exists() and shot.stat().st_size == 0:
                shot = None
        else:
            shot = None
    finally:
        if old_volume is not None:
            _volume(old_volume)
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        thread.join(timeout=2)

    result = {
        "when": time.strftime("%Y-%m-%d %H:%M:%S"),
        "combo": args.combo, "press": press, "text": args.text,
        "startup_ms": round((t_press - started) * 1000.0, 1),
        "press_to_heard_ms": (round((heard[0] - t_press) * 1000.0, 1) if heard else None),
        "press_to_done_ms": (round((done[0] - t_press) * 1000.0, 1) if done else None),
        "heard": heard[1] if heard else None,
        "done": done[1] if done else None,
        "screenshot": str(shot) if shot else None,
        "lines": [{"at_ms": round((at - started) * 1000.0, 1), "line": line} for at, line in lines],
        "ok": bool(heard and done and done[1].startswith("done:")),
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print(json.dumps({k: result[k] for k in ("ok", "press_to_heard_ms", "press_to_done_ms",
                                             "heard", "done", "screenshot")}, indent=2))
    print(f"written: {out}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
