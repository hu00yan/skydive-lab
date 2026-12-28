"""Planning-mode tests: no model, no network, no screen.

A tiny local HTTP stub answers as an OpenAI-compatible chat endpoint, so the
same code path the llama-server and a cloud API use is exercised for real.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from harness.skyfall_agent import DemoDevice, SkyfallAgent
from harness.skyfall_modes import (
    MODES,
    PlannerStats,
    build_planner,
    cloud_complete,
    load_config,
    local_complete,
)
from harness.voice_command import AgentRunner


class _ChatHandler(BaseHTTPRequestHandler):
    reply = '{"steps": [{"action": "open", "app": "Calculator"}]}'
    seen: list[dict] = []

    def do_POST(self):  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).seen.append({"body": body, "auth": self.headers.get("Authorization")})
        payload = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": self.reply}}]
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args):
        return None


class _Server:
    def __enter__(self):
        _ChatHandler.seen = []
        self.httpd = HTTPServer(("127.0.0.1", 0), _ChatHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"


class ConfigTests(unittest.TestCase):
    def test_defaults_then_file_then_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"mode": "local", "cloudBaseURL": "http://x/v1"}))
            cfg = load_config(path)
            self.assertEqual(cfg["mode"], "local")
            self.assertEqual(cfg["cloud_base_url"], "http://x/v1")
            self.assertEqual(cfg["min_idle_seconds"], 300)
            with mock.patch.dict(os.environ, {"SKYFALL_MODE": "cloud"}):
                cfg = load_config(path)
            self.assertEqual(cfg["mode"], "cloud")

    def test_unknown_mode_falls_back_to_hybrid(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"mode": "warp"}))
            self.assertEqual(load_config(path)["mode"], "hybrid")


class PlannerCompositionTests(unittest.TestCase):
    def test_each_mode_keeps_templates_strict_first(self):
        cfg = {"local_base_url": "http://127.0.0.1:1/v1",
               "cloud_base_url": "http://127.0.0.1:1/v1"}
        local = build_planner("local", {**cfg, "mode": "local"})
        cloud = build_planner("cloud", {**cfg, "mode": "cloud"})
        hybrid = build_planner("hybrid", {**cfg, "mode": "hybrid"})
        self.assertTrue(local.planners[0].strict)
        self.assertTrue(cloud.planners[0].strict)
        self.assertEqual(len(local.planners), 2)
        self.assertEqual(len(cloud.planners), 2)
        self.assertTrue(hybrid.fast.strict)

    def test_hybrid_routes_simple_local_and_hard_cloud(self):
        with _Server() as srv:
            stats = PlannerStats()
            cfg = {"mode": "hybrid",
                   "local_base_url": srv.base_url, "local_model_name": "local",
                   "cloud_base_url": srv.base_url, "cloud_model": "cloud-m"}
            planner = build_planner("hybrid", cfg, stats=stats)
            planner.plan("open Preview and rotate the image twice")
            self.assertEqual(stats.backends, ["magpie"])
            stats2 = PlannerStats()
            planner2 = build_planner("hybrid", cfg, stats=stats2)
            planner2.plan("zoom the screen")  # unknown but not hard -> local
            self.assertEqual(stats2.backends, ["local"])

    def test_unknown_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            build_planner("warp", {})

    def test_template_fast_path_makes_zero_model_calls(self):
        stats = PlannerStats()
        planner = build_planner("hybrid", {"mode": "hybrid"}, stats=stats)
        agent = SkyfallAgent(DemoDevice(), planner=planner, library=None)
        result = agent.run("open the notes app")
        self.assertEqual(result.status, "done")
        self.assertIn(result.plan_source, ("instant:open", "template:open-app"))
        self.assertEqual(stats.model_calls, 0)
        self.assertFalse(stats.as_dict()["planner_network"])

    def test_compound_open_reaches_the_model(self):
        with _Server() as srv:
            cfg = {"local_base_url": srv.base_url, "local_model_name": "local"}
            stats = PlannerStats()
            planner = build_planner("local", {**cfg, "mode": "local"}, stats=stats)
            plan = planner.plan("open Preview and rotate the image twice")
            self.assertIsNotNone(plan)
            self.assertEqual(plan.source, "model")
            self.assertEqual(stats.model_calls, 1)
            self.assertEqual(stats.network_calls, 0)
            self.assertEqual(stats.backends, ["local"])


class CompletionTests(unittest.TestCase):
    def test_local_completion_counts_no_network(self):
        with _Server() as srv:
            stats = PlannerStats()
            complete = local_complete({"local_base_url": srv.base_url}, stats)
            text = complete("plan this")
            self.assertIn("steps", text)
            self.assertEqual((stats.model_calls, stats.network_calls), (1, 0))
            self.assertIsNone(_ChatHandler.seen[0]["auth"])

    def test_cloud_completion_sends_the_key_and_counts_network(self):
        with _Server() as srv:
            stats = PlannerStats()
            complete = cloud_complete({"cloud_base_url": srv.base_url,
                                       "cloud_model": "some-cloud-model",
                                       "api_key": "sk-test"}, stats)
            complete("plan this")
            self.assertEqual((stats.model_calls, stats.network_calls), (1, 1))
            self.assertEqual(_ChatHandler.seen[0]["auth"], "Bearer sk-test")
            self.assertEqual(_ChatHandler.seen[0]["body"]["model"], "some-cloud-model")

    def test_antseed_provider_reads_key_file_and_model(self):
        with _Server() as srv, tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "key.txt"
            key_file.write_text("antseed-test-key\n")
            stats = PlannerStats()
            complete = cloud_complete({
                "planner_provider": "antseed",
                "antseed_base_url": srv.base_url,
                "antseed_model": "nvidia-nemotron-3-5-lightning-30b-a3b",
                "antseed_key_file": str(key_file),
            }, stats)
            complete("plan this")
            self.assertEqual(stats.backends, ["antseed"])
            self.assertEqual((stats.model_calls, stats.network_calls), (1, 1))
            self.assertEqual(_ChatHandler.seen[0]["auth"], "Bearer antseed-test-key")
            self.assertEqual(_ChatHandler.seen[0]["body"]["model"],
                             "nvidia-nemotron-3-5-lightning-30b-a3b")

    def test_unknown_provider_is_rejected(self):
        with self.assertRaises(ValueError):
            cloud_complete({"planner_provider": "warp"}, PlannerStats())

    def test_hybrid_falls_back_to_cloud_when_local_fails(self):
        with _Server() as srv:
            stats = PlannerStats()
            cfg = {"mode": "hybrid",
                   "local_model": "/nonexistent/model.gguf",
                   "local_base_url": "http://127.0.0.1:9/v1",
                   "cloud_base_url": srv.base_url, "cloud_model": "cloud-m"}
            planner = build_planner("hybrid", cfg, stats=stats)
            with mock.patch("harness.skyfall_modes._chat_completion",
                            side_effect=[RuntimeError("local down"),
                                         _ChatHandler.reply]):
                plan = planner.plan("open Preview and rotate the image twice")
            self.assertIsNotNone(plan)
            self.assertEqual(stats.as_dict()["planner_network"], True)


class RunnerCommandTests(unittest.TestCase):
    def test_agent_runner_passes_mode_and_config(self):
        runner = AgentRunner(live=False, mode="local", config="/tmp/sky.json")
        cmd = runner.command("scroll down")
        self.assertIn("--mode", cmd)
        self.assertEqual(cmd[cmd.index("--mode") + 1], "local")
        self.assertEqual(cmd[cmd.index("--config") + 1], "/tmp/sky.json")

    def test_no_mode_keeps_the_legacy_command(self):
        cmd = AgentRunner(live=False).command("scroll down")
        self.assertNotIn("--mode", cmd)
        self.assertNotIn("--config", cmd)


if __name__ == "__main__":
    unittest.main()
