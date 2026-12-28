#!/usr/bin/env python3
"""Measure the deterministic intent grammar over the collected corpora.

    python3 experiments/intent_grammar_eval.py
    python3 experiments/intent_grammar_eval.py --json results/intent-grammar/coverage.json

Corpora (all already in the repo, no new collection):
  tasks36  - results/skyfall-live-eval/tasks36.json (task tag stripped)
  macbench - 62 prompts recorded in results/macbench-*.json
  voice    - transcripts recorded in results/voice-demo.json

For each corpus it reports how many instructions the zero-model path resolves
(instant grammar alone, and instant + the templates in TemplatePlanner) and
checks the negative set in results/intent-grammar/negatives.json for false
matches. Baseline numbers (`before`) were measured on main at e6960bb; pass
--baseline-json to compare against a stored run instead.
"""

from __future__ import annotations

import argparse
import glob
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness import instant  # noqa: E402
from harness.skyfall_agent import TemplatePlanner  # noqa: E402

BASELINE = {
    "tasks36": {"n": 35, "instant": 1, "deterministic": 5},
    "macbench": {"n": 62, "instant": 0, "deterministic": 0},
    "voice": {"n": 4, "instant": 0, "deterministic": 4},
}


def _strip_task_tag(instruction: str) -> str:
    return re.sub(r"^skylive\s+\S+:\s*", "", instruction.strip(), flags=re.I)


def load_corpora() -> dict[str, list[dict]]:
    tasks = json.loads((ROOT / "results/skyfall-live-eval/tasks36.json").read_text())["tasks"]
    tasks36 = [{"id": t["id"], "instruction": _strip_task_tag(t["instruction"])} for t in tasks]

    prompts: dict[str, str] = {}
    for path in sorted(glob.glob(str(ROOT / "results/macbench-*.json"))):
        try:
            data = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            continue
        rows = data.get("results") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, dict) and row.get("prompt_used") and row.get("id"):
                prompts[row["id"]] = row["prompt_used"]
    macbench = [{"id": k, "instruction": prompts[k]} for k in sorted(prompts)]

    voice_rows = json.loads((ROOT / "results/voice-demo.json").read_text())["tasks"]
    voice = [{"id": t.get("name", str(i)), "instruction": t.get("transcript", "")}
             for i, t in enumerate(voice_rows)]
    return {"tasks36": tasks36, "macbench": macbench, "voice": voice}


def measure(corpus: list[dict], strict: bool = True) -> dict:
    rows = []
    tp = TemplatePlanner(strict=strict)
    for item in corpus:
        ins = item["instruction"]
        p_inst = instant.plan(ins, state=instant.State(), now=0.0, platform="macos", persist=False)
        p_all = tp.plan(ins)
        rows.append({
            "id": item["id"], "instruction": ins,
            "instant": p_inst is not None,
            "deterministic": p_all is not None,
            "source": p_all.source if p_all is not None else "unplanned",
            "steps": [(s.action, s.target or s.text or s.app) for s in p_all.steps]
            if p_all is not None else [],
        })
    return {
        "n": len(corpus),
        "instant": sum(r["instant"] for r in rows),
        "deterministic": sum(r["deterministic"] for r in rows),
        "hits": [r for r in rows if r["deterministic"]],
        "rows": rows,
    }


def negatives(strict: bool = True) -> dict:
    spec = json.loads((ROOT / "results/intent-grammar/negatives.json").read_text())
    tp = TemplatePlanner(strict=strict)
    false_matches = []
    checked = 0
    for group, phrases in spec.items():
        if not isinstance(phrases, list) or group == "unit_words_existing":
            continue
        for phrase in phrases:
            checked += 1
            plan = tp.plan(phrase)
            if plan is not None:
                false_matches.append({
                    "group": group, "phrase": phrase, "source": plan.source,
                    "steps": [(s.action, s.target or s.text or s.app) for s in plan.steps]})
    return {"checked": checked, "false_matches": false_matches}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", default=str(ROOT / "results/intent-grammar/coverage.json"))
    ap.add_argument("--baseline-json", default="")
    args = ap.parse_args()

    baseline = BASELINE
    if args.baseline_json:
        baseline = json.loads(Path(args.baseline_json).read_text()).get("before", BASELINE)

    corpora = load_corpora()
    out: dict = {"before": baseline, "after": {}, "negatives": {}}
    for name, corpus in corpora.items():
        result = measure(corpus)
        after = {k: result[k] for k in ("n", "instant", "deterministic")}
        out["after"][name] = {**after, "hits": [
            {"id": h["id"], "source": h["source"], "instruction": h["instruction"]}
            for h in result["hits"]]}
        before = baseline.get(name, {})
        print(f"{name}: n={result['n']} instant {result['instant']}/{result['n']} "
              f"deterministic {result['deterministic']}/{result['n']} "
              f"(before {before.get('deterministic', '?')}/{before.get('n', '?')})")
        for hit in result["hits"]:
            print(f"   HIT {hit['id']:12s} {hit['source']:22s} {hit['instruction'][:70]}")
    neg = negatives(strict=True)
    out["negatives"]["strict"] = neg
    print(f"negatives: {neg['checked']} checked, {len(neg['false_matches'])} false matches")
    for bad in neg["false_matches"]:
        print("   FALSE", bad)
    neg_loose = negatives(strict=False)
    out["negatives"]["non_strict"] = neg_loose
    print(f"negatives (non-strict open-app): {neg_loose['checked']} checked, "
          f"{len(neg_loose['false_matches'])} false matches")

    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
