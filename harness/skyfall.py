"""Skyfall's on-device policy, headless, behind our planner contract.

The bundle is a Gemma 4 E2B fine-tune trained on accessibility-tree prompts and
shipped as a LiteRT-LM Core AI file (the text decoder runs on the Apple Neural
Engine). Skyfall's own decision is not free-text generation: it prefills a
prompt and scores one candidate id per element in a single pass, then softmaxes
over those scores. This module reproduces that exactly — the prompt strings are
copied byte for byte from `swift/Sources/SkyfallCore/Model.swift` and
`Router.swift`, and the scores come from the runtime's own `run_text_scoring` —
so the policy can propose a target without importing their app, their loop or
their permission model.

What this module does not do: it never acts. A policy proposes an element; our
driver verbs and our foreground gate do everything else.
"""

from __future__ import annotations

import math
import os
import re
import time
from dataclasses import dataclass, field

from .elements import Element
from .planners import History, Step


def model_ids() -> list[str]:
    """Skyfall's candidate alphabet: A-Z then a-z without `n` (51 ids)."""
    ids = [chr(c) for c in range(ord("A"), ord("Z") + 1)]
    ids += [chr(c) for c in range(ord("a"), ord("z") + 1) if chr(c) != "n"]
    return ids


ROUTE_ORDER = ("click", "press", "type", "scroll", "open", "answer", "decline", "ask")
ROUTE_LETTERS = ("A", "B", "C", "D", "E", "F", "G", "H")


def prefix_text(lines: str) -> str:
    return ("<|turn>system\nYou pick the UI element for the next step of a task. "
            "Elements of the frontmost screen, one per line as id role \"label\":\n"
            f"{lines}\nIf no listed element fits the task, answer none.\n"
            "Reply with only the element id (a single letter), or none.<turn|>\n"
            "<|turn>user\n")


def suffix_text(task: str) -> str:
    return f"{task}<turn|>\n<|turn>model\n"


def prefix_lines(candidates: list[tuple[str, str, str]]) -> str:
    return "\n".join(f'{i} {role} "{label}"' for i, role, label in candidates)


def router_prefix_text(app_name: str | None, summary: str, use_letters: bool = True) -> str:
    text = "<|turn>system\n"
    text += "You route one request to the Skyfall action that fulfils it.\n"
    if app_name:
        text += f"Frontmost app: {app_name}\n"
    if summary:
        text += f"Screen: {summary}\n"
    text += ("Routes: click = point at an element on the screen; press = a keyboard key or "
             "shortcut (cmd+l focuses a browser's address or search field); type = write text "
             "into a field; scroll = scroll the page up or down; open = open an app, or switch "
             "to an app the request implies (a 'show me the X' or 'show the X' request asks "
             "about something on the screen, not for an app); answer = answer a question about "
             "what is on the screen; decline = the screen cannot fulfil it; ask = unclear, ask "
             "the user.\n")
    if use_letters:
        letters = ", ".join(f"{ROUTE_LETTERS[i]} = {name}" for i, name in enumerate(ROUTE_ORDER))
        text += f"Answer with exactly one of the letters: {letters}.\n"
    else:
        text += f"Answer with exactly one of: {', '.join(ROUTE_ORDER)}.\n"
    text += "<turn|>\n"
    return text


def router_summary(elements: list[Element], max_items: int = 48, max_chars: int = 1400) -> str:
    lines: list[str] = []
    chars = 0
    for element in elements:
        if len(lines) >= max_items:
            break
        label = element.label[:60]
        line = element.role if not label else f'{element.role} "{label}"'
        chars += len(line) + 2
        if chars > max_chars:
            break
        lines.append(line)
    return "; ".join(lines)


