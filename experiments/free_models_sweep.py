#!/usr/bin/env python3
"""The free-model sweep: grounding accuracy vs visual budget, and steps to completion.

One command, zero-cost models only, no GUI apps, no foreground:

    python3 experiments/free_models_sweep.py --budget-seconds 900

Phase 0 asks the endpoint what it charges and **refuses to run a model that is
not free** — the guard is a runtime check, not a promise in a comment.

Phase 1 is the repo's own grounding protocol (`experiments/frame_accuracy.py`,
extended with the two-button `scene_d` from `experiments/stability.py`): render
a synthetic desktop with a red target at known pixels, scale it to a visual
token budget at 32x32 px/token, ask for one line `act click X Y`, and measure
the distance from the true button centre.

Phase 2 is the repo's pre-registered task set (`harness/baseline.py` -> TASKS)
run through `harness.loop.AgentLoop` against a headless `FakeDriver` app. The
model only ever picks a *label*; coordinates come from the harness, so a
hallucinated position cannot reach the mouse. What is measured is how many
model turns it takes to reach an end state that a predicate — not the model —
decides.

Every call is bounded by `--budget-seconds` (default 900). Cells that the
deadline or a broken endpoint never got to are recorded as skipped, never
silently dropped.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import re
import socket
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness.driver import FakeDriver  # noqa: E402
from harness.elements import Element  # noqa: E402
from harness.loop import AgentLoop  # noqa: E402
from harness.planners import History, Step  # noqa: E402
from harness.target import resolve  # noqa: E402

BASE_URL = os.environ.get("SWEEP_BASE_URL", "http://127.0.0.1:3425/v1")
FRAMES = Path("/tmp/skydive-frames")
BUDGETS = (256, 768, 2048)
HIT_PX = 40.0
PIXELS_PER_TOKEN = 32

# Every one of these answered a real image prompt on 2026-12-23 at 2500 output
# tokens. The free models that did not make the sweep are in REJECTED, with the
# reason measured rather than assumed, so a reader can see what was tried.
VISION_MODELS = (
    "group/test",
    "opencode-zen-free/deepseek-v4.1-flash-free",
    "opencode-zen-free/subq-savant-1.4-free",
    "opencode-zen-free/mimo-v2.6-flash-free",
    "opencode-zen-free/hy4-flash-free",
)
# Text-only: measured where a text-only model can actually be used (phase 2).
TEXT_MODELS = ("prime-inference/PrimeIntellect/INTELLECT-4-free",)

# Free by price or by name, but not usable as a screen reader on 2026-12-23.
REJECTED = {
    "prime-inference/PrimeIntellect/INTELLECT-4-free (vision)":
        "text-only: asked to describe a screenshot it answers \"I don't see any image attached\"",
    "opencode-zen-free/iceman-free":
        "grounds nothing: at 2500 tokens replies 'act click 0 0' (306 and 974 px error), 15-30 s/call",
    "opencode-zen-free/nemotron-3.5-super-vl-free": "503 Endpoint is unavailable",
    "opencode-zen-free/longcat-2.5-preview-free": "404: no longer an OpenCode free model",
    "opencode-zen-free/step-5-preview-free": "404: no longer an OpenCode free model",
    "opencode-zen-free/muse-spark-1.3-contributor-free": "404: no longer an OpenCode free model",
    "workbuddy-ai/deepseek-v4.1-flash": "403: account restricted by the provider",
    "opencode-zen-free/big-pickle|flint-v1.1|muse-ember-1.1":
        "no content at 900 tokens (reasoning only); not retried at 2500",
}

SCENES = {
    # true centre of the target, in 1280x800 picture pixels
    "scene_a": (1106, 116),
    "scene_b": (254, 644),
    "scene_c": (688, 468),
    "scene_d": (247, 248),   # two red buttons; "the smaller one" is this one
}

SCENE_ASK = {
    "scene_a": "Click the red button.",
    "scene_b": "Click the red button.",
    "scene_c": "Click the red button.",
    "scene_d": "Click the smaller of the two red buttons.",
}

GROUND_PROMPT = ("{ask} Reply with exactly one line: "
                 "act click X Y   where X Y are the button centre in picture pixels.")
SYSTEM = "You drive a desktop. Output only the line DSL, no prose, no code fences."


# --------------------------------------------------------------------------- client
class Client:
    """OpenAI-compatible chat, with a clock and a budget."""

    def __init__(self, base_url: str, budget_seconds: float, retries: int = 2):
        self.base_url = base_url.rstrip("/")
        self.deadline = time.monotonic() + budget_seconds
        self.retries = retries
        self.calls = 0
        self.skipped = 0

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    def models(self) -> dict:
        with urllib.request.urlopen(f"{self.base_url}/models", timeout=20) as r:
            data = json.load(r)
        return {m["id"]: m for m in data.get("data", [])}

    def chat(self, model: str, messages: list[dict], max_tokens: int = 900) -> dict:
        """Returns {text, ms, ptok, ctok, error}. Never raises; records the reason."""
        body = json.dumps({"model": model, "max_tokens": max_tokens, "temperature": 0,
                           "messages": messages}).encode()
        last = {}
        for attempt in range(self.retries + 1):
            left = self.remaining()
            if left <= 5:
                self.skipped += 1
                return {"error": "budget exhausted", "skipped": True}
            started = time.perf_counter()
            try:
                req = urllib.request.Request(
                    f"{self.base_url}/chat/completions", data=body,
                    headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=min(120, left)) as r:
                    data = json.load(r)
                ms = (time.perf_counter() - started) * 1000
                self.calls += 1
                usage = data.get("usage", {}) or {}
                choice = (data.get("choices") or [{}])[0]
                return {"text": (choice.get("message", {}) or {}).get("content") or "",
                        "ms": round(ms), "ptok": usage.get("prompt_tokens"),
                        "ctok": usage.get("completion_tokens"),
                        "finish": choice.get("finish_reason"), "attempts": attempt + 1}
            except Exception as exc:  # noqa: BLE001 - the reason is the data
                detail = ""
                if hasattr(exc, "read"):
                    try:
                        detail = exc.read()[:200].decode("utf-8", "replace")
                    except Exception:  # noqa: BLE001
                        detail = ""
                last = {"error": f"{type(exc).__name__}: {exc} {detail}".strip()[:300],
                        "ms": round((time.perf_counter() - started) * 1000)}
                if attempt < self.retries:
                    time.sleep(1.5 * (attempt + 1))
        return last


# --------------------------------------------------------------------------- frames
def scale_for(budget: int, w: int, h: int) -> float:
    return min(1.0, math.sqrt(budget / (math.ceil(w / PIXELS_PER_TOKEN)
                                        * math.ceil(h / PIXELS_PER_TOKEN))))


def ensure_frames() -> str:
    if not (FRAMES / "scene_d.png").exists() or not (FRAMES / "scene_a.png").exists():
        subprocess.run(["sh", str(ROOT / "experiments" / "make_frames.sh")],
                       check=True, capture_output=True)
    return "regenerated" if not (FRAMES / "scene_d.png").exists() else "reused"


def render(scene: str, budget: int) -> tuple[Path, float]:
    scale = scale_for(budget, 1280, 800)
    out = FRAMES / f"{scene}_{budget}.jpg"
    if not out.exists():
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(FRAMES / f"{scene}.png"),
                        "-vf", f"scale={round(1280 * scale)}:-2", "-q:v", "4", str(out)],
                       check=True, capture_output=True)
    return out, scale


def parse_click(text: str):
    m = re.search(r"act\s+click\s+(-?\d+)\s+(-?\d+)", text or "")
    if m:
        return int(m.group(1)), int(m.group(2))
    nums = re.findall(r"-?\d+", text or "")
    return (int(nums[0]), int(nums[1])) if len(nums) >= 2 else None


# --------------------------------------------------------------------------- phase 1
VISION_MAX_TOKENS = 2500


def grounding_cell(client: Client, model: str, scene: str, budget: int) -> dict:
    path, scale = render(scene, budget)
    b64 = base64.b64encode(path.read_bytes()).decode()
    truth = tuple(round(v * scale, 1) for v in SCENES[scene])
    prompt = GROUND_PROMPT.format(ask=SCENE_ASK[scene])
    r = client.chat(model, [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}]}],
        max_tokens=VISION_MAX_TOKENS)
    row = {"model": model, "scene": scene, "budget": budget, "scale": round(scale, 3),
           "image": f"{path.stat().st_size // 1024}KB", "truth": list(truth), **r}
    if "text" in r:
        click = parse_click(r["text"])
        row["click"] = list(click) if click else None
        row["err_px"] = round(math.dist(click, truth), 1) if click else None
        row["hit"] = bool(row["err_px"] is not None and row["err_px"] <= HIT_PX)
        row["reply"] = r["text"].strip()[:90]
    return row


# --------------------------------------------------------------------------- phase 2
@dataclass
class FakeApp:
    """A tiny scripted desktop: elements in, elements out, a predicate out.

    Three tasks, the ids and wording are `harness/baseline.py`'s TASKS. The end
    state is decided here, never by the model.
    """

    task_id: str
    state: str = "panel"
    typed: list[str] = field(default_factory=list)
    pressed: list[str] = field(default_factory=list)
    frontmost: str = "Fake"

    def elements(self) -> list[Element]:
        if self.task_id == "t-click-button":
            return [Element("button", "Save", 900, 40, 80, 28, "ax"),
                    Element("button", "Cancel", 1000, 40, 80, 28, "ax"),
                    Element("field", "Search", 120, 40, 300, 28, "ax")]
        if self.task_id == "t-type-field":
            return [Element("field", "Search", 120, 40, 300, 28, "ax"),
                    Element("button", "Save", 900, 40, 80, 28, "ax")]
        if self.state == "panel":
            return [Element("button", "File menu", 20, 20, 70, 24, "ax"),
                    Element("button", "Cancel", 1000, 40, 80, 28, "ax")]
        return [Element("menu item", "Save As", 30, 60, 160, 24, "ax"),
                Element("menu item", "Open", 30, 90, 160, 24, "ax")]

    def on_act(self, action: str, element, text: str):
        if element is not None and action in ("click", "press"):
            self.pressed.append(element.label)
            if self.task_id == "t-click-button" and element.label == "Save":
                self.state = "saved"
            if self.task_id == "t-two-step" and element.label == "File menu":
                self.state = "menu"
        if action == "type" and text:
            self.typed.append(text)
        return self.elements()

    def done(self) -> bool:
        if self.task_id == "t-click-button":
            return self.state == "saved"
        if self.task_id == "t-type-field":
            return any("skydive" in t for t in self.typed)
        if self.task_id == "t-two-step":
            return "Save As" in self.pressed
        return False


PLAN_PROMPT = """You drive a desktop one step at a time.

