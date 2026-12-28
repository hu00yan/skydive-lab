"""Groq whisper engine: protocol, auth header, language field, 429 retry.

A local HTTP server stands in for api.groq.com (no network, no key).
"""

from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from harness.skyfall_audio import (GroqWhisperEngine, StubEngine, discover_engine,
                                   pcm_to_wav_bytes)

PCM = b"\x00\x00" * 1600


class _Handler(BaseHTTPRequestHandler):
    seen: list[dict] = []
    replies: list[tuple[int, dict, dict]] = []

    def log_message(self, *a):  # noqa: D401 - silence
        return None

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        status, payload, headers = _Handler.replies.pop(0) if _Handler.replies else (
            200, {"text": "hello"}, {})
        _Handler.seen.append({"path": self.path, "body": body,
                              "auth": self.headers.get("Authorization"),
                              "content_type": self.headers.get("Content-Type")})
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)


class GroqEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.port}/openai/v1/audio/transcriptions"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _Handler.seen.clear()
        _Handler.replies.clear()

    def test_transcribe_posts_multipart_and_reads_text(self):
        engine = GroqWhisperEngine(api_key="k-test", model="whisper-large-v3-turbo",
                                   url=self.url, proxy="")
        res = engine.transcribe(PCM, 16000, "zh")
        self.assertEqual(res.text, "hello")
        self.assertEqual(engine.calls, 1)
        self.assertEqual(engine.attempts, 1)
        seen = _Handler.seen[-1]
        self.assertEqual(seen["auth"], "Bearer k-test")
        self.assertIn("multipart/form-data", seen["content_type"])
        self.assertIn(b"whisper-large-v3-turbo", seen["body"])
        self.assertIn(b'name="language"\r\n\r\nzh', seen["body"])
        self.assertIn(b"RIFF", seen["body"])

    def test_language_auto_is_omitted(self):
        engine = GroqWhisperEngine(api_key="k", url=self.url, proxy="")
        engine.transcribe(PCM, 16000, "auto")
        self.assertNotIn(b'name="language"', _Handler.seen[-1]["body"])

    def test_429_with_retry_after_is_retried(self):
        _Handler.replies.extend([
            (429, {"error": {"message": "Rate limit reached ... requests per minute (RPM)"}},
             {"Retry-After": "0.05"}),
            (200, {"text": "second try"}, {}),
        ])
        engine = GroqWhisperEngine(api_key="k", url=self.url, proxy="", tries=2)
        res = engine.transcribe(PCM, 16000, "en")
        self.assertEqual(res.text, "second try")
        self.assertEqual(engine.attempts, 2)
        self.assertEqual(engine.calls, 1)

    def test_429_without_retries_raises(self):
        _Handler.replies.append((429, {"error": {"message": "rate limit"}}, {}))
        engine = GroqWhisperEngine(api_key="k", url=self.url, proxy="", tries=1)
        with self.assertRaises(Exception) as ctx:
            engine.transcribe(PCM, 16000, "en")
        self.assertIn("rate limit", str(ctx.exception))

    def test_missing_key_is_unavailable(self):
        import os
        saved = os.environ.pop("GROQ_API_KEY", None)
        try:
            engine = GroqWhisperEngine(api_key="", url=self.url, proxy="")
            ok, why = engine.available()
        finally:
            if saved is not None:
                os.environ["GROQ_API_KEY"] = saved
        self.assertFalse(ok)
        self.assertIn("GROQ_API_KEY", why)

    def test_discover_engine_keeps_local_default(self):
        import os
        saved = os.environ.pop("SKYFALL_STT", None)
        try:
            engine = discover_engine()
            self.assertNotIsInstance(engine, GroqWhisperEngine)
        finally:
            if saved is not None:
                os.environ["SKYFALL_STT"] = saved


if __name__ == "__main__":
    unittest.main()
