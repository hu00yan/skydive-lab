#!/usr/bin/env python3
"""Does routing cheap-vs-strong actually pay?

Three strategies over the same tasks:
  always_cheap  - deepseek-v4.1-flash for everything
  always_big    - gemini-helium for everything
  routed        - a decision model labels EASY/HARD from the text alone,
                  then cheap or big handles it
Reports per-task click error, latency, and cost from real usage numbers.
"""

from __future__ import annotations

import base64
import json
import math
import os
import re
import time
import urllib.request
from pathlib import Path

CHEAP = "deepseek/deepseek-v4.1-flash-1214"
BIG = "google/gemini-helium"
ROUTER = "mistralai/mistral-5-nano"
PRICE = {CHEAP: (0.03, 0.60), BIG: (1.50, 7.50), ROUTER: (0.05, 0.15)}
SYSTEM = "You drive a desktop. Output only the line DSL, no prose, no code fences."

TASKS = [
    {"id": "t1", "frame": "scene_a", "ask": "Click the red button.",
     "truth": (1106, 116), "expect": "EASY"},
    {"id": "t2", "frame": "scene_d", "ask": "Click the smaller of the two red buttons.",
     "truth": (248, 248), "expect": "HARD"},
    {"id": "t3", "frame": "scene_d", "ask": "Click the red button on the right.",
     "truth": (974, 624), "expect": "EASY"},
]
ROUTER_PROMPT = ("Decide if this desktop request needs multi-step reasoning or comparison "
                 "over the screen (HARD) or a single obvious target (EASY).\n"
                 "Answer with one word: EASY or HARD.\n\nRequest: ")


def post(model: str, messages: list, max_tokens: int = 300) -> dict:
    body = json.dumps({"model": model, "max_tokens": max_tokens, "temperature": 0,
                       "messages": messages}).encode()
    req = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions", data=body,
                                 headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}",
                                          "content-type": "application/json"})
    t0 = time.perf_counter()
    for attempt in range(8):
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                d = json.load(resp)
            msg = (d.get("choices") or [{}])[0].get("message", {})
            u = d.get("usage", {})
            return {"text": (msg.get("content") or "").strip(),
                    "ms": (time.perf_counter() - t0) * 1000,
                    "in_tok": u.get("prompt_tokens", 0), "out_tok": u.get("completion_tokens", 0)}
        except Exception as exc:  # noqa: BLE001
            if attempt == 7:
                return {"error": str(exc)[:120], "ms": (time.perf_counter() - t0) * 1000}
            time.sleep(1.2 * (attempt + 1))
    return {}


def img_b64(name: str) -> str:
    return base64.b64encode(Path(f"/tmp/skydive-frames/{name}.jpg").read_bytes()).decode()


def parse_click(text: str):
    m = re.search(r"act\s+click\s+(-?\d+)[\s,]+(-?\d+)", text or "")
    if m:
        return int(m.group(1)), int(m.group(2))
    nums = re.findall(r"-?\d+", text or "")
    return (int(nums[0]), int(nums[1])) if len(nums) >= 2 else None


def run_task(task: dict, model: str) -> dict:
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": [
                    {"type": "text", "text": task["ask"] + "  Reply with one line: act click X Y"},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64(task['frame'])}"}}]}]
    r = post(model, messages)
    out = {**r, "model": model}
    if "text" in r:
        hit = parse_click(r["text"])
        out["click"] = hit
        out["err_px"] = round(math.dist(hit, task["truth"]), 1) if hit else None
        pin, pout = PRICE[model]
        out["usd"] = (r["in_tok"] * pin + r["out_tok"] * pout) / 1e6
    return out


def main() -> None:
    Path("results").mkdir(exist_ok=True)
    rows = []
    for task in TASKS:
        r = post(ROUTER, [{"role": "user", "content": ROUTER_PROMPT + task["ask"]}], max_tokens=8)
        label = "HARD" if "HARD" in (r.get("text") or "").upper() else "EASY"
        rp = PRICE[ROUTER]
        router_usd = (r.get("in_tok", 0) * rp[0] + r.get("out_tok", 0) * rp[1]) / 1e6
        for strategy, pick in (("always_cheap", CHEAP), ("always_big", BIG),
                               ("routed", BIG if label == "HARD" else CHEAP)):
            res = run_task(task, pick)
            row = {"task": task["id"], "strategy": strategy, "router_label": label,
                   "expected": task["expect"], "routed_model": pick, **res,
                   "usd": res.get("usd", 0) + (router_usd if strategy == "routed" else 0),
                   "ms": res.get("ms", 0) + (r.get("ms", 0) if strategy == "routed" else 0)}
            rows.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
    Path("results/composition.json").write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()
