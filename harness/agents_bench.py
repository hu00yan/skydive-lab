"""Benchmark-only: Agent S on our frozen step script, scored by our own pins.

Off by default and imported by nothing on the product path: the loop, the CLI
and `harness/policy.py` do not know this module exists. It exists so one
foreign agent (simular-ai/Agent-S, `gui-agents` 0.3.2, Agent S3) can be run on
the same instructions, the same frozen window screenshot and the same truth
pins as our three arms.

Two deliberate choices:

* **Their plan is code; we never execute it.** `AgentS3.predict` resolves the
  plan through their grounding model into `pyautogui` calls, so the point they
  would click is already in the text it returns. We read the point out of
  `exec_code` and score it. Nothing they emit reaches this machine's pointer.
* **Their cost is their cost.** The grounding model runs inside their
  `predict`, so every token it spends is counted here, not hidden.

Scoring is ours, not theirs: a point lands when it falls inside the pin's rect
(see `harness/pins.py`), which is the same rule the three arms are judged by.
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import re
import subprocess
import time
from pathlib import Path

DEFAULT_MODEL = "gemini-3.5-flash"
DEFAULT_BASE = "https://generativelanguage.googleapis.com/v1beta/openai/"
DEFAULT_KEY_ENV = "GEMINI_API_KEY"

POINT_RE = re.compile(
    r"pyautogui\.(?:click|moveTo|doubleClick|tripleClick)\(\s*(?:x\s*=\s*)?(\d+)\s*,\s*(?:y\s*=\s*)?(\d+)")


class Meter:
    """Every chat-completions call their agent makes, with its token counts.

    `grounding_calls` is counted separately because the grounding model is a
    second model with its own prompt: their architecture is planner + point
    predictor, and a head-to-head that only counted the planner would price
    half their agent.
    """

    def __init__(self) -> None:
        self.calls = 0
        self.grounding_calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.per_call: list[dict] = []

    def record(self, model: str, usage, ms: float) -> None:
        self.calls += 1
        prompt = int(getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
        completion = int(getattr(usage, "completion_tokens", 0) or 0) if usage else 0
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        self.per_call.append({"model": model, "prompt": prompt, "completion": completion,
                              "ms": round(ms, 1)})

    def reset(self) -> None:
        self.calls = self.grounding_calls = 0
        self.prompt_tokens = self.completion_tokens = 0
        self.per_call = []

    def as_dict(self) -> dict:
        return {"calls": self.calls, "grounding_calls": self.grounding_calls,
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "total_tokens": self.prompt_tokens + self.completion_tokens}


def install_meter(meter: Meter):
    """Count calls without touching their code: wrap the client they build."""
    from openai.resources.chat.completions import Completions

    original = Completions.create

    def counting(self, *args, **kwargs):
        started = time.perf_counter()
        response = original(self, *args, **kwargs)
        meter.record(str(kwargs.get("model") or ""), getattr(response, "usage", None),
                     (time.perf_counter() - started) * 1000)
        return response

    Completions.create = counting

    def undo() -> None:
        Completions.create = original

    return undo


def parse_point(exec_code: str) -> dict | None:
    """The click point their grounding produced, in their screen coordinate space."""
    if not exec_code:
        return None
    hit = POINT_RE.search(exec_code)
    if hit is None:
        return None
    return {"x": int(hit.group(1)), "y": int(hit.group(2)),
            "raw": exec_code.strip()[:400]}


def score(point: dict, pin) -> dict:
    """Inside the pin's rect, and how far from its centre.

    A pin carries the rect captured from the tree (`harness/pins.py`); an arm
    lands when its point is inside that rect, which is a stricter test than
    "closer to the right element than to any other" and needs no tolerance.
    """
    x, y = point["x"], point["y"]
    inside = (pin.x <= x < pin.x + pin.w) and (pin.y <= y < pin.y + pin.h)
    cx, cy = pin.x + pin.w // 2, pin.y + pin.h // 2
    err = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
    return {"inside": bool(inside), "err_px": round(err, 1), "point": [x, y],
            "pin": [pin.x, pin.y, pin.w, pin.h]}


def capture_window(path: Path, window_id: int, *, frame: list[int],
                   scale: float) -> dict:
    """One window, no shadow, so the image maps onto the AX rect by `scale`.

    `screencapture -o` drops the shadow that `driver.capture` keeps; without it
    a 2104 px wide grab of a 940 pt window would need an offset nobody
    documented.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["screencapture", "-x", "-o", "-t", "png", "-l", str(int(window_id)),
                    str(path)], check=True, timeout=20, capture_output=True)
    from struct import unpack
    with open(path, "rb") as handle:
        head = handle.read(33)
    width, height = unpack(">II", head[16:24])
    expected = (round(frame[2] * scale), round(frame[3] * scale))
    return {"path": str(path), "size": [width, height], "expected": list(expected),
            "maps_exactly": (width, height) == expected}


