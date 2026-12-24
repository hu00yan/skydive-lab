#!/usr/bin/env python3
"""Test 3: swap a sub-1B GUI VLA onto the on-device 51-letter contract.

Frozen protocol (docs/benchmarks.md, committed before the download): the same
visible-window candidate list, the same instruction and the same pins as the
`ondevice` arm; the model answers one candidate letter or `none`, greedy.
Latency is request-to-answer wall time.

    python3 experiments/policy_vla.py --model ~/.capy/work/deixis-eval/model --run
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from experiments import policy_wide as pw  # noqa: E402
from harness import candidates as cand_mod  # noqa: E402
from harness.pins import resolve  # noqa: E402
from harness.skyfall import model_ids, prefix_lines  # noqa: E402

OUT = ROOT / "results/policy-vla.json"

SYSTEM = ("You pick the UI element for the next step of a task. Elements of the "
          "frontmost screen, one per line as id role \"label\":\n{lines}\n"
          "If no listed element fits the task, answer none.\n"
          "Reply with only the element id (a single letter), or none.")


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    return round(values[min(len(values) - 1, int(round(q * (len(values) - 1))))], 1)


def parse_letter(reply: str, ids: list[str]) -> tuple[int | None, bool]:
    """(candidate position, parsed). `none` is position None with parsed=True."""
    token = (reply or "").strip().split()[0] if (reply or "").strip() else ""
    token = token.strip(".,;:!?\"'`()[]{}")
    if token.lower() == "none":
        return None, True
    if len(token) == 1:
        for i, letter in enumerate(ids):
            if token == letter:
                return i, True
    return None, False


def run(model_dir: str, max_new_tokens: int = 8) -> dict:
    import torch
    from transformers import AutoModelForMultimodalLM, AutoProcessor

    payload = json.loads(pw.TREES.read_text())
    pins_payload = json.loads(pw.PINS.read_text())
    env = pw.Env(payload, pins_payload)

    load_started = time.perf_counter()
    processor = AutoProcessor.from_pretrained(model_dir)
    model = AutoModelForMultimodalLM.from_pretrained(
        model_dir, device_map="auto", dtype=torch.bfloat16).eval()
    load_ms = round((time.perf_counter() - load_started) * 1000)

    ids = model_ids()
    rows = []
    try:
        for step in pw.STEPS:
            pin = env.pins[step["id"]]
            check = resolve(pin, env.trees[pin.window])
            row = {"step": step["id"], "family": step["family"],
                   "truth": f"{pin.role}:{pin.label}",
                   "pin_ok": check["ok"]}
            if not check["ok"]:
                row.update(landed=False, err_px=None, ms=0.0, reply="",
                           note=f"pin not verifiable: {check['why']}")
                rows.append(row)
                continue
            cands = env.candidates(step["id"], "visible").truncate(51)
            nodes = cands.nodes
            elements = cand_mod.as_elements(nodes)
            lines = prefix_lines([(ids[i], e.role, e.label)
                                  for i, e in enumerate(elements)])
            messages = [{"role": "system", "content": SYSTEM.format(lines=lines)},
                        {"role": "user", "content": step["ask"]}]
            inputs = processor.apply_chat_template(
                messages, add_generation_prompt=True, tokenize=True, return_dict=True,
                return_tensors="pt", enable_thinking=False)
            inputs = {k: (v.to(model.device) if hasattr(v, "to") else v)
                      for k, v in inputs.items()}
            started = time.perf_counter()
            with torch.inference_mode():
                output = model.generate(**inputs, max_new_tokens=max_new_tokens,
                                        do_sample=False)
            ms = (time.perf_counter() - started) * 1000
            reply = processor.decode(output[0, inputs["input_ids"].shape[-1]:],
                                     skip_special_tokens=True)
            pos, parsed = parse_letter(reply, ids)
            truth = check["node"]
            if not parsed:
                row.update(landed=False, err_px=None, ms=round(ms, 1), reply=reply,
                           note="reply is not a candidate letter")
            elif pos is None:
                row.update(landed=False, err_px=None, ms=round(ms, 1), reply=reply,
                           note="answered none")
            else:
                chosen = nodes[pos]
                same = (chosen.path == pin.path and chosen.role == pin.role
                        and (pin.ignore_label or chosen.label == pin.label))
                err = 0.0 if same else round(
                    ((chosen.cx - truth.cx) ** 2 + (chosen.cy - truth.cy) ** 2) ** 0.5, 1)
                row.update(landed=same, err_px=err, ms=round(ms, 1), reply=reply,
                           chosen=f"{chosen.role}:{chosen.label}")
            rows.append(row)
            print(f"{step['id']:<24} {'OK ' if row['landed'] else 'x  '} "
                  f"{row['ms']:7.1f} ms  reply={row['reply']!r}", flush=True)
    finally:
        del model

    wrong = [r for r in rows if r.get("err_px") not in (None, 0.0)]
    ms = [r["ms"] for r in rows if r.get("pin_ok")]
    summary = {
        "arm": "vla", "scope": "visible", "n": len(rows),
        "landed": sum(1 for r in rows if r["landed"]),
        "wrong_grounded": len(wrong),
        "err_px_max": max((r["err_px"] for r in wrong), default=0.0),
        "declined": sum(1 for r in rows if r["landed"] is False and r.get("err_px") is None),
        "calls_total": sum(1 for r in rows if r.get("pin_ok")),
        "ms_p50": pct(ms, 0.5), "ms_p95": pct(ms, 0.95),
        "ms_max": max(ms, default=0.0),
    }
    return {"evaluated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "basis": "snapshot", "model": model_dir, "model_load_ms": load_ms,
            "contract": "51-letter candidate list, greedy reply, none allowed",
            "gate": {"landed_min": 19, "wrong_max": 0, "p95_ms_max": 224},
            "summary": summary, "rows": rows}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--max-new-tokens", type=int, default=8)
    args = ap.parse_args()
    if not args.run:
        ap.print_help()
        return 2
    out = run(args.model, args.max_new_tokens)
    OUT.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out["summary"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
