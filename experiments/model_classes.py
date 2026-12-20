#!/usr/bin/env python3
"""Current-gen model classes on the same grounding task.

Classes: mainstream multimodal, omni/realtime-capable, and cheap decision models.
Measures click error (px) and time-to-first-token at 768 and 2048 visual tokens.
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
SCENES = {"scene_a": (1032, 92, 148, 48), "scene_b": (180, 620, 148, 48), "scene_c": (640, 420, 96, 96)}
BUDGETS = [768, 2048]
MODELS = {
    "multimodal": ["google/gemini-helium", "meta/muse-glimmer-1.5",
                   "deepseek/deepseek-v4.1-flash-1214", "mistralai/mistral-5-flash"],
    "omni_realtime": ["qwen/qwen3.8-omni-flash"],
    "decision": ["mistralai/mistral-5-nano", "qwen/qwen4-35b-a3b"],
}
PROMPT = ("Click the red button. Reply with exactly one line: "
          "act click X Y   where X Y are the button centre in picture pixels.")
SYSTEM = "You drive a desktop. Output only the line DSL, no prose, no code fences."


def scale_for(budget: int, w: int, h: int) -> float:
    return min(1.0, math.sqrt(budget / (math.ceil(w / 32) * math.ceil(h / 32))))


def render(scene: str, w: int, h: int, scale: float) -> Path:
    out = Path(f"/tmp/skydive-frames/{scene}_{int(scale*100)}.jpg")
    if not out.exists():
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(FRAMES / f"{scene}.png"),
                        "-vf", f"scale={int(w*scale)}:-2", "-q:v", "4", str(out)], check=True)
    return out


def call(model: str, path: Path, attempts: int = 8) -> dict:
    b64 = base64.b64encode(path.read_bytes()).decode()
    body = json.dumps({
        "model": model, "max_tokens": 400, "temperature": 0, "stream": True,
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": [
                         {"type": "text", "text": PROMPT},
                         {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}]}],
    }).encode()
    last: dict = {}
    for i in range(attempts):
        req = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions", data=body,
                                     headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}",
                                              "content-type": "application/json"})
        t0 = time.perf_counter()
        try:
            text, ttft = "", None
            with urllib.request.urlopen(req, timeout=120) as resp:
                for raw in resp:
                    line = raw.decode().strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        delta = json.loads(payload)["choices"][0]["delta"]
                    except Exception:  # noqa: BLE001
                        continue
                    piece = delta.get("content") or ""
                    if piece:
                        if ttft is None:
                            ttft = (time.perf_counter() - t0) * 1000
                        text += piece
            return {"text": text.strip()[:80], "ttft_ms": ttft,
                    "total_ms": (time.perf_counter() - t0) * 1000, "attempts": i + 1}
        except Exception as exc:  # noqa: BLE001
            detail = exc.read()[:160].decode("utf-8", "replace") if hasattr(exc, "read") else str(exc)
            last = {"error": detail[:150], "attempts": i + 1}
            time.sleep(1.2 * (i + 1))
    return last


def parse_click(text: str):
    m = re.search(r"act\s+click\s+(-?\d+)[\s,]+(-?\d+)", text)
    if m:
        return int(m.group(1)), int(m.group(2))
    nums = re.findall(r"-?\d+", text or "")
    return (int(nums[0]), int(nums[1])) if len(nums) >= 2 else None


def main() -> None:
    Path("results").mkdir(exist_ok=True)
    log = Path("results/model-classes.jsonl")
    log.write_text("")
    for cls, models in MODELS.items():
        for model in models:
            for budget in BUDGETS:
                for scene, (bx, by, bw, bh) in SCENES.items():
                    scale = scale_for(budget, 1280, 800)
                    path = render(scene, 1280, 800, scale)
                    truth = ((bx + bw / 2) * scale, (by + bh / 2) * scale)
                    r = call(model, path)
                    row = {"class": cls, "model": model, "budget": budget, "scene": scene, **r}
                    if "text" in r:
                        hit = parse_click(r["text"])
                        row["truth"] = [round(v, 1) for v in truth]
                        row["click"] = hit
                        row["err_px"] = round(math.dist(hit, truth), 1) if hit else None
                    with log.open("a") as fh:
                        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                    print(json.dumps(row, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    sys.exit(main())
