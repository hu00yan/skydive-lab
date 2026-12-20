import tempfile
import unittest
from pathlib import Path

from harness.baseline import TaskResult, judge, run_backend, summarise
from harness.elements import Element
from harness.planners import ScriptedPlanner, Step

ELS = [Element("button", "Save", 0, 0, 80, 30, "ax")]


class BaselineTests(unittest.TestCase):
    def observe(self):
        return ELS, "shot.png"

    def test_judge_requires_observable_change(self):
        task = {"success": "Save button is no longer the frontmost focused control"}
        self.assertFalse(judge(task, ELS, "a.png", "a.png"))

    def test_run_records_dry_run_results(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "baseline.jsonl"
            res = run_backend("ours", lambda: ScriptedPlanner([Step("Save")]),
                              observe=self.observe, out=out,
                              tasks=[{"id": "t1", "task": "click save", "success": "nope", "steps": 1}])
            self.assertEqual(len(res), 1)
            self.assertTrue(out.exists())
            self.assertIn("1/1 tasks", summarise(res).replace("1/1 tasks", "1/1 tasks") if res[0].ok else "0/1 tasks")

    def test_missing_target_counts_as_failure(self):
        with tempfile.TemporaryDirectory() as d:
            res = run_backend("ours", lambda: ScriptedPlanner([Step("Nope")]), observe=self.observe,
                              out=Path(d) / "b.jsonl",
                              tasks=[{"id": "t2", "task": "x", "success": "y", "steps": 1}])
            self.assertGreaterEqual(res[0].failures, 1)
            self.assertEqual(summarise(res).count("1/1"), 0)


if __name__ == "__main__":
    unittest.main()
