#!/usr/bin/env python3
"""Split the 17 hybrid model calls into prefill vs candidate scoring.

The on-device decision is one warm session: the candidate-list prefix is
prefilled once per app (then cloned), the task suffix is prefilled per call,
and `run_text_scoring` scores the 51+1 candidate ids. This script times those
three phases separately on the frozen 36-step snapshot, over exactly the
steps the hybrid sends to the model (the pruner declined).

    python3 experiments/policy_split.py --run
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from experiments import policy_wide as pw  # noqa: E402
from harness import candidates as cand_mod  # noqa: E402
from harness.skyfall import (SkyfallModel, model_ids, prefix_lines, prefix_text,  # noqa: E402
                             suffix_text)

OUT = ROOT / "results/policy-split.json"


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    return round(values[min(len(values) - 1, int(round(q * (len(values) - 1))))], 1)


def timed_decide(model: SkyfallModel, task: str, elements) -> dict:
    ids = model_ids()
    order = list(range(len(elements)))[:len(ids)]
    candidates = [(ids[pos], elements[i].role, elements[i].label)
                  for pos, i in enumerate(order)]
    prefix = prefix_text(prefix_lines(candidates))
    targets = [c[0] for c in candidates] + ["none"]

    cached = (model._base.get("decide:key") == ("decide", hash(prefix)))
    t0 = time.perf_counter()
    base = model._prepared("decide", prefix)
    t_prefix = time.perf_counter()
    session = base.clone()
    t_clone = time.perf_counter()
    session.run_prefill([suffix_text(task)])
    t_suffix = time.perf_counter()
    responses = session.run_text_scoring(targets)
    scores = [float(s) for s in responses.scores]
    t_score = time.perf_counter()
    session.close()
    if len(scores) != len(targets):
        raise RuntimeError(f"scored {len(scores)} of {len(targets)} targets")
    return {"prefix_ms": round((t_prefix - t0) * 1000, 2),
            "clone_ms": round((t_clone - t_prefix) * 1000, 2),
            "suffix_ms": round((t_suffix - t_clone) * 1000, 2),
            "score_ms": round((t_score - t_suffix) * 1000, 2),
            "total_ms": round((t_score - t0) * 1000, 2),
            "targets": len(targets), "prefix_cached": cached}


def run(payload: dict, pins_payload: dict, model_path: str, cache: str) -> dict:
    env = pw.Env(payload, pins_payload)
    called = []
    for step in pw.STEPS:
        cands = env.candidates(step["id"], "visible")
        index, _ms, _detail = pw.pruner_pick(step["ask"], cands)
        if index is None:
            called.append(step)

    model = SkyfallModel(model_path, cache_dir=cache)
    rows = []
    try:
        for step in called:
            cands = env.candidates(step["id"], "visible")
            shown = cands.truncate(51)
            row = timed_decide(model, step["ask"], cand_mod.as_elements(shown.nodes))
            row.update({"step": step["id"], "family": step["family"],
                        "candidates": len(shown.nodes)})
            rows.append(row)
            print(f"{step['id']:<24} n={row['targets']:>2} total={row['total_ms']:6.1f} "
                  f"prefix={row['prefix_ms']:6.1f} suffix={row['suffix_ms']:5.1f} "
                  f"score={row['score_ms']:5.1f}", flush=True)
    finally:
        model.close()

    totals = {k: round(sum(r[k] for r in rows), 2)
              for k in ("total_ms", "prefix_ms", "clone_ms", "suffix_ms", "score_ms")}
    out = {
        "evaluated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "basis": "snapshot", "n_calls": len(rows), "totals": totals,
        "shares_pct": {k: round(100.0 * totals[k] / totals["total_ms"], 1)
                       for k in ("prefix_ms", "suffix_ms", "score_ms")},
        "median_ms": {k: pct([r[k] for r in rows], 0.5)
                      for k in ("total_ms", "prefix_ms", "suffix_ms", "score_ms")},
        "warm_median_ms": {
            k: pct([r[k] for r in rows if r["prefix_cached"]], 0.5)
            for k in ("total_ms", "prefix_ms", "suffix_ms", "score_ms")},
        "rows": rows,
    }
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--model", default=str(pw.DEFAULT_MODEL))
    ap.add_argument("--cache", default=str(pw.CACHE))
    args = ap.parse_args()
    if not args.run:
        ap.print_help()
        return 2
    payload = json.loads(pw.TREES.read_text())
    pins_payload = json.loads(pw.PINS.read_text())
    out = run(payload, pins_payload, args.model, args.cache)
    OUT.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps({k: out[k] for k in ("totals", "shares_pct", "median_ms",
                                          "warm_median_ms")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
