"""Planners decide *what* to do; they never decide *where* it is.

A planner returns an intent (a target description plus an action) or picks one
candidate out of the list the harness already found. Coordinates come from the
elements, so a hallucinated position cannot reach the mouse.
"""

from __future__ import annotations

import json
import os
import urllib.request
from dataclasses import dataclass, field

from .elements import Element


@dataclass
class Step:
    target: str            # description of the element to act on
    action: str = "click"  # click | type | key
    text: str = ""
    expect: str | None = None
    note: str = ""


@dataclass
class History:
    steps: list[tuple[Step, str]] = field(default_factory=list)  # (step, outcome)

    def add(self, step: Step, outcome: str) -> None:
        self.steps.append((step, outcome))

    @property
    def failures(self) -> int:
        return sum(1 for _, o in self.steps if o not in ("ok", "dry-run"))


class ScriptedPlanner:
    """Deterministic planner: a list of steps, used by tests and demos."""

    def __init__(self, steps: list[Step]):
        self.steps = steps
        self._i = 0

    def next_step(self, task: str, history: History) -> Step | None:
        if self._i >= len(self.steps):
            return None
        step = self.steps[self._i]
        self._i += 1
        return step

    def choose(self, query: str, candidates: list[Element]) -> Element | None:
        return None  # scripted steps carry exact labels


class ModelPlanner:
    """Picks among candidate labels with a chat model. No coordinates, ever."""

    def __init__(self, model: str, api_key_env: str = "OPENROUTER_API_KEY",
                 base_url: str = "https://openrouter.ai/api/v1"):
        self.model = model
        self.base_url = base_url
        self.key = os.environ.get(api_key_env, "")

    def _ask(self, prompt: str, max_tokens: int = 200) -> str:
        body = json.dumps({"model": self.model, "max_tokens": max_tokens, "temperature": 0,
                           "messages": [{"role": "user", "content": prompt}]}).encode()
        req = urllib.request.Request(f"{self.base_url}/chat/completions", data=body,
                                     headers={"Authorization": f"Bearer {self.key}",
                                              "content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.load(r)
        return ((d.get("choices") or [{}])[0].get("message", {}).get("content") or "").strip()

    def choose(self, query: str, candidates: list[Element]) -> Element | None:
        if not candidates or not self.key:
            return None
        listing = "\n".join(f"{i}. {c.role} {c.label!r}" for i, c in enumerate(candidates))
        answer = self._ask(f"Target: {query}\nCandidates:\n{listing}\n"
                           "Reply with the single number of the best candidate, or 0.")
        for token in answer.replace(",", " ").split():
            if token.isdigit():
                idx = int(token)
                return candidates[idx] if 0 < idx < len(candidates) + 1 else None
        return None

    def next_step(self, task: str, history: History) -> Step | None:
        """One-step-at-a-time planning from the visible screen."""
        return None


class McpPlanner:
    """External CUA baseline (Simular box and friends) over MCP.

    The remote endpoint needs OAuth: run `opencode mcp auth box` once, then the
    token lives outside this process. Until then this planner stays inert so a
    missing credential cannot look like a model failure.
    """

    def __init__(self, url: str, token: str | None = None):
        self.url = url
        self.token = token or os.environ.get("SIMULAR_MCP_TOKEN", "")

    @property
    def ready(self) -> bool:
        return bool(self.token)

    def next_step(self, task: str, history: History) -> Step | None:
        if not self.ready:
            raise RuntimeError(
                "Simular MCP needs OAuth: run `opencode mcp auth box` first, "
                "then export SIMULAR_MCP_TOKEN or wire the OAuth client here.")
        raise NotImplementedError("wire tools/call against the MCP endpoint")