def route_prompt(route: str, task: str, summary: str) -> str:
    text = "<|turn>system\nYou answer one Skyfall request with one short line.\n"
    if summary:
        text += f"Screen: {summary}\n"
    text += f"Request: {task}\n"
    if route == "press":
        text += ("Reply with one line: press <keys>, where <keys> is a shortcut like cmd+t "
                 "or a single key like 7. Nothing else.\n")
    elif route == "type":
        text += "Reply with one line: type <text>, the exact text to type. Nothing else.\n"
    elif route == "scroll":
        text += "Reply with one line: scroll up or scroll down. Nothing else.\n"
    elif route == "open":
        text += "Reply with one name: the name of the app to open. Nothing else.\n"
    elif route == "decline":
        text += ("Reply with one short sentence explaining why nothing on this screen fulfils "
                 "the request. Nothing else.\n")
    else:
        text += "Reply with one line. Nothing else.\n"
    text += "<turn|>\n"
    return text


GROUND_MAX_TOKENS = 40


def ground_message(image_path: str, target: str) -> dict:
    """Their ground turn: the image first, then `Point to the <target>.`

    The runtime takes this as a mapping, not a JSON string: a string is read as
    plain text and the image is silently dropped ("please provide the image").
    """
    return {"role": "user",
            "content": [{"type": "image", "path": os.path.abspath(image_path)},
                        {"type": "text", "text": f"Point to the {target}."}]}


def ground_point(raw: str) -> tuple[int, int] | None:
    """First `[y, x` match, y first, on the model's 0-1000 grid."""
    m = re.search(r"\[\s*(\d+)\s*,\s*(\d+)", raw or "")
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def grid_to_pixels(y: int, x: int, width: int, height: int) -> tuple[float, float]:
    return (x / 1000.0 * width, y / 1000.0 * height)


def softmax_best(scores: list[float]) -> tuple[int, float]:
    peak = max(scores)
    exps = [math.exp(s - peak) for s in scores]
    total = sum(exps)
    best, best_p = 0, -math.inf
    for i, value in enumerate(exps):
        p = value / total
        if p > best_p:
            best, best_p = i, p
    return best, best_p


@dataclass
class Decision:
    index: int | None      # index into the element list; None = "none"
    p: float
    ms: float
    scores: list[float] = field(default_factory=list)
    # The candidate labels actually prefilled, in id order. Their alphabet is
    # 51 letters, so a tree bigger than that is truncated, and "the model said
    # none" then means "none of these 51" -- worth being able to see.
    labels: list[str] = field(default_factory=list)
    calls: int = 1         # scoring passes spent; >1 only when scoring in blocks
    margin: float | None = None   # best candidate's score minus `none`'s


