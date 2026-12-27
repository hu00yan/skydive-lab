"""Structure of the 34-task hard suite and its extra fixtures."""

from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from harness.skyfall_agent import plan_step_from_dict
from harness.skyfall_setup import ensure_files, verify_files

ROOT = Path(__file__).resolve().parents[2]
EVAL = ROOT / "results" / "skyfall-live-eval"

HARD_IDS = [f"T{i}" for i in range(21, 33)]


def load_runner():
    path = EVAL / "run_live_eval.py"
    spec = importlib.util.spec_from_file_location("skyfall_run_live_eval36", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Tasks36FileTests(unittest.TestCase):
    def setUp(self):
        self.spec = json.loads((EVAL / "tasks36.json").read_text(encoding="utf-8"))
        self.base = json.loads((EVAL / "tasks20.json").read_text(encoding="utf-8"))

    def test_first_twenty_one_entries_are_tasks20(self):
        self.assertEqual(self.spec["tasks"][:len(self.base["tasks"])],
                         self.base["tasks"])

    def test_fourteen_new_tasks_and_twelve_hard(self):
        new = [t for t in self.spec["tasks"] if t["id"].startswith("T")]
        self.assertEqual([t["id"] for t in new], [f"T{i}" for i in range(21, 35)])
        self.assertEqual(len([t for t in new if t["id"] in HARD_IDS]), 12)
        for task in self.spec["tasks"]:
            self.assertEqual(task["expected_steps"], len(task["steps"]), task["id"])
            for raw in task["steps"]:
                plan_step_from_dict(raw)

    def test_setup_carries_the_new_fixtures(self):
        setup = self.spec["setup"]
        files = setup["files"]
        for name in ("safari-lab/alert.html", "safari-lab/notify.html",
                     "safari-lab/vision.html", "safari-lab/go.svg",
                     "scroll-lab/zulu-target.txt"):
            self.assertIn(name, files)
        scroll = [name for name in files if name.startswith("scroll-lab/")]
        self.assertEqual(len(scroll), 41)
        self.assertEqual(setup["safari_reset"], "reopen")
        self.assertEqual(setup["lab_server"]["port"], 8791)
        self.assertEqual(setup["scroll_lab"]["title"], "scroll-lab")
        for label in ("Alert lab", "Notify lab", "Vision lab"):
            self.assertIn(label, files["safari-lab/index.html"])

    def test_runner_outputs_stay_beside_tasks20(self):
        runner = load_runner()
        root = EVAL.resolve()
        self.assertEqual(runner.output_paths(root / "tasks36.json"),
                         (root / "runs36", root / "summary36.json"))

    def test_fixtures_verify_offline(self):
        setup = json.loads(json.dumps(self.spec["setup"]))
        with tempfile.TemporaryDirectory() as tmp:
            setup["folder"] = str(Path(tmp) / "skyfall-eval")
            setup["finder_window"] = dict(setup["finder_window"], path=setup["folder"])
            setup["textedit_document"] = str(Path(setup["folder"]) / "scratch.txt")
            setup["preview_window"] = dict(setup["preview_window"])
            setup["safari_window"] = dict(setup["safari_window"])
            setup["lab_server"] = dict(setup["lab_server"],
                                       directory=str(Path(setup["folder"]) / "safari-lab"))
            ensure_files(setup)
            self.assertEqual(verify_files(setup), [])
            self.assertTrue((Path(setup["folder"]) / "scroll-lab" / "item-40.txt").is_file())


if __name__ == "__main__":
    unittest.main()
