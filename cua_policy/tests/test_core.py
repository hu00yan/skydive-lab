"""Unit tests for the cua_policy public API."""

import unittest

from cua_policy import Decision, ModelChoice, Policy, Rect, TreeNode, choose, explain


def node(node_id, role, label, x, y, w, h, **state):
    return TreeNode(node_id, role, label, Rect(x, y, w, h), (),
                    state)


def red(node_id, x, y, w, h):
    return node(node_id, "button", "", x, y, w, h, fill="#e5484d")


ROW = [
    node("a", "button", "Approve", 100, 300, 120, 40),
    node("b", "button", "Reject", 260, 300, 120, 40),
    node("c", "button", "Delete", 420, 300, 120, 40),
]

DECIDABLE = [red("small", 300, 240, 90, 40), red("big", 820, 520, 180, 64)]


class DeterministicTests(unittest.TestCase):
    def test_geometric_choice_returns_the_node_and_a_reason(self):
        d = choose("Click the second button from the left.", ROW)
        self.assertTrue(d.ok)
        self.assertEqual(d.node_id, "b")
        self.assertEqual(d.role, "button")
        self.assertEqual(d.label, "Reject")
        self.assertEqual(d.rect, (260, 300, 120, 40))
        self.assertEqual(d.by, "deterministic")
        self.assertEqual(d.confidence, "certain")
        self.assertEqual(d.model_calls, 0)
        self.assertIn("number 2", d.reason)

    def test_comparative_uses_geometry(self):
        d = choose("Click the smaller of the two red buttons.", DECIDABLE)
        self.assertTrue(d.ok)
        self.assertEqual(d.node_id, "small")
        self.assertEqual(d.confidence, "certain")

    def test_semantic_label_choice(self):
        d = choose("Click the Delete button.", ROW)
        self.assertTrue(d.ok)
        self.assertEqual(d.node_id, "c")

    def test_cjk_label_is_kept_and_resolves(self):
        tree = [node("a", "text", "下载", 10, 40, 120, 20),
                node("b", "text", "绿色", 10, 120, 120, 20),
                node("c", "button", "新建文稿", 40, 60, 120, 32)]
        d = choose("绿色", tree)
        self.assertTrue(d.ok)
        self.assertEqual(d.node_id, "b")
        self.assertEqual(d.label, "绿色")
        self.assertEqual(d.by, "deterministic")
        exact = choose("the 新建文稿 button", tree)
        self.assertTrue(exact.ok)
        self.assertEqual(exact.node_id, "c")

    def test_refusal_carries_the_reason(self):
        d = choose("Click the button.", ROW)
        self.assertTrue(d.refused)
        self.assertIsNone(d.node_id)
        self.assertEqual(d.by, "none")
        self.assertIn("does not say which", d.reason)

    def test_assumed_confidence_is_refused_by_default_and_declared(self):
        # scene_d shape: area and width disagree about "smaller".
        tree = [red("tall", 198, 200, 98, 96), red("wide", 898, 598, 150, 50)]
        strict = choose("Click the smaller of the two red buttons.", tree)
        self.assertTrue(strict.refused)
        self.assertIn("assumed", strict.reason)
        loose = choose("Click the smaller of the two red buttons.", tree,
                       min_confidence="assumed")
        self.assertTrue(loose.ok)
        self.assertEqual(loose.confidence, "assumed")
        self.assertTrue(any("two readings" in n for n in loose.notes))

    def test_tie_is_refused(self):
        twin = [red("a", 100, 100, 50, 50), red("b", 300, 300, 50, 50)]
        d = choose("Click the smaller red button.", twin)
        self.assertTrue(d.refused)
        self.assertIn("tie", d.reason)

    def test_empty_tree_is_refused(self):
        d = choose("Click the smaller button.", [])
        self.assertTrue(d.refused)
        self.assertEqual(d.reason, "the tree is empty")

    def test_decision_serialises(self):
        payload = choose("Click the leftmost button.", ROW).as_dict()
        self.assertEqual(payload["status"], "chosen")
        self.assertEqual(payload["node_id"], "a")
        self.assertEqual(payload["rect"], [100, 300, 120, 40])

    def test_explain_one_line(self):
        self.assertIn("deterministic/certain", explain(choose("Click the Delete button.", ROW)))
        self.assertIn("refused", explain(choose("Click the button.", ROW)))


class FallbackTests(unittest.TestCase):
    def test_deterministic_hit_never_calls_the_model(self):
        calls = []

        def model(instruction, candidates):
            calls.append(instruction)
            return ModelChoice(candidates[0].id)

        d = choose("Click the Delete button.", ROW, model=model)
        self.assertTrue(d.ok)
        self.assertEqual(d.by, "deterministic")
        self.assertEqual(calls, [])
        self.assertEqual(d.model_calls, 0)

    def test_fallback_is_asked_only_after_a_refusal(self):
        seen = {}

        def model(instruction, candidates):
            seen["ids"] = [c.id for c in candidates]
            return ModelChoice("a", p=0.8)

        d = choose("Click the button.", ROW, model=model)
        self.assertTrue(d.ok)
        self.assertEqual(d.by, "model")
        self.assertEqual(d.node_id, "a")
        self.assertEqual(d.model_calls, 1)
        self.assertAlmostEqual(d.p, 0.8)
        self.assertEqual(seen["ids"], ["a", "b", "c"])
        self.assertIn("deterministic declined", d.reason)

    def test_fallback_accepts_an_index_string_or_none(self):
        d = choose("Click the button.", ROW, model=lambda q, cands: 2)
        self.assertEqual(d.node_id, "c")
        d = choose("Click the button.", ROW, model=lambda q, cands: "b")
        self.assertEqual(d.node_id, "b")
        d = choose("Click the button.", ROW, model=lambda q, cands: None)
        self.assertTrue(d.refused)
        self.assertEqual(d.model_calls, 1)
        self.assertIn("model declined", d.reason)

    def test_fallback_cannot_invent_a_node(self):
        d = choose("Click the button.", ROW, model=lambda q, cands: "not-in-tree")
        self.assertTrue(d.refused)
        self.assertIn("not in the tree", d.reason)

    def test_object_with_decide_index_interface(self):
        class Model:
            class Decision:
                index = 1
                p = 0.4

            def decide(self, instruction, candidates):
                return self.Decision()

        d = choose("Click the button.", ROW, model=Model())
        self.assertEqual(d.node_id, "b")
        self.assertEqual(d.by, "model")

    def test_shortlist_prefers_pruner_scored_candidates(self):
        tree = ROW + [node("s1", "field", "Advanced search", 100, 100, 200, 28),
                      node("s2", "field", "Search settings", 100, 140, 200, 28)]
        seen = {}

        def model(instruction, candidates):
            seen["ids"] = [c.id for c in candidates]
            return None

        # Two matching fields: the pruner cannot say which, so the model gets
        # only the scored shortlist, not unrelated buttons.
        d = choose("Click the search field.", tree, model=model)
        self.assertTrue(d.refused)
        self.assertEqual(seen["ids"], ["s1", "s2"])

    def test_policy_tracks_calls_and_summary(self):
        policy = Policy(model=lambda q, cands: cands[0].id)
        policy.choose("Click the Delete button.", ROW)
        policy.choose("Click the button.", ROW)
        self.assertEqual(policy.model_calls, 1)
        summary = policy.summary()
        self.assertEqual(summary["steps"], 2)
        self.assertEqual(summary["by_deterministic"], 1)
        self.assertEqual(summary["by_model"], 1)


if __name__ == "__main__":
    unittest.main()