class SkyfallModel:
    """One warm LiteRT-LM engine. Sessions are cloned per decision, as theirs are."""

    def __init__(self, model_path: str, cache_dir: str | None = None,
                 backend: str = "npu", vision: str = "gpu", audio: str = "cpu",
                 dispatch_dir: str | None = None):
        import litert_lm  # only importable in the venv that has the nightly wheels

        def pick(name: str):
            cls = getattr(litert_lm.Backend, name.upper())
            # The Apple Core AI dispatch dylib is not part of the Python wheel;
            # the NPU backend loads it from a directory we point it at.
            if name.upper() == "NPU" and dispatch_dir:
                return cls(litert_dispatch_lib_dir=dispatch_dir)
            return cls()

        self._lm = litert_lm
        self.engine = litert_lm.Engine(
            model_path,
            backend=pick(backend),
            vision_backend=pick(vision),
            audio_backend=pick(audio),
            cache_dir=cache_dir,
            # Their engine settings: a 4096-token window and one image at a
            # time (`engine_settings_create(model, npu, gpu, cpu)` + 4096).
            max_num_tokens=4096,
            max_num_images=1,
        )
        self._base: dict[str, object] = {}
        self.load_ms = 0.0
        self.prefills = 0
        self.cached_prefills = 0

    def close(self) -> None:
        self._base.clear()
        try:
            self.engine.close()
        except Exception:
            pass

    def _session(self):
        return self.engine.create_session(apply_prompt_template=False)

    def _prepared(self, kind: str, prefix: str):
        """Prefill a prefix once per (kind, prefix); repeats are free, as in theirs."""
        session = self._base.get(kind)
        key = (kind, hash(prefix))
        if session is not None and self._base.get(kind + ":key") == key:
            self.cached_prefills += 1
            return session
        started = time.perf_counter()
        session = self._session()
        session.run_prefill([prefix])
        self.prefills += 1
        self._base[kind] = session
        self._base[kind + ":key"] = key
        self.prefill_ms = (time.perf_counter() - started) * 1000
        return session

    def _score(self, prefix: str, suffix: str, targets: list[str], kind: str) -> list[float]:
        base = self._prepared(kind, prefix)
        session = base.clone()
        session.run_prefill([suffix])
        responses = session.run_text_scoring(targets)
        scores = [float(s) for s in responses.scores]
        session.close()
        if len(scores) != len(targets):
            raise RuntimeError(f"scored {len(scores)} of {len(targets)} targets")
        return scores

    def decide(self, task: str, elements: list[Element], shortlist: int | None = None) -> Decision:
        """Pick one element id, or `none`, by scoring every candidate in one call."""
        ids = model_ids()
        order = list(range(len(elements)))
        if shortlist is not None:
            words = set(task.lower().split())
            order.sort(key=lambda i: (-len(words & set(elements[i].label.lower().split())), i))
            order = order[:min(shortlist, len(ids))]
        order = order[:len(ids)]
        candidates = [(ids[pos], elements[i].role, elements[i].label) for pos, i in enumerate(order)]
        prefix = prefix_text(prefix_lines(candidates))
        targets = [c[0] for c in candidates] + ["none"]
        started = time.perf_counter()
        scores = self._score(prefix, suffix_text(task), targets, "decide")
        ms = (time.perf_counter() - started) * 1000
        best, p = softmax_best(scores)
        index = None if best + 1 == len(scores) else order[best]
        return Decision(index=index, p=p, ms=ms, scores=scores,
                        labels=[c[2] for c in candidates],
                        margin=scores[best] - scores[-1])

    def decide_blocks(self, task: str, elements: list[Element], *,
                      size: int = 51) -> Decision:
        """Score *every* element, `size` ids at a time, and keep the best margin.

        The alphabet is 51 ids, so a 196-element tree used to be truncated and
        "none" meant "none of the first 51". Blocks remove the truncation. The
        comparison across blocks uses `score - score(none)`, a pairwise margin,
        not the softmax `p`: `p` spreads over whatever happened to be in the
        block, so a block of eight candidates would always look more confident
        than a block of fifty-one.
        """
        ids = model_ids()
        size = min(size, len(ids))
        best: dict | None = None
        scores_all: list[float] = []
        started = time.perf_counter()
        for start in range(0, len(elements), size):
            block = list(range(start, min(start + size, len(elements))))
            candidates = [(ids[pos], elements[i].role, elements[i].label)
                          for pos, i in enumerate(block)]
            prefix = prefix_text(prefix_lines(candidates))
            targets = [c[0] for c in candidates] + ["none"]
            scores = self._score(prefix, suffix_text(task), targets, "decide")
            scores_all.extend(scores[:-1])
            best_local = max(range(len(block)), key=lambda k: scores[k])
            margin = scores[best_local] - scores[-1]
            if best is None or margin > best["margin"]:
                best = {"margin": margin, "index": block[best_local],
                        "p": softmax_best(scores)[1], "none": scores[-1]}
        ms = (time.perf_counter() - started) * 1000
        calls = max(1, (len(elements) + size - 1) // size)
        if best is None or best["margin"] <= 0:
            return Decision(index=None, p=best["p"] if best else 0.0, ms=ms,
                            scores=scores_all, labels=[], calls=calls,
                            margin=best["margin"] if best else None)
        return Decision(index=best["index"], p=best["p"], ms=ms, scores=scores_all,
                        labels=[], calls=calls, margin=best["margin"])

    def route(self, task: str, elements: list[Element], app_name: str | None = None) -> tuple[str, float, float]:
        """One of the eight routes, by the same scoring mechanism."""
        summary = router_summary(elements)
        prefix = router_prefix_text(app_name, summary, use_letters=True)
        started = time.perf_counter()
        scores = self._score(prefix, suffix_text(task), list(ROUTE_LETTERS), "router")
        ms = (time.perf_counter() - started) * 1000
        best, p = softmax_best(scores)
        return ROUTE_ORDER[best], p, ms

    def ground(self, image_path: str, target: str) -> tuple[tuple[int, int] | None, str, float]:
        """Vision grounding: a 0-1000 grid point (y first), or None if unparseable."""
        started = time.perf_counter()
        conversation = self.engine.create_conversation(max_output_tokens=GROUND_MAX_TOKENS)
        try:
            reply = conversation.send_message(ground_message(image_path, target))
        finally:
            conversation.close()
        raw = _message_text(reply)
        return ground_point(raw), raw, (time.perf_counter() - started) * 1000

    def generate(self, prompt: str, max_tokens: int = 16) -> tuple[str, float]:
        session = self.engine.create_session(apply_prompt_template=False,
                                            max_output_tokens=max_tokens)
        started = time.perf_counter()
        try:
            session.run_prefill([prompt])
            responses = session.run_decode()
        finally:
            session.close()
        return " ".join(responses.texts).strip(), (time.perf_counter() - started) * 1000


class SkyfallPolicy:
    """`AgentLoop`'s planner interface on top of the on-device policy.

    `choose` is the contract our notes ask for: the model may only pick from
    candidates the harness already found, and it answers with an id, not a
    coordinate. `next_step` is the router's turn, so the loop can be driven
    from the tree alone the way the free sweep drove API models.
    """

    def __init__(self, model: SkyfallModel, elements=None, app_name: str | None = None,
                 stop=None):
        self.model = model
        self.elements = list(elements or [])
        self.app_name = app_name
        self.stop = stop or (lambda: False)
        self.calls: list[dict] = []
        self.turns_to_done: int | None = None

    def choose(self, query: str, candidates: list[Element]) -> Element | None:
        decision = self.model.decide(query, candidates)
        self.calls.append({"kind": "decide", "p": round(decision.p, 4), "ms": round(decision.ms)})
        return None if decision.index is None else candidates[decision.index]

    def next_step(self, task: str, history: History) -> Step | None:
        if self.stop():
            self.turns_to_done = len(self.calls)
            return None
        elements = self.elements
        if not elements:
            return None
        route, p, route_ms = self.model.route(task, elements, self.app_name)
        self.calls.append({"kind": "route", "route": route, "p": round(p, 4), "ms": round(route_ms)})
        if route in ("decline", "ask", "answer"):
            self.turns_to_done = len(self.calls)
            return None
        if route == "click":
            decision = self.model.decide(task, elements)
            self.calls.append({"kind": "decide", "p": round(decision.p, 4), "ms": round(decision.ms)})
            if decision.index is None:
                return None
            element = elements[decision.index]
            return Step(element.label, action="click")
        if route in ("type", "press", "scroll", "open"):
            prompt = route_prompt(route, task, router_summary(elements))
            prompt += "<|turn>model\n"
            reply, gen_ms = self.model.generate(prompt, max_tokens=16)
            self.calls.append({"kind": "generate", "reply": reply[:60], "ms": round(gen_ms)})
            return _step_from_reply(route, reply, task)
        return None


def _message_text(message) -> str:
    """Flatten a runtime `Message` back to the text the model produced."""
    try:
        parts = []
        for content in getattr(message, "contents", []) or []:
            text = getattr(content, "text", None) or (content.get("text") if isinstance(content, dict) else None)
            if text:
                parts.append(str(text))
        if parts:
            return " ".join(parts).strip()
    except Exception:
        pass
    return str(message).strip()


def _step_from_reply(route: str, reply: str, task: str) -> Step | None:
    text = reply.strip().strip("`").strip()
    if not text:
        return None
    lowered = text.lower()
    if route == "type":
        value = text[5:].strip().strip("\"'") if lowered.startswith("type ") else text.strip("\"'")
        if not value:
            return None
        return Step(value, action="type", text=value)
    if route == "press":
        keys = text[6:].strip() if lowered.startswith("press ") else text
        return Step(keys, action="key", text=keys)
    if route == "scroll":
        return Step("page", action="scroll", text="down" if "down" in lowered else "up")
    if route == "open":
        name = text[5:].strip() if lowered.startswith("open ") else text
        return Step(name, action="open", text=name)
    return None