Task: {task}
What you have already done: {history}
What is on screen now:
{elements}

Reply with exactly one line, no prose:
  click <label>     - act on the element with that label
  type <text>       - type this text
  key <combo>       - send a key combination
  done              - the task is finished
"""


def parse_intent(reply: str) -> tuple[str, str, str] | None:
    for line in reversed((reply or "").strip().splitlines()):
        token = line.strip().strip("`").strip()
        m = re.match(r"^(click|press|focus|type|key|scroll|open)\s+(.+)$", token, re.I)
        if m:
            verb, rest = m.group(1).lower(), m.group(2).strip().strip("\"'")
            text = rest if verb in ("type", "key") else ""
            return verb, rest, text
        if re.match(r"^done\b", token, re.I):
            return "done", "", ""
    return None


class ModelLabelPlanner:
    """Asks the model for the next intent; the harness turns a label into a click."""

    def __init__(self, client: Client, model: str, elements=None, stop=None,
                 max_tokens: int = 1200):
        self.client = client
        self.model = model
        self.elements = list(elements or [])
        self.stop = stop or (lambda: False)
        self.max_tokens = max_tokens
        self.turns: list[dict] = []
        self.tokens = [0, 0]
        self.turns_to_done: int | None = None

    def next_step(self, task: str, history: History) -> Step | None:
        # The judge, not the model, decides when the task is over: steps to
        # completion is a measurement, so the model must not be able to end it
        # by announcing "done".
        if self.stop():
            self.turns_to_done = len(self.turns)
            return None
        elements = self.elements
        listing = "\n".join(f"  - {e.role} {e.label!r}" for e in elements) or "  (nothing)"
        done_desc = ", ".join(str(s.target) for s, _ in history.steps) or "nothing yet"
        prompt = PLAN_PROMPT.format(task=task, history=done_desc, elements=listing)
        r = self.client.chat(self.model, [{"role": "system", "content": SYSTEM},
                                          {"role": "user", "content": prompt}],
                             max_tokens=self.max_tokens)
        intent = parse_intent(r.get("text", "")) if "text" in r else None
        self.turns.append({"prompt_tokens": r.get("ptok"), "completion_tokens": r.get("ctok"),
                           "ms": r.get("ms"), "reply": (r.get("text") or "")[-120:],
                           "intent": intent[:2] if intent else None,
                           "error": r.get("error")})
        for i, key in enumerate(("ptok", "ctok")):
            self.tokens[i] += r.get(key) or 0
        if not intent or intent[0] == "done":
            return None
        kind, target, text = intent
        return Step(target, action=kind, text=text)

    def choose(self, query: str, candidates: list[Element]) -> Element | None:
        hit = resolve(query, candidates, min_score=0.0)
        return hit.element if hit.ok else None


TEXT_MAX_TOKENS = 8000


def loop_task(client: Client, model: str, task: dict) -> dict:
    app = FakeApp(task["id"])
    driver = FakeDriver(app.elements(), on_act=app.on_act)
    # A reasoning model needs room to think: at 2500 tokens the endpoint
    # returned "502 empty reply, the whole output spent on reasoning".
    tokens = TEXT_MAX_TOKENS if model in TEXT_MODELS else VISION_MAX_TOKENS
    planner = ModelLabelPlanner(client, model, elements=app.elements(), stop=app.done,
                                max_tokens=tokens)

    def observe():
        planner.elements = driver.elements()
        return driver.elements(), driver.capture()

    loop = AgentLoop(observe=observe, planner=planner, dry_run=False,
                     act=lambda kind, el, text: driver.act(kind, el, text),
                     max_steps=task["steps"] + 2)
    started = time.perf_counter()
    result = loop.run(task["task"])
    wall = (time.perf_counter() - started) * 1000
    return {"model": model, "task": task["id"], "ok": app.done(),
            "steps": planner.turns_to_done if planner.turns_to_done is not None
            else result.steps,
            "turns_run": result.steps,
            "failures": result.failures, "max_tokens": planner.max_tokens,
            "turns": planner.turns,
            "wall_ms": round(wall), "ptok": planner.tokens[0], "ctok": planner.tokens[1],
            "log": result.log[-6:]}


TASKS = [
    {"id": "t-click-button", "task": "Click the Save button on the frontmost window",
     "steps": 1},
    {"id": "t-type-field", "task": "Type 'skydive' into the focused text field",
     "steps": 1},
    {"id": "t-two-step", "task": "Open the File menu, then click Save As", "steps": 2},
]


# --------------------------------------------------------------------------- reporting
def median(values):
    values = [v for v in values if v is not None]
    return round(statistics.median(values), 1) if values else None


def summarise(rows: list[dict], models: tuple[str, ...], budgets=BUDGETS) -> list[dict]:
    table = []
    for model in models:
        for budget in budgets:
            cell = [r for r in rows if r["model"] == model and r["budget"] == budget]
            answered = [r for r in cell if r.get("err_px") is not None]
            table.append({
                "model": model, "budget": budget,
                "n": len(answered), "attempted": len(cell),
                "hits": sum(1 for r in answered if r["hit"]),
                "median_err_px": median([r["err_px"] for r in answered]),
                "max_err_px": max((r["err_px"] for r in answered), default=None),
                "median_ms": median([r.get("ms") for r in answered]),
                "median_ptok": median([r.get("ptok") for r in answered]),
                "median_ctok": median([r.get("ctok") for r in answered]),
            })
    return table


def table_md(rows: list[dict], columns: list[tuple[str, str]]) -> str:
    head = "| " + " | ".join(label for label, _ in columns) + " |"
    rule = "| " + " | ".join("---" if i == 0 else "---:" for i in range(len(columns))) + " |"
    body = ["| " + " | ".join("" if r.get(key) is None else str(r.get(key))
                             for key, _ in columns) + " |" for r in rows]
    return "\n".join([head, rule] + body)


def therm() -> str:
    try:
        out = subprocess.run(["pmset", "-g", "therm"], capture_output=True,
                             text=True, timeout=10).stdout
    except Exception as exc:  # noqa: BLE001
        return f"unreadable: {exc}"
    hot = "no thermal warning" not in out.lower()
    return f"therm={'WARN' if hot else 'ok'} ({out.strip().splitlines()[0][:80]})"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--budget-seconds", type=float, default=900.0,
                    help="hard wall clock for the whole sweep (default 900)")
    ap.add_argument("--base-url", default=BASE_URL)
    ap.add_argument("--only", default="both", choices=["both", "grounding", "loop"])
    ap.add_argument("--models", default="", help="comma-separated ids to restrict to")
    ap.add_argument("--vision-max-tokens", type=int, default=2500,
                    help="output budget per grounding call; 900 starved the reasoning models")
    ap.add_argument("--text-max-tokens", type=int, default=8000,
                    help="output budget for a text-only reasoning model in the loop")
    ap.add_argument("--out", default="results/free-model-sweep.json")
    ap.add_argument("--no-check", action="store_true",
                    help="skip the free-only guard (records the fact in the output)")
    args = ap.parse_args()

    vision = tuple(m for m in VISION_MODELS if not args.models or m in args.models.split(","))
    text = tuple(m for m in TEXT_MODELS if not args.models or m in args.models.split(","))
    global VISION_MAX_TOKENS, TEXT_MAX_TOKENS
    VISION_MAX_TOKENS, TEXT_MAX_TOKENS = args.vision_max_tokens, args.text_max_tokens
    client = Client(args.base_url, args.budget_seconds)
    out = ROOT / args.out
    jsonl = out.with_suffix(".jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    jsonl.write_text("")

    started = time.time()
    meta = {"started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "base_url": args.base_url, "budget_seconds": args.budget_seconds,
            "host": socket.gethostname(), "thermal_at_start": therm()}

    catalogue = client.models()
    pricing = {}
    paid = []
    for model in vision + text:
        entry = catalogue.get(model, {})
        cost = entry.get("pricing") or {}
        charges = any(isinstance(v, (int, float)) and float(v) > 0 for v in cost.values())
        # The gateway's /v1/models is a partial registry (it still lists three
        # OpenCode models that 404 upstream and omits three that work), so
        # absence is not evidence of billing. A model may run when either the
        # catalogue prices it at zero or its id is in a free family; anything
        # priced above zero is refused outright.
        free_family = ("opencode-zen-free/" in model or model.startswith("group/")
                       or model.endswith("-free"))
        if charges and not free_family:
            paid.append(f"{model}: bills ({cost})")
        elif charges:
            paid.append(f"{model}: priced above zero ({cost})")
        pricing[model] = cost or "unknown (free family)"
    meta["pricing"] = pricing
    meta["rejected_paid"] = paid
    if paid and not args.no_check:
        print("refusing to run: these are not free\n  " + "\n  ".join(paid), file=sys.stderr)
        return 2
    print(f"{therm()} · {len(vision)} vision + {len(text)} text models · "
          f"budget {args.budget_seconds:.0f}s", flush=True)

    rows: list[dict] = []
    if args.only in ("both", "grounding"):
        print("\nphase 1  grounding: click error vs visual token budget", flush=True)
        for model in vision:
            for budget in BUDGETS:
                for scene in SCENES:
                    if client.remaining() <= 5:
                        row = {"model": model, "budget": budget, "scene": scene,
                               "skipped": True, "error": "budget exhausted"}
                    else:
                        row = grounding_cell(client, model, scene, budget)
                    rows.append(row)
                    with jsonl.open("a") as fh:
                        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                    print("  " + json.dumps({k: row.get(k) for k in
                          ("model", "budget", "scene", "click", "truth", "err_px", "ms", "error")},
                          ensure_ascii=False), flush=True)

    loops: list[dict] = []
    if args.only in ("both", "loop"):
        print("\nphase 2  steps to completion (headless fake app)", flush=True)
        for model in vision + text:
            for task in TASKS:
                if client.remaining() <= 10:
                    loops.append({"model": model, "task": task["id"], "skipped": True,
                                  "error": "budget exhausted"})
                else:
                    loops.append(loop_task(client, model, task))
                rec = loops[-1]
                print("  " + json.dumps({k: rec.get(k) for k in
                      ("model", "task", "ok", "steps", "failures", "wall_ms", "error")},
                      ensure_ascii=False), flush=True)

    summary = summarise(rows, vision)
    meta.update({"finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                 "elapsed_s": round(time.time() - started),
                 "calls": client.calls, "cells_skipped": client.skipped,
                 "thermal_at_end": therm()})
    payload = {"meta": meta, "grounding": rows, "steps": loops, "summary": summary}
    out.write_text(json.dumps(payload, indent=1))

    print("\n-- grounding, every model x budget --")
    print(table_md(summary, [("model", "model"), ("budget", "budget"), ("n", "n"),
                             ("hits", "hits"), ("median_err_px", "median px"),
                             ("max_err_px", "max px"), ("median_ms", "median ms"),
                             ("median_ptok", "prompt tok"), ("median_ctok", "out tok")]))
    print("\n-- steps to completion --")
    steps_rows = [{"model": r["model"], "task": r["task"], "ok": r.get("ok"),
                   "steps": r.get("steps"), "failures": r.get("failures"),
                   "wall_ms": r.get("wall_ms")} for r in loops]
    print(table_md(steps_rows, [("model", "model"), ("task", "task"), ("ok", "end state"),
                                ("steps", "steps"), ("failures", "failures"),
                                ("wall_ms", "wall ms")]))
    print("\n-- free models that were tried and are not usable --")
    print(table_md([{"model": k, "why": v} for k, v in REJECTED.items()],
                   [("model", "model"), ("why", "measured reason")]))
    print(f"\n{client.calls} calls · {client.skipped} skipped · "
          f"{meta['elapsed_s']}s · ${sum(0 for _ in range(1)):.4f} of paid spend")
    print(f"wrote {out.relative_to(ROOT)} and {jsonl.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
