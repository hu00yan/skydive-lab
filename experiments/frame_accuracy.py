#!/usr/bin/env python3
"""Does the visual token budget cost you clicking accuracy?

Renders three synthetic desktops with a red target at known pixels, sends each
at several token budgets to several vision models, and measures both
time-to-first-byte and the pixel error of the returned click.
"""

from __future__ import annotations

import base64
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

FRAMES = Path("/tmp/skydive-frames")
SCENES = {
    "scene_a": (1032, 92, 148, 48),
    "scene_b": (180, 620, 148, 48),
    "scene_c": (640, 420, 96, 96),
}
BUDGETS = [256, 768, 2048]
MODELS = [
    "qwen/qwen3-vl-8b-instruct",
    "qwen/qwen3-vl-30b-a3b-instruct",
    "bytedance/ui-tars-1.5-7b",
]
PROMPT = ("Click the red button. Reply with exactly one line: "
          "act click X Y   where X Y are the button centre in picture pixels.")
SYSTEM = "You drive a desktop. Output only the line DSL, no prose, no code fences."


def scale_for(budget: int, w: int, h: int) -> float:
    return min(1.0, math.sqrt(budget / (math.ceil(w / 32) * math.ceil(h / 32))))


def render(scene: str, w: int, h: int, scale: float) -> tuple[Path, float]:
    out = Path(f"/tmp/skydive-frames/{scene}_{int(scale*100)}.jpg")
    if not out.exists():
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(FRAMES / f"{scene}.png"),
                        "-vf", f"scale={int(w*scale)}:-2", "-q:v", "4", str(out)], check=True)
    return out, scale


def call(model: str, path: Path, attempts: int = 4) -> dict:
    last = {}
    for i in range(attempts):
        r = _call_once(model, path)
        if "text" in r:
            r["attempts"] = i + 1
            return r
        last = r
        time.sleep(1.5 * (i + 1))
    last["attempts"] = attempts
    return last


def _call_once(model: str, path: Path) -> dict:
    b64 = base64.b64encode(path.read_bytes()).decode()
    body = json.dumps({
        "model": model, "max_tokens": 60, "temperature": 0, "stream": False,
        "reasoning": {"enabled": False},
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": [
                         {"type": "text", "text": PROMPT},
                         {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}]}],
    }).encode()
    req = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions", data=body,
                                 headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}",
                                          "content-type": "application/json"})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            data = json.load(r)
    except Exception as exc:  # noqa: BLE001
        detail = exc.read()[:200].decode("utf-8", "replace") if hasattr(exc, "read") else str(exc)
        return {"error": detail[:160], "ms": (time.perf_counter() - t0) * 1000}
    ms = (time.perf_counter() - t0) * 1000
    msg = (data.get("choices") or [{}])[0].get("message", {})
    text = msg.get("content") or ""
    usage = data.get("usage", {})
    return {"text": text.strip()[:80], "ms": ms, "ptok": usage.get("prompt_tokens"),
            "ctok": usage.get("completion_tokens")}


def parse_click(text: str):
    m = re.search(r"act\s+click\s+(-?\d+)\s+(-?\d+)", text)
    if m:
        return int(m.group(1)), int(m.group(2))
    nums = re.findall(r"-?\d+", text)
    return (int(nums[0]), int(nums[1])) if len(nums) >= 2 else None


def main() -> None:
    Path("results").mkdir(exist_ok=True)
    log = Path("results/frame-accuracy.jsonl")
    log.write_text("")
    results = []
    for scene, (bx, by, bw, bh) in SCENES.items():
        for budget in BUDGETS:
            scale = scale_for(budget, 1280, 800)
            path, _ = render(scene, 1280, 800, scale)
            truth = ((bx + bw / 2) * scale, (by + bh / 2) * scale)
            for model in MODELS:
                r = call(model, path)
                row = {"scene": scene, "budget": budget, "scale": round(scale, 3),
                       "model": model, **r}
                if "text" in r:
                    hit = parse_click(r["text"])
                    row["click"] = hit
                    row["err_px"] = (round(math.dist(hit, truth), 1)
                                     if hit else None)
                    row["truth"] = [round(v, 1) for v in truth]
                results.append(row)
                with log.open("a") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                print(json.dumps(row, ensure_ascii=False), flush=True)
    Path("results").mkdir(exist_ok=True)
    out = Path("results/frame-accuracy.json")
    out.write_text(json.dumps(results, indent=1))
    print(f"\nwrote {out}")


if __name__ == "__main__":
    sys.exit(main())
