"""Model adapters: one streaming interface, mock or OpenAI-compatible.

Every backend behind this interface gets frames as already-scaled images and
answers in the line DSL, so swapping a cheap API for a self-hosted VLM later
is a one-line change (the repo's `ModelSessionAdapter`, in miniature).
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Iterator


@dataclass
class ModelReply:
    chunks: Iterator[str]
    ttft_ms: float = 0.0

    def collect(self) -> str:
        return "".join(self.chunks)


class MockVLM:
    """Scripted backend: deterministic output, tunable synthetic latency.

    Used for the latency harness so stage costs are visible without keys.
    """

    def __init__(self, script: str, ttft_ms: float = 320.0, tps: float = 60.0):
        self.script = script
        self.ttft_ms = ttft_ms
        self.tps = tps

    def stream(self, *, frames: list[str], prompt: str) -> ModelReply:
        delay = self.ttft_ms / 1000
        chunk_chars = max(int(1200 / self.tps * 4), 4)

        def gen() -> Iterator[str]:
            time.sleep(delay)
            for i in range(0, len(self.script), chunk_chars):
                if i:
                    time.sleep(chunk_chars / 4 / self.tps)
                yield self.script[i:i + chunk_chars]

        return ModelReply(gen(), self.ttft_ms)


@dataclass
class OpenAICompatVLM:
    """Any OpenAI-compatible /chat/completions endpoint, streaming SSE.

    Works for hosted multimodal APIs and for local vLLM/SGLang servers; the
    system prompt is kept byte-stable so prefix caching actually hits.
    """

    base_url: str
    model: str
    api_key: str
    system_prompt: str
    max_tokens: int = 96
    temperature: float = 0.0
    extra_body: dict = field(default_factory=dict)

    def stream(self, *, frames: list[str], prompt: str) -> ModelReply:
        content: list[dict] = [{"type": "text", "text": prompt}]
        for url in frames:
            content.append({"type": "image_url", "image_url": {"url": url}})
        body = {
            "model": self.model,
            "stream": True,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": content},
            ],
            **self.extra_body,
        }
        req = urllib.request.Request(
            f"{self.base_url.rstrip('/')}/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self.api_key}",
                     "Content-Type": "application/json"},
        )
        started = time.perf_counter()
        resp = urllib.request.urlopen(req, timeout=60)
        ttft: list[float] = []

        def gen() -> Iterator[str]:
            for raw in resp:
                line = raw.decode().strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    delta = json.loads(payload)["choices"][0]["delta"]
                except (KeyError, IndexError, json.JSONDecodeError):
                    continue
                text = delta.get("content") or ""
                if text:
                    if not ttft:
                        ttft.append((time.perf_counter() - started) * 1000)
                    yield text

        reply = ModelReply(gen(), 0.0)
        return reply


def from_env(provider: str, model: str | None = None,
             system_prompt: str = "") -> "OpenAICompatVLM":
    """Build an adapter from a provider preset and its env key."""
    from .providers import PRESETS

    if provider not in PRESETS:
        raise SystemExit(f"unknown provider {provider!r}; one of {', '.join(PRESETS)}")
    preset = PRESETS[provider]
    if not preset.key:
        raise SystemExit(f"{preset.key_env} is not set in this shell")
    return OpenAICompatVLM(base_url=preset.base_url, model=model or preset.model,
                           api_key=preset.key, system_prompt=system_prompt)
