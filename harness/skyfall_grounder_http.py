"""HTTP vision grounder: an OpenAI-compatible chat model points at a target.

The on-device Gemma 4 E2B grounder (`skyfall_vision.GemmaGrounder`) is free but
weak on small image-only links. This grounder asks a hosted vision model
through the local Magpie gateway (default http://127.0.0.1:3425/v1) for the
same answer: a point on the 0-1000 grid mapped onto the shot's frame by
`skyfall_vision.grid_to_point`.

    grounder = DeepSeekGrounder()                 # opencode-zen-free deepseek-v4.1-flash-free
    grounder = make_grounder("deepseek")          # or SKYFALL_GROUNDER=deepseek
    grounder = make_grounder("gemma")             # on-device fallback (default)

Environment:
    SKYFALL_GROUNDER          gemma | deepseek (selects make_grounder's default)
    SKYFALL_VISION_MODEL      model id served by the gateway
    SKYFALL_VISION_BASE_URL   gateway base URL (default http://127.0.0.1:3425/v1)
    SKYFALL_VISION_API_KEY    optional bearer token (the local gateway needs none)
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from .skyfall_vision import GroundResult, Shot, grid_to_point

DEFAULT_MODEL = "opencode-zen-free/deepseek-v4.1-flash-free"
DEFAULT_BASE_URL = "http://127.0.0.1:3425/v1"

SYSTEM_PROMPT = (
    "You point at a UI element in a screenshot. Answer with one JSON object: "
    '{"point": [y, x]} where y and x are integers on a 0-1000 grid over the '
    "whole image (y from the top, x from the left). No prose."
)

_POINT_JSON = re.compile(r'"?point"?\s*:\s*\[\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*\]')
_RANGE = re.compile(r"\[\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*\]")


def parse_point(raw: str) -> tuple[int, int] | None:
    """(y, x) on the 0-1000 grid from the model reply, or None."""
    for pattern in (_POINT_JSON, _RANGE):
        match = pattern.search(raw or "")
        if match:
            y, x = int(round(float(match.group(1)))), int(round(float(match.group(2))))
            if 0 <= y <= 1000 and 0 <= x <= 1000:
                return y, x
    return None


class DeepSeekGrounder:
    """Chat-completions vision grounder (OpenAI-compatible, via Magpie)."""

    name = "deepseek-vision"

    def __init__(self, *, model: str | None = None, base_url: str | None = None,
                 api_key: str | None = None, timeout: float = 90.0):
        self.model = model or os.environ.get("SKYFALL_VISION_MODEL") or DEFAULT_MODEL
        self.base_url = (base_url or os.environ.get("SKYFALL_VISION_BASE_URL")
                         or DEFAULT_BASE_URL).rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get(
            "SKYFALL_VISION_API_KEY", "")
        self.timeout = float(timeout)
        self.calls = 0
        self.call_ms: list[float] = []

    def warm(self) -> float:
        return 0.0

    def close(self) -> None:
        return None

    def build_messages(self, shot: Shot, target: str) -> list[dict]:
        data = base64.b64encode(Path(shot.path).read_bytes()).decode("ascii")
        return [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": [
                {"type": "image_url",
                 "image_url": {"url": f"data:image/png;base64,{data}"}},
                {"type": "text",
                 "text": f'Point to the {target}. Answer JSON: {{"point": [y, x]}}.'},
            ]},
        ]

    def ground(self, shot: Shot, target: str) -> GroundResult:
        started = time.perf_counter()
        payload = {"model": self.model, "messages": self.build_messages(shot, target),
                   "temperature": 0, "max_tokens": 400}
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {self.api_key}"} if self.api_key else {})},
            method="POST")
        body: dict | None = None
        last_error = ""
        for attempt in range(4):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    body = json.loads(response.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                last_error = f"HTTPError {exc.code}: {exc.reason}"
                if exc.code in (429, 500, 502, 503, 504):
                    time.sleep(2.0 * (attempt + 1))
                    continue
                break
            except (urllib.error.URLError, TimeoutError, ValueError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                time.sleep(1.0 * (attempt + 1))
        if body is None:
            return GroundResult(point=None, raw="", call_ms=(time.perf_counter() - started) * 1000,
                                error=last_error)
        if "error" in body and not body.get("choices"):
            return GroundResult(point=None, raw="", call_ms=(time.perf_counter() - started) * 1000,
                                error=str(body["error"])[:200])
        choices = body.get("choices") or []
        message = (choices[0].get("message") or {}) if choices else {}
        raw = str(message.get("content") or "")
        call_ms = (time.perf_counter() - started) * 1000.0
        grid = parse_point(raw)
        point = grid_to_point(grid, shot)
        self.calls += 1
        self.call_ms.append(call_ms)
        return GroundResult(point=point, grid=grid, raw=raw, call_ms=call_ms,
                            error="" if point is not None else "no usable point in the reply")


def make_grounder(kind: str | None = None):
    """Grounder by name: 'gemma' (on-device) or 'deepseek' (HTTP via Magpie)."""
    from .skyfall_vision import GemmaGrounder

    chosen = (kind or os.environ.get("SKYFALL_GROUNDER", "gemma") or "gemma").strip().lower()
    if chosen in ("deepseek", "http", "magpie", "deepseek-vision"):
        return DeepSeekGrounder()
    return GemmaGrounder()
