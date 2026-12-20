#!/usr/bin/env python3
"""Is the click reliable? Same frame, same model, repeated.

Reports per-scene error across repeats, because a single lucky sample made an
earlier run of this experiment look far better than it is.
"""
import base64, json, math, os, re, sys, time, urllib.request
from pathlib import Path

MODELS = ["bytedance/ui-tars-1.5-7b", "deepseek/deepseek-v4.1-flash-1214",
          "mistralai/mistral-5-nano"]
SCENES = {"scene_a": (1032, 92, 148, 48), "scene_b": (180, 620, 148, 48),
          "scene_c": (640, 420, 96, 96), "scene_d": None}
SCENE_D_TRUTH = {"small": (248, 248)}
REPEATS = 3
PROMPT = "Click the red button. Reply with exactly one line: act click X Y  (picture pixels)."
SYSTEM = "You drive a desktop. Output only the line DSL."


def truth_for(scene: str):
    if SCENES[scene] is None:
        return SCENE_D_TRUTH["small"]
    bx, by, bw, bh = SCENES[scene]
    return (bx + bw / 2, by + bh / 2)


def call(model: str, path: Path) -> dict:
    b64 = base64.b64encode(path.read_bytes()).decode()
    body = json.dumps({"model": model, "max_tokens": 900, "temperature": 0,
                       "messages": [{"role": "system", "content": SYSTEM},
                                    {"role": "user", "content": [
                                        {"type": "text", "text": PROMPT},
                                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}]}]}).encode()
    for i in range(6):
        req = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions", data=body,
                                     headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}",
                                              "content-type": "application/json"})
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                d = json.load(r)
            msg = (d.get("choices") or [{}])[0].get("message", {})
            return {"text": (msg.get("content") or "").strip()[:80],
                    "ms": (time.perf_counter() - t0) * 1000, "attempts": i + 1}
        except Exception as exc:  # noqa: BLE001
            if i == 5:
                return {"error": str(exc)[:100], "attempts": i + 1}
            time.sleep(1.5 * (i + 1))
    return {}


def main():
    Path("results").mkdir(exist_ok=True)
    rows = []
    for scene in ["scene_a", "scene_b", "scene_c", "scene_d"]:
        path = Path(f"/tmp/skydive-frames/{scene}.jpg")
        tx, ty = truth_for(scene)
        for model in MODELS:
            for rep in range(REPEATS):
                r = call(model, path)
                row = {"scene": scene, "model": model, "rep": rep, "truth": [tx, ty], **r}
                if "text" in r:
                    m = re.search(r"act\s+click\s+(-?\d+)[\s,]+(-?\d+)", r["text"] or "")
                    nums = re.findall(r"-?\d+", r["text"] or "")
                    if m:
                        hit = (int(m.group(1)), int(m.group(2)))
                    elif len(nums) >= 2:
                        hit = (int(nums[0]), int(nums[1]))
                    else:
                        hit = None
                    row["click"] = hit
                    row["err_px"] = round(math.dist(hit, (tx, ty)), 1) if hit else None
                rows.append(row)
                with open("results/stability.jsonl", "a") as fh:
                    fh.write(json.dumps(row) + "\n")
                print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
