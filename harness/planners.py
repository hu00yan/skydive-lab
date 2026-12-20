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
    """External CUA baseline: Simular's `box` desktop over MCP.

    box does not hand out one step at a time. Its cheapest correct tier is a
    whole accessibility-tree plan in a single call (`gui_plan`), with a script
    tier and a single-observation tier below it; see docs/simular-surface.md.
    So a "step" here is one tier decision, and the planner is driven per task
    rather than per loop tick.
    """

    def __init__(self, client=None, url: str = "https://relay.simular.cloud/mcp",
                 token: str | None = None, box: str = "main"):
        if client is None:
            from .simular import SimularClient
            client = SimularClient(url, token if token is not None
                                   else os.environ.get("SIMULAR_MCP_TOKEN", ""), box)
        self.client = client
        self.box = box

    @property
    def ready(self) -> bool:
        return bool(getattr(self.client, "ready", False))

    def plan(self, steps: list[dict], save: str | None = None) -> dict:
        """Run a whole GUI plan in one call; returns {ok, done, ms, trace}."""
        if not self.ready:
            raise RuntimeError(
                "Simular MCP needs OAuth: run `opencode mcp auth box`, then "
                "SimularClient(token=token_from_opencode_db()) or SIMULAR_MCP_TOKEN.")
        args = {"steps": steps}
        if save:
            args["save"] = save
        return self.client.call("gui_plan", **args)

    def observe(self) -> dict:
        """One observation: windows plus accessibility elements and centers."""
        if not self.ready:
            raise RuntimeError("Simular MCP needs OAuth: run `opencode mcp auth box`")
        return self.client.state()

    def next_step(self, task: str, history: History) -> Step | None:
        """Not supported: box plans a task, it does not tick a loop."""
        raise NotImplementedError(
            "box plans a whole task per call; use plan(steps) or observe() instead")