def png_b64(path: Path) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode("ascii")


class TheirArm:
    """Agent S3 behind one call: `decide(ask, shot) -> one point or nothing`.

    A fresh agent per step, because their prompt is task-scoped: each of our
    steps is an independent instruction, so carrying a trajectory across steps
    would be a different (and easier) test than the one the arms face.
    """

    def __init__(self, *, model: str = DEFAULT_MODEL, base_url: str = DEFAULT_BASE,
                 api_key: str | None = None, screen: tuple[int, int],
                 grounding: tuple[int, int], platform: str = "darwin",
                 reflection: bool = True, trajectory: int = 8) -> None:
        import os

        from gui_agents.s3.agents.agent_s import AgentS3
        from gui_agents.s3.agents.grounding import OSWorldACI

        key = api_key or os.environ.get(DEFAULT_KEY_ENV, "")
        self.params = {"engine_type": "openai", "model": model, "base_url": base_url,
                       "api_key": key}
        self.ground_params = {**self.params, "grounding_width": grounding[0],
                             "grounding_height": grounding[1]}
        self.aci = OSWorldACI(env=None, platform=platform,
                              engine_params_for_generation=self.params,
                              engine_params_for_grounding=self.ground_params,
                              width=screen[0], height=screen[1])
        self.agent = AgentS3(self.params, self.aci, platform=platform,
                             max_trajectory_length=trajectory,
                             enable_reflection=reflection)
        self.model = model
        self.meter = Meter()
        # Count their point predictor too: it is a second model call the
        # completions meter above does not always see (their grounding client
        # is built lazily and with its own arguments).
        original_coords = self.aci.generate_coords

        def counting_coords(*args, **kwargs):
            self.meter.grounding_calls += 1
            return original_coords(*args, **kwargs)

        self.aci.generate_coords = counting_coords
        self._undo = install_meter(self.meter)

    def decide(self, ask: str, shot: Path) -> dict:
        self.meter.reset()
        # `encode_image` opens a str as a *path* and base64-encodes bytes, so a
        # path is the one form that works for both of their code paths.
        observation = {"screenshot": str(shot)}
        started = time.perf_counter()
        error = None
        info: dict = {}
        actions: list[str] = []
        noise = io.StringIO()
        try:
            # They print (`RAW GROUNDING MODEL RESPONSE:`) on the library's own
            # stdout; keep it out of ours, and out of any exception text.
            with contextlib.redirect_stdout(noise):
                info, actions = self.agent.predict(instruction=ask, observation=observation)
        except Exception as exc:  # their loop raises on unparseable plans
            error = f"{type(exc).__name__}: {exc}"[:400]
        ms = (time.perf_counter() - started) * 1000
        exec_code = (info or {}).get("exec_code") or (actions[0] if actions else "")
        point = parse_point(exec_code)
        return {"ask": ask, "ms": round(ms, 1), "point": point,
                "plan": (info or {}).get("plan"),
                "plan_code": (info or {}).get("plan_code"),
                "exec_code": exec_code,
                "reflection": (info or {}).get("reflection"),
                "meter": self.meter.as_dict(), "error": error,
                "stdout": noise.getvalue()[-400:]}

    def close(self) -> None:
        self._undo()


def summarize(rows: list[dict]) -> dict:
    landed = [r for r in rows if r.get("landed")]
    timed = sorted(r["ms"] for r in rows if r.get("ms") is not None)
    tokens = sum((r.get("meter") or {}).get("total_tokens", 0) for r in rows)
    calls = sum((r.get("meter") or {}).get("calls", 0) for r in rows)

    def pct(values: list[float], q: float) -> float:
        if not values:
            return 0.0
        return round(values[min(len(values) - 1, int(round(q * (len(values) - 1))))], 1)

    return {"n": len(rows), "landed": len(landed), "p50_ms": pct(timed, 0.5),
            "p95_ms": pct(timed, 0.95), "calls": calls, "tokens": tokens,
            "tokens_per_step": round(tokens / len(rows), 1) if rows else 0}


def dump(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1, ensure_ascii=False))
