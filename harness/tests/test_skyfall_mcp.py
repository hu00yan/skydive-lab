"""The MCP server on a synthetic screen and a fake client over real pipes.

Protocol tests drive `SkydiveMcp.handle` in-process; the subprocess test is the
fake client: it launches `python3 -m harness.skyfall_mcp` exactly the way an MCP
client would and speaks newline-delimited JSON-RPC to it on stdio.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from harness.elements import Element
from harness.skyfall_agent import AgentResult, screen_lock
from harness.skyfall_mcp import DemoBackend, SkydiveMcp, serve

REPO_ROOT = Path(__file__).resolve().parents[2]


def call(server: SkydiveMcp, name: str, arguments: dict | None = None, mid: int = 1) -> dict:
    return server.handle({"jsonrpc": "2.0", "id": mid, "method": "tools/call",
                          "params": {"name": name, "arguments": arguments or {}}})


def payload(response: dict) -> dict:
    result = response["result"]
    return json.loads(result["content"][0]["text"])


def is_error(response: dict) -> bool:
    return bool(response["result"].get("isError"))


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.server = SkydiveMcp(DemoBackend())

    def test_initialize_echoes_a_known_protocol_version(self):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                   "params": {"protocolVersion": "2025-06-18",
                                              "capabilities": {},
                                              "clientInfo": {"name": "fake", "version": "1"}}})
        result = resp["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["serverInfo"]["name"], "skydive-mcp")
        self.assertIn("tools", result["capabilities"])
        self.assertTrue(result["instructions"])

    def test_initialize_falls_back_to_the_latest_version(self):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                   "params": {"protocolVersion": "1999-01-01"}})
        self.assertEqual(resp["result"]["protocolVersion"], "2025-06-18")

    def test_notification_gets_no_response(self):
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0",
                                              "method": "notifications/initialized"}))

    def test_ping(self):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 7, "method": "ping"})
        self.assertEqual(resp, {"jsonrpc": "2.0", "id": 7, "result": {}})

    def test_tools_list_exposes_the_five_tools_with_schemas(self):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = resp["result"]["tools"]
        self.assertEqual([t["name"] for t in tools],
                         ["status", "observe", "act", "task", "listen"])
        for tool in tools:
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertTrue(tool["description"])

    def test_unknown_method_is_a_jsonrpc_error(self):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 3, "method": "nope"})
        self.assertEqual(resp["error"]["code"], -32601)

    def test_unknown_tool_is_a_jsonrpc_protocol_error(self):
        resp = call(self.server, "fly", {}, mid=4)
        self.assertEqual(resp["error"]["code"], -32602)
        self.assertIn("fly", resp["error"]["message"])

    def test_unknown_argument_is_a_jsonrpc_protocol_error(self):
        resp = call(self.server, "status", {"bogus": 1})
        self.assertEqual(resp["error"]["code"], -32602)

    def test_missing_required_argument_is_a_protocol_error(self):
        resp = call(self.server, "act", {})
        self.assertEqual(resp["error"]["code"], -32602)
        resp = call(self.server, "task", {})
        self.assertEqual(resp["error"]["code"], -32602)

    def test_malformed_json_answers_a_parse_error_and_keeps_serving(self):
        lines = ["{not json\n",
                 json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}) + "\n"]
        out: list[str] = []

        class Out:
            def write(self, text):
                out.append(text)

            def flush(self):
                pass

        serve(self.server, inp=iter(lines), out=Out())
        self.assertEqual(len(out), 2)
        first = json.loads(out[0])
        self.assertEqual(first["error"]["code"], -32700)
        self.assertIsNone(first["id"])
        self.assertEqual(json.loads(out[1])["id"], 9)

    def test_resource_listing_is_an_empty_ok(self):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 5, "method": "resources/list"})
        self.assertEqual(resp["result"], {"resources": []})


class DemoToolTests(unittest.TestCase):
    def setUp(self):
        self.backend = DemoBackend()
        self.server = SkydiveMcp(self.backend, transcripts=Path("/nonexistent/transcripts.jsonl"))

    def test_status_reports_demo_and_permissions(self):
        body = payload(call(self.server, "status"))
        self.assertTrue(body["ok"])
        self.assertFalse(is_error(call(self.server, "status")))
        self.assertEqual(body["mode"], "demo")
        self.assertTrue(body["permissions"]["accessibility"])
        self.assertEqual(body["server"]["name"], "skydive-mcp")

    def test_observe_returns_refs_and_resolves_a_query(self):
        body = payload(call(self.server, "observe", {"query": "新建文稿"}))
        self.assertTrue(body["ok"])
        self.assertEqual(body["frontmost"], "TextEdit")
        labels = [e["label"] for e in body["elements"]]
        self.assertIn("新建文稿", labels)
        self.assertEqual(body["query"], "新建文稿")
        self.assertEqual(body["by"], "pruner")
        refs = {e["label"]: e["ref"] for e in body["elements"]}
        self.assertEqual(body["chosen_ref"], refs["新建文稿"])
        self.assertEqual(body["elements"][0]["ref"], "e0")

    def test_observe_limit_truncates_and_keeps_the_total(self):
        body = payload(call(self.server, "observe", {"limit": 1}))
        self.assertEqual(body["returned"], 1)
        self.assertTrue(body["truncated"])
        self.assertEqual(body["count"], 2)
        self.assertEqual(len(body["elements"]), 1)

    def test_observe_finder_tree_and_query_resolution(self):
        body = payload(call(self.server, "observe"))
        self.assertEqual(body["frontmost"], "TextEdit")
        # switch the synthetic screen to Finder through a demo task, then read it
        result = payload(call(self.server, "task", {"instruction": "打开 Finder 的下载文件夹"}))
        self.assertTrue(result["ok"])
        body = payload(call(self.server, "observe"))
        self.assertEqual(body["frontmost"], "Finder")
        self.assertEqual(body.get("ok"), True)

    def test_act_click_by_query_verifies_by_tree_change(self):
        self.backend.device.activate("Finder")
        resp = call(self.server, "act", {"action": "click", "query": "下载"})
        body = payload(resp)
        self.assertFalse(is_error(resp))
        self.assertTrue(body["ok"])
        self.assertTrue(body["verified"]["ok"])
        self.assertTrue(body["tree_changed"])
        self.assertEqual(body["target"]["label"], "下载")
        self.assertEqual(self.backend.device.folder, "下载")

    def test_act_click_by_ref_from_the_last_observe(self):
        self.backend.device.activate("Finder")
        observed = payload(call(self.server, "observe"))
        ref = next(e["ref"] for e in observed["elements"] if e["label"] == "文稿")
        body = payload(call(self.server, "act", {"action": "click", "ref": ref}))
        self.assertTrue(body["ok"])
        self.assertEqual(body["by"], "ref")
        self.assertEqual(self.backend.device.folder, "文稿")

    def test_act_unknown_ref_is_a_tool_error_without_acting(self):
        resp = call(self.server, "act", {"action": "click", "ref": "e999"})
        self.assertTrue(is_error(resp))
        self.assertFalse(payload(resp)["ok"])
        self.assertEqual(self.backend.device.actions, [])

    def test_act_click_missing_target_is_a_tool_error(self):
        resp = call(self.server, "act", {"action": "click"})
        self.assertTrue(is_error(resp))
        self.assertIn("target", payload(resp)["error"])

    def test_act_unknown_action_is_a_protocol_error(self):
        resp = call(self.server, "act", {"action": "teleport"})
        self.assertEqual(resp["error"]["code"], -32602)

    def test_act_type_verifies_by_read_back(self):
        self.backend.device.activate("TextEdit")
        self.backend.device.document = True
        self.backend.device.focused = "editable area"
        observed = payload(call(self.server, "observe"))
        ref = next(e["ref"] for e in observed["elements"] if e["label"] == "editable area")
        body = payload(call(self.server, "act", {"action": "type", "ref": ref,
                                                 "text": "typed over mcp"}))
        self.assertTrue(body["ok"])
        self.assertTrue(body["verified"]["ok"])
        self.assertIn("typed over mcp", body["verified"]["read_back"])
        self.assertEqual(self.backend.device.editor_text, "typed over mcp")

    def test_act_type_that_does_not_land_is_a_tool_error(self):
        self.backend.device.activate("TextEdit")
        resp = call(self.server, "act", {"action": "type", "text": "nowhere to land"})
        self.assertTrue(is_error(resp))
        self.assertFalse(payload(resp)["ok"])
        self.assertFalse(payload(resp)["verified"]["ok"])

    def test_task_runs_a_template_instruction_to_done(self):
        resp = call(self.server, "task",
                    {"instruction": "在 TextEdit 新建文稿并输入 hello mcp"})
        body = payload(resp)
        self.assertFalse(is_error(resp))
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "done")
        self.assertEqual(body["mode"], "demo")
        actions = [s["action"] for s in body["steps"]]
        self.assertEqual(actions, ["open", "click", "focus", "type"])
        self.assertEqual(self.backend.device.editor_text, "hello mcp")

    def test_task_unplanned_is_a_tool_error(self):
        resp = call(self.server, "task", {"instruction": "explain quantum mechanics"})
        self.assertTrue(is_error(resp))
        body = payload(resp)
        self.assertFalse(body["ok"])
        self.assertEqual(body["status"], "unplanned")

    def test_listen_without_a_store_is_honest(self):
        body = payload(call(self.server, "listen"))
        self.assertTrue(body["ok"])
        self.assertFalse(body["available"])
        self.assertEqual(body["count"], 0)
        self.assertIn("transcript", body["reason"])

    def test_listen_reads_jsonl_and_filters_by_seq(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "transcripts.jsonl"
            path.write_text(
                json.dumps({"ts": 1.0, "text": "open the calculator"}) + "\n" +
                "not json\n" +
                json.dumps({"ts": 2.0, "text": "click seven", "final": True}) + "\n" +
                json.dumps({"ts": 3.0, "text": "equals"}) + "\n", encoding="utf-8")
            server = SkydiveMcp(DemoBackend(), transcripts=path)
            body = payload(call(server, "listen"))
            self.assertTrue(body["available"])
            self.assertEqual([e["text"] for e in body["entries"]],
                             ["open the calculator", "click seven", "equals"])
            self.assertEqual([e["seq"] for e in body["entries"]], [1, 2, 3])
            after = payload(call(server, "listen", {"since": 2}))
            self.assertEqual([e["text"] for e in after["entries"]], ["equals"])
            limited = payload(call(server, "listen", {"limit": 1}))
            self.assertEqual([e["text"] for e in limited["entries"]], ["equals"])


class FakeLiveBackend:
    """A recorded 'live' backend: real flock, fake screen, call log for assertions."""

    mode = "live"
    lock_timeout = 2.0

    def __init__(self, tree: list[Element], *, locked: bool = False):
        self.tree = list(tree)
        self.locked = locked
        self.calls: list[str] = []
        self.events: list[dict] = []
        self.task_result: AgentResult | None = None
        self._tmp = tempfile.TemporaryDirectory()
        self.lock_path = Path(self._tmp.name) / "screen.lock"

    def close(self):
        self._tmp.cleanup()

    @contextlib.contextmanager
    def screen(self, timeout=None):
        with screen_lock(self.lock_path, timeout=self.lock_timeout if timeout is None else timeout):
            self.calls.append("screen")
            yield

    @contextlib.contextmanager
    def foreground(self, budget=None):
        self.calls.append("foreground")
        yield {}

    def observe(self, *, app=None, window=None, limit=None):
        self.calls.append("observe")
        return list(self.tree)

    def frontmost(self):
        return "LiveFake"

    def act(self, action, element=None, text=""):
        self.calls.append(f"act:{action}")
        self.events.append({"action": action, "target": None if element is None else element.label,
                            "text": text})
        if action == "click" and element is not None and element.label == "7":
            self.tree = [e if e.label != "Display" else
                         Element(e.role, "Display", e.x, e.y, e.w, e.h, e.source,
                                 e.confidence, dict(e.meta or {}, value="7"))
                         for e in self.tree]
        return {"did": "executed", "action": action}

    def verify_typed(self, element, expected):
        return {"expected": expected, "seen": "", "ok": False, "why": "fake read-back"}

    def activate(self, app):
        self.calls.append(f"activate:{app}")
        return {"app": app, "frontmost": True}

    def screen_locked(self):
        return self.locked

    def status(self):
        return {"mode": "live", "frontmost": self.frontmost(),
                "permissions": {"accessibility": True, "screen_recording": True,
                                "input": True, "screen_locked": self.locked,
                                "idle_seconds": 0, "foreground_ready": not self.locked,
                                "missing": [], "help": []},
                "notes": []}

    def task(self, instruction, max_replans=2):
        self.calls.append("task")
        if self.locked:
            return AgentResult(instruction, "failed", reason="screen is locked")
        if self.task_result is not None:
            return self.task_result
        return AgentResult(instruction, "done", plan_source="treatment")


def calculator_tree() -> list[Element]:
    return [
        Element("window", "Calculator", 0, 0, 300, 500, "code"),
        Element("text", "Display", 10, 10, 280, 60, "code", meta={"value": "0"}),
        Element("button", "7", 10, 100, 80, 80, "code"),
        Element("button", "8", 100, 100, 80, 80, "code"),
        Element("button", "=", 200, 300, 80, 80, "code"),
    ]


class LiveWiringTests(unittest.TestCase):
    def setUp(self):
        self.backend = FakeLiveBackend(calculator_tree())
        self.addCleanup(self.backend.close)
        self.server = SkydiveMcp(self.backend, transcripts=Path("/nonexistent/x.jsonl"))

    def test_status_reports_live_and_releases_the_screen_lock(self):
        body = payload(call(self.server, "status"))
        self.assertEqual(body["mode"], "live")
        self.assertIn("screen", self.backend.calls)
        self.assertTrue(self.backend.lock_path.exists())
        with screen_lock(self.backend.lock_path, timeout=0.2):
            pass

    def test_locked_screen_is_reported_in_status(self):
        backend = FakeLiveBackend(calculator_tree(), locked=True)
        self.addCleanup(backend.close)
        server = SkydiveMcp(backend)
        body = payload(call(server, "status"))
        self.assertTrue(body["permissions"]["screen_locked"])
        self.assertFalse(body["permissions"]["foreground_ready"])
        resp = call(server, "task", {"instruction": "open Calculator"})
        self.assertTrue(is_error(resp))
        self.assertEqual(payload(resp)["reason"], "screen is locked")

    def test_observe_and_act_run_inside_the_lock_and_foreground(self):
        observed = payload(call(self.server, "observe"))
        ref = next(e["ref"] for e in observed["elements"] if e["label"] == "7")
        resp = call(self.server, "act", {"action": "click", "ref": ref})
        body = payload(resp)
        self.assertFalse(is_error(resp))
        self.assertTrue(body["ok"])
        self.assertTrue(body["verified"]["ok"])
        self.assertEqual(body["target"]["label"], "7")
        self.assertEqual(self.backend.calls[:1], ["screen"])
        self.assertIn("foreground", self.backend.calls)
        self.assertEqual(self.backend.events, [{"action": "click", "target": "7", "text": ""}])
        # the lock was released, so another live thread can take the screen now
        with screen_lock(self.backend.lock_path, timeout=0.2):
            pass

    def test_act_without_a_matching_target_never_calls_the_driver(self):
        resp = call(self.server, "act", {"action": "click", "query": "teleport"})
        self.assertTrue(is_error(resp))
        self.assertFalse(payload(resp)["ok"])
        self.assertFalse(any(c.startswith("act:") for c in self.backend.calls))

    def test_act_with_app_raises_it_before_the_baseline_read(self):
        resp = call(self.server, "act", {"action": "click", "query": "7", "app": "Calculator"})
        body = payload(resp)
        self.assertTrue(body["ok"], body)
        self.assertEqual(body["receipt"]["activate"]["app"], "Calculator")
        self.assertLess(self.backend.calls.index("activate:Calculator"),
                        self.backend.calls.index("observe"))
        self.assertEqual(self.backend.events[-1]["target"], "7")

    def test_act_click_unchanged_tree_is_unverified(self):
        self.backend.tree = [Element("button", "noop", 1, 1, 10, 10, "code")]
        observed = payload(call(self.server, "observe"))
        ref = observed["elements"][0]["ref"]
        resp = call(self.server, "act", {"action": "click", "ref": ref})
        body = payload(resp)
        self.assertTrue(is_error(resp))
        self.assertFalse(body["verified"]["ok"])
        self.assertFalse(body["tree_changed"])

    def test_task_passes_through_and_opens_foreground(self):
        resp = call(self.server, "task", {"instruction": "open Calculator"})
        body = payload(resp)
        self.assertFalse(is_error(resp))
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "done")
        self.assertIn("task", self.backend.calls)
        self.assertIn("foreground", self.backend.calls)

    def test_screen_lock_held_by_another_thread_surfaces_as_a_tool_error(self):
        self.backend.lock_timeout = 0.2
        with screen_lock(self.backend.lock_path, timeout=0.2):
            resp = call(self.server, "observe")
        self.assertTrue(is_error(resp))
        self.assertIn("held", payload(resp)["error"])


class SubprocessClientTests(unittest.TestCase):
    """A fake MCP client: real stdio pipes, the demo server as a child process."""

    def setUp(self):
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "harness.skyfall_mcp", "--demo"],
            cwd=str(REPO_ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, bufsize=1)
        self.next_id = 0

    def tearDown(self):
        if self.proc.poll() is None:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc.stdout.close()
        self.proc.stderr.close()

    def send(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        msg = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        self.assertTrue(line, f"server wrote no reply to {method}; stderr="
                              f"{self.proc.stderr.read() if self.proc.poll() is not None else ''}")
        return json.loads(line)

    def notify(self, method: str) -> None:
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.proc.stdin.flush()

    def tool(self, name: str, arguments: dict | None = None) -> dict:
        return self.send("tools/call", {"name": name, "arguments": arguments or {}})

    def test_full_session_over_stdio(self):
        init = self.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                        "clientInfo": {"name": "fake-client", "version": "1"}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "skydive-mcp")
        self.notify("notifications/initialized")

        tools = self.send("tools/list")["result"]["tools"]
        self.assertEqual({t["name"] for t in tools},
                         {"status", "observe", "act", "task", "listen"})

        status = payload(self.tool("status"))
        self.assertEqual(status["mode"], "demo")

        observed = payload(self.tool("observe"))
        ref = next(e["ref"] for e in observed["elements"] if e["label"] == "新建文稿")
        task = payload(self.tool("task", {"instruction": "在 TextEdit 新建文稿并输入 over mcp"}))
        self.assertTrue(task["ok"], task)
        self.assertEqual(task["status"], "done")

        editor = payload(self.tool("observe"))
        editor_ref = next(e["ref"] for e in editor["elements"] if e["label"] == "editable area")
        typed = payload(self.tool("act", {"action": "type", "ref": editor_ref,
                                          "text": "hello from mcp"}))
        self.assertTrue(typed["ok"], typed)
        self.assertEqual(typed["verified"]["read_back"], "hello from mcp")

        listen = payload(self.tool("listen"))
        self.assertFalse(listen["available"])

        bad = self.tool("act", {"action": "click", "ref": "e999"})
        self.assertTrue(bad["result"]["isError"])

        self.proc.stdin.close()
        self.assertEqual(self.proc.wait(timeout=5), 0)

    def test_unknown_tool_over_stdio_is_a_jsonrpc_error(self):
        resp = self.tool("no_such_tool")
        self.assertEqual(resp["error"]["code"], -32602)

    def test_version_flag(self):
        out = subprocess.run([sys.executable, "-m", "harness.skyfall_mcp", "--version"],
                             cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0)
        self.assertTrue(out.stdout.startswith("skydive-mcp "))


if __name__ == "__main__":
    unittest.main()
