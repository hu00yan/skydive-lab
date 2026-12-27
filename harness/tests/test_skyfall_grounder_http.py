"""HTTP vision grounder: point parsing, request shape, grounder selection."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness.skyfall_grounder_http import (DeepSeekGrounder, make_grounder, parse_point)
from harness.skyfall_vision import GemmaGrounder, Shot, WindowTarget


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def png_shot(path: Path) -> Shot:
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    return Shot(path=path, target=WindowTarget(window_id=1, frame=(100, 200, 400, 200), scale=2.0),
                width=800, height=400, capture_ms=0.0)


class TestParsePoint(unittest.TestCase):
    def test_json_and_bare_list(self):
        self.assertEqual(parse_point('{"point": [500, 250]}'), (500, 250))
        self.assertEqual(parse_point("```json\n[22, 174]\n```"), (22, 174))
        self.assertEqual(parse_point('{"point": [0, 1000]}'), (0, 1000))
        self.assertIsNone(parse_point("I cannot see the link"))
        self.assertIsNone(parse_point('{"point": [1200, 10]}'))


class TestDeepSeekGrounder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.shot = png_shot(Path(self.tmp.name) / "crop.png")
        self.g = DeepSeekGrounder(model="opencode-zen-free/deepseek-v4.1-flash-free",
                                  base_url="http://127.0.0.1:3425/v1")

    def tearDown(self):
        self.tmp.cleanup()

    def _reply(self, content: str):
        body = {"choices": [{"message": {"content": content}}]}
        return mock.patch("harness.skyfall_grounder_http.urllib.request.urlopen",
                          return_value=FakeResponse(json.dumps(body).encode()))

    def test_ground_maps_grid_to_display_points(self):
        with self._reply('{"point": [500, 250]}') as opened:
            result = self.g.ground(self.shot, "arrow link")
        self.assertEqual(result.grid, (500, 250))
        # 250/1000 of 800 px = 200 px = 100 pt -> x 100 + 100; y 200 + 100
        self.assertEqual(result.point, (200, 300))
        request = opened.call_args[0][0]
        payload = json.loads(request.data.decode())
        self.assertEqual(payload["model"], "opencode-zen-free/deepseek-v4.1-flash-free")
        content = payload["messages"][1]["content"]
        self.assertTrue(content[0]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertIn("arrow link", content[1]["text"])

    def test_unparseable_reply_is_no_point(self):
        with self._reply("I cannot see it"):
            result = self.g.ground(self.shot, "arrow link")
        self.assertIsNone(result.point)
        self.assertIn("no usable point", result.error)

    def test_http_error_is_reported(self):
        import urllib.error
        err = urllib.error.HTTPError("http://x", 429, "Too Many Requests", {}, io.BytesIO(b""))
        with mock.patch("harness.skyfall_grounder_http.urllib.request.urlopen", side_effect=err), \
             mock.patch("harness.skyfall_grounder_http.time.sleep"):
            result = self.g.ground(self.shot, "arrow link")
        self.assertIsNone(result.point)
        self.assertIn("429", result.error)


class TestMakeGrounder(unittest.TestCase):
    def test_selection(self):
        self.assertIsInstance(make_grounder("deepseek"), DeepSeekGrounder)
        self.assertIsInstance(make_grounder("gemma"), GemmaGrounder)
        with mock.patch.dict("os.environ", {"SKYFALL_GROUNDER": "deepseek"}):
            self.assertIsInstance(make_grounder(), DeepSeekGrounder)
        with mock.patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("SKYFALL_GROUNDER", None)
            self.assertIsInstance(make_grounder(), GemmaGrounder)


if __name__ == "__main__":
    unittest.main()
