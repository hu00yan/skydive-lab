"""Replay the frozen 36-step snapshot through cua_policy.

The same two frozen AX trees, the same 36 asks, the same `visible` candidate
window the harness arms used. The library must reproduce the pruner arm:
34 landed, 0 wrong, and exactly the two scroll steps refused (their target is
below the visible fold).
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cua_policy import MacAXAdapter, Rect, TreeNode, choose
from cua_policy.adapters import node_to_ax
from experiments.policy_wide import Env, STEPS  # noqa: E402

TREES = ROOT / "results/policy-trees.json"
PINS = ROOT / "results/policy-wide-pins.json"
RESULT = ROOT / "results/policy-wide.json"


def visible_candidates(env: Env, step_id: str):
    return env.candidates(step_id, "visible")


def to_tree_nodes(cands) -> list[TreeNode]:
    return [TreeNode(".".join(str(p) for p in n.path), n.role, n.label,
                     Rect(n.x, n.y, n.w, n.h), tuple(n.path),
                     {"actions": list(n.actions)})
            for n in cands.nodes]


def replay(choice_fn) -> dict:
    payload = json.loads(TREES.read_text())
    pins = json.loads(PINS.read_text())
    env = Env(payload, pins)
    landed = wrong = refused = 0
    refused_ids, wrong_ids = [], []
    model_calls = 0
    for step in STEPS:
        step_id = step["id"]
        pin = env.pins[step_id]
        cands = visible_candidates(env, step_id)
        decision = choice_fn(step["ask"], cands)
        model_calls += decision.model_calls
        if decision.refused:
            refused += 1
            refused_ids.append(step_id)
            continue
        same = (tuple(decision.path) == tuple(pin.path)
                and decision.role == pin.role
                and (pin.ignore_label or decision.label == pin.label))
        if same:
            landed += 1
        else:
            wrong += 1
            wrong_ids.append(step_id)
    return {"landed": landed, "wrong": wrong, "refused": refused,
            "refused_ids": refused_ids, "wrong_ids": wrong_ids,
            "model_calls": model_calls}


class Replay36Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload = json.loads(TREES.read_text())
        cls.pins = json.loads(PINS.read_text())
        cls.env = Env(cls.payload, cls.pins)

    def test_direct_tree_nodes_reproduce_34_of_36_with_zero_wrong(self):
        result = replay(lambda ask, cands: choose(ask, to_tree_nodes(cands)))
        self.assertEqual(result["landed"], 34)
        self.assertEqual(result["wrong"], 0, result["wrong_ids"])
        self.assertEqual(result["refused"], 2)
        self.assertEqual(sorted(result["refused_ids"]),
                         ["finder_bluetag", "finder_orbstack"])
        self.assertEqual(result["model_calls"], 0)

    def test_ax_adapter_path_reproduces_34_of_36(self):
        def via_ax(ask, cands):
            raw = [node_to_ax(n) for n in to_tree_nodes(cands)]
            return choose(ask, raw, adapter=MacAXAdapter())

        result = replay(via_ax)
        self.assertEqual(result["landed"], 34)
        self.assertEqual(result["wrong"], 0, result["wrong_ids"])
        self.assertEqual(sorted(result["refused_ids"]),
                         ["finder_bluetag", "finder_orbstack"])
        self.assertEqual(result["model_calls"], 0)

    def test_matches_landed_harness_pruner_arm(self):
        recorded = json.loads(RESULT.read_text())["arms"]["pruner"]
        result = replay(lambda ask, cands: choose(ask, to_tree_nodes(cands)))
        self.assertEqual(result["landed"], recorded["landed"])
        self.assertEqual(result["wrong"], recorded["wrong_grounded"])
        self.assertEqual(result["refused"], recorded["declined"])
        self.assertEqual(result["model_calls"], recorded["calls_total"])

    def test_parity_with_harness_prune_on_the_same_window(self):
        from harness import candidates as cand_mod
        from harness.prune import rank as harness_rank
        from cua_policy._pruner import rank as library_rank

        for step in STEPS:
            cands = visible_candidates(self.env, step["id"])
            harness = harness_rank(step["ask"], cand_mod.as_elements(cands.nodes))
            library = library_rank(step["ask"], to_tree_nodes(cands))
            self.assertEqual(harness.resolved, library.resolved, step["id"])
            self.assertEqual(harness.confidence, library.confidence, step["id"])
            if harness.resolved and library.resolved:
                self.assertEqual((harness.target.role, harness.target.label,
                                  harness.target.x, harness.target.y,
                                  harness.target.w, harness.target.h),
                                 (library.target.role, library.target.label,
                                  library.target.x, library.target.y,
                                  library.target.w, library.target.h),
                                 step["id"])


if __name__ == "__main__":
    unittest.main()
