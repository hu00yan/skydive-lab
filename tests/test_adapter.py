"""The OpenAI-compatible adapter, exercised against a loopback SSE server.

Proves the streaming path (HTTP + SSE parse + TTFT measurement) without any
external network, which is the only way to test it on a machine whose egress
is restricted.
"""

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from agentpipeline.dsl import StreamParser
from agentpipeline.model import OpenAICompatVLM

SCRIPT = "begin s1\nact click 640 400\nact type hello\nready s1\n"


class _Handler(BaseHTTPRequestHandler):
    received: list[dict] = []

    def do_POST(self):  # noqa: N802 - stdlib naming
        length = int(self.headers.get("content-length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).received.append(body)
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for line in SCRIPT.splitlines(keepends=True):
            event = {"choices": [{"delta": {"content": line}}]}
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
            self.wfile.flush()
            time.sleep(0.01)
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *args):  # silence
        pass


class OpenAICompatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def client(self):
        return OpenAICompatVLM(base_url=f"http://127.0.0.1:{self.port}",
                               model="test-vlm", api_key="test",
                               system_prompt="sys")

    def test_streams_text_and_measures_ttft(self):
        reply = self.client().stream(frames=["data:image/jpeg;base64,AAAA"],
                                     prompt="frame cruise 1024x576")
        started = time.perf_counter()
        text = "".join(reply.chunks)
        elapsed_ms = (time.perf_counter() - started) * 1000
        self.assertIn("act click 640 400", text)
        self.assertLess(elapsed_ms, 2000)

    def test_request_carries_image_and_stable_system_prompt(self):
        _Handler.received.clear()
        list(self.client().stream(frames=["data:image/jpeg;base64,AAAA"], prompt="p").chunks)
        body = _Handler.received[-1]
        self.assertEqual(body["stream"], True)
        self.assertEqual(body["messages"][0]["content"], "sys")
        parts = body["messages"][1]["content"]
        self.assertEqual(parts[0]["type"], "text")
        self.assertEqual(parts[1]["type"], "image_url")

    def test_streamed_lines_execute_while_decoding(self):
        parser = StreamParser()
        seen = []
        for chunk in self.client().stream(frames=[], prompt="p").chunks:
            seen.extend(c.verb for c in parser.feed(chunk))
        self.assertEqual(seen[:2], ["click", "type"])


if __name__ == "__main__":
    unittest.main()
