"""Instant commands: a zero-model grammar matched before the planner.

The commands a user says most often need no model and no network, so they are
matched locally with a regex grammar and become ordinary `Plan` steps:

    scroll up|down|left|right [N]           -> scroll dy or dx (3 lines a notch)
    scroll up|down a page|half a page       -> scroll a page (24 lines)
    page up | page down                     -> scroll a page
    next tab | previous tab                 -> key ctrl+tab | ctrl+shift+tab
    zoom in | zoom out                      -> key cmd+= | cmd+- (ctrl off macOS)
    open <app>                              -> the existing open-app mapping
    quit | quit app                         -> key cmd+q (ctrl+q off macOS)
    close window | close                    -> key cmd+w (ctrl+w off macOS)
    type <text> [into the focused field]    -> type <text>
    again | repeat                          -> the previous instant action (15 s)
    stop | cancel | never mind | abort      -> interrupt: nothing is done

Chinese equivalents (打开/退出/关闭窗口/放大/缩小/输入/停止/再说一次 ...) match too.
A phrase that reads like a task ("scroll down and click buy", "type a reply
to Anna") returns None so the normal planner handles it. The state for "again"
is one small JSON record; it is read only when the instruction looks like a
repeat, and written only after an instant command matched.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

REPEAT_WINDOW_S = 15.0
NOTCH_LINES = 3
DEFAULT_NOTCHES = 4
MAX_NOTCHES = 30
PAGE_LINES = 24
MAX_TYPE_CHARS = 400
DEFAULT_STATE_PATH = Path.home() / ".capy/work/skydive-instant/last.json"
STATE_ENV = "SKYDIVE_INSTANT_STATE"

# Words that turn a phrase into a task for the planner, plus multi-part joins.
_TASKY = re.compile(
    r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b|[,;:!?]",
    re.I,
)
_ARTICLE = re.compile(r"^(?:a|an|the|my|some|this|that|new)\b", re.I)
_POLITE_PREFIX = re.compile(
    r"^(?:please\s+|hey\s+skydive[,\s]+|skydive[,\s]+|can\s+you\s+|could\s+you\s+)+", re.I)
_PLEASE_SUFFIX = re.compile(r"\s+please[.!]*$", re.I)
_TAIL_PUNCT = " .!。！？"

_STOP = re.compile(
    r"^(?:stop(?:\s+(?:it|that|now))?|cancel(?:\s+(?:it|that))?|abort|halt"
    r"|never\s*mind|nevermind|停止|停下|停|取消|别动)$",
    re.I)
_REPEAT = re.compile(
    r"^(?:again|do\s+(?:it|that)\s+again|repeat(?:\s+(?:it|that))?|one\s+more\s+time"
    r"|once\s+more|same\s+again|再来一次|再来|重复|再重复一次|重做)$",
    re.I)

_SCROLL = re.compile(
    r"^scroll\s+(?P<dir>up|down|left|right)(?:\s+(?:(?:by\s+)?(?P<n>\d{1,3})(?:\s+(?P<unit>notches?|lines?|steps?|times))?"
    r"|(?P<amount>a\s+page|half\s+a\s+page|a\s+bit|a\s+little|a\s+lot)))?$",
    re.I)
_PAGE_KEY = re.compile(r"^page\s+(?P<dir>up|down)$", re.I)
_CN_SCROLL = re.compile(
    r"^(?:scroll\s*)?(?P<dir>向上|向下|向左|向右|往上|往下|往左|往右)(?:滚动|滚)\s*(?P<n>\d{1,2})?$", re.I)

_TAB = re.compile(
    r"^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(?P<dir>next|previous|prev)\s+tab$"
    r"|^(?P<cn>下一个标签页?|下个标签页?|上一(?:个)?标签页?)$",
    re.I)
_ZOOM = re.compile(r"^zoom\s+(?P<dir>in|out)$|^(?P<cn>放大|缩小)$", re.I)
_QUIT = re.compile(r"^(?:quit(?:\s+(?:the\s+)?app(?:lication)?)?|exit|退出|退出应用|退出程序)$", re.I)
_CLOSE = re.compile(
    r"^(?:(?:please\s+)?)?(?:close|关闭|关掉)"
    r"(?:\s+(?:the\s+|this\s+)?(?:[\w-]+\s+)?window)?$|^关闭窗口$|^关掉窗口$", re.I)
_OPEN = re.compile(r"^(?:open|launch|start|打开|启动)\s+(?P<app>.+)$", re.I)
_OPEN_CN = re.compile(r"^(?:打开|启动)\s*(?P<app>[\w\u4e00-\u9fff .&+'-]+?)$")
_TYPE = re.compile(r"^(?:type|enter|输入|键入)\s*[:：]?\s*(?P<body>.+)$", re.I)
_INTO_FIELD = re.compile(
    r"^(?P<body>.+?)\s+(?:in|into|to)\s+(?:the\s+|this\s+|the\s+current\s+|the\s+focused\s+)?"
    r"(?:focused\s+|current\s+)?(?:text\s+)?field$",
    re.I)
_APP_TAIL = re.compile(r"\s+(?:app|application)$", re.I)
_MAX_OPEN_WORDS = 4


@dataclass(frozen=True)
class Intent:
    kind: str                       # scroll | tab | zoom | open | quit | close | type | stop
    text: str = ""                  # typed text
    keys: tuple[str, ...] = ()      # key chord pieces
    dx: int = 0
    dy: int = 0
    app: str = ""                   # resolved app name for open
    again: bool = False             # this Intent repeats the previous one

    def as_dict(self) -> dict:
        return {"kind": self.kind, "text": self.text, "keys": list(self.keys),
                "dx": self.dx, "dy": self.dy, "app": self.app}

    @classmethod
    def from_dict(cls, raw: dict) -> "Intent":
        return cls(
            kind=str(raw.get("kind", "")),
            text=str(raw.get("text", "")),
            keys=tuple(str(k) for k in raw.get("keys") or ()),
            dx=int(raw.get("dx", 0) or 0),
            dy=int(raw.get("dy", 0) or 0),
            app=str(raw.get("app", "")),
        )


@dataclass
class State:
    """The last instant action, for `again`."""
    last: Intent | None = None
    at: float = 0.0


def _state_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    env = os.environ.get(STATE_ENV)
    return Path(env) if env else DEFAULT_STATE_PATH


def load_state(path: str | Path | None = None) -> State:
    file = _state_path(path)
    try:
        raw = json.loads(file.read_text())
        last = raw.get("last")
        return State(last=Intent.from_dict(last) if isinstance(last, dict) else None,
                     at=float(raw.get("at", 0.0)))
    except (OSError, ValueError, TypeError):
        return State()


def save_state(state: State, path: str | Path | None = None) -> None:
    file = _state_path(path)
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {"at": state.at}
        if state.last is not None:
            payload["last"] = state.last.as_dict()
        file.write_text(json.dumps(payload))
    except OSError:
        return


def _mac(platform: str | None) -> bool:
    name = (platform or sys.platform or "").lower()
    return name in ("darwin", "macos", "mac", "osx")


def _clean(text: str) -> str:
    s = text.strip()
    s = _POLITE_PREFIX.sub("", s)
    m = _PLEASE_SUFFIX.search(s)
    if m:
        s = s[:m.start()].rstrip().removesuffix(",")
    return s.strip()


def _simple(text: str) -> str:
    """Cleaned, single-spaced, lowercased text with sentence-final marks cut."""
    s = _clean(text)
    s = re.sub(r"\s+", " ", s).strip().rstrip(_TAIL_PUNCT).strip()
    return s


def _quoted(s: str) -> str | None:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("\"", "'"):
        return s[1:-1]
    if len(s) >= 2 and s[0] in ("“", "「", "『") and s[-1] in ("”", "」", "』"):
        return s[1:-1]
    return None


def _fold_cn_dir(direction: str) -> str:
    return {"上": "up", "下": "down", "左": "left", "右": "right"}.get(direction[-1], direction)


def _scroll_amount(text: str, d: str) -> Intent | None:
    m = _SCROLL.match(text)
    if m:
        direction = m.group("dir").lower()
        if m.group("n"):
            n = int(m.group("n"))
            if not 1 <= n <= MAX_NOTCHES:
                return None
            unit = (m.group("unit") or "notches").lower()
            lines = n if unit.startswith("line") else n * NOTCH_LINES
        else:
            amount = (m.group("amount") or "").lower()
            if amount == "a page":
                lines = PAGE_LINES
            elif amount == "half a page":
                lines = PAGE_LINES // 2
            elif amount == "a lot":
                lines = PAGE_LINES * 2
            elif amount in ("a bit", "a little"):
                lines = NOTCH_LINES
            else:
                lines = DEFAULT_NOTCHES * NOTCH_LINES
        return _scroll_intent(direction, lines)
    m = _PAGE_KEY.match(text)
    if m:
        return _scroll_intent(m.group("dir").lower(), PAGE_LINES)
    m = _CN_SCROLL.match(text)
    if m:
        direction = _fold_cn_dir(m.group("dir")[1])
        n = int(m.group("n")) if m.group("n") else DEFAULT_NOTCHES
        if not 1 <= n <= MAX_NOTCHES:
            return None
        return _scroll_intent(direction, n * NOTCH_LINES)
    return None


def _scroll_intent(direction: str, lines: int) -> Intent:
    if direction == "up":
        return Intent("scroll", dy=-lines)
    if direction == "down":
        return Intent("scroll", dy=lines)
    if direction == "left":
        return Intent("scroll", dx=-lines)
    return Intent("scroll", dx=lines)


def _open_intent(app_raw: str) -> Intent | None:
    """Resolve `open <name>` through the existing open-app template mapping."""
    from .skyfall_agent import _open_app_steps

    rest = app_raw.strip().rstrip(_TAIL_PUNCT).strip()
    if not rest:
        return None
    rest = re.sub(r"^(?:the|my)\s+", "", rest, flags=re.I).strip()
    rest = _APP_TAIL.sub("", rest).strip()
    if not rest or len(rest.split()) > _MAX_OPEN_WORDS or len(rest) > 60:
        return None
    if _ARTICLE.match(rest) or _TASKY.search(rest):
        return None
    try:
        base = _open_app_steps(f"open {rest}")
    except Exception:  # noqa: BLE001 - a broken mapping is a miss, not a crash
        base = None
    if base is None or not base.steps:
        return None
    return Intent("open", app=base.steps[0].app or base.steps[0].text)


def _type_intent(raw: str) -> Intent | None:
    body = raw.strip()
    field = _INTO_FIELD.match(body)
    if field:
        body = field.group("body").strip()
    quoted = _quoted(body)
    if quoted is not None:
        body = quoted
    elif not field and (_ARTICLE.match(body) or _TASKY.search(body)):
        return None
    if not body or len(body) > MAX_TYPE_CHARS or "\n" in body or not body.isprintable():
        return None
    return Intent("type", text=body)


def match(text: str, *, state: State | None = None, now: float | None = None,
          platform: str | None = None) -> Intent | None:
    """The instant Intent `text` asks for, or None for the normal planner."""
    if not isinstance(text, str) or not text.strip():
        return None
    if len(text) > MAX_TYPE_CHARS + 64:
        return None
    now = time.time() if now is None else float(now)
    simple = _simple(text)
    if not simple:
        return None

    if _STOP.match(simple):
        return Intent("stop")

    if _REPEAT.match(simple):
        if state is None or state.last is None:
            return None
        if now - state.at < 0 or now - state.at > REPEAT_WINDOW_S:
            return None
        return replace(state.last, again=True)

    scroll = _scroll_amount(simple, simple)
    if scroll is not None:
        return scroll

    m = _TAB.match(simple)
    if m:
        cn = m.group("cn") or ""
        direction = "previous" if (m.group("dir") or "").lower() in ("previous", "prev") or cn.startswith("上一") else "next"
        keys = ("ctrl", "shift", "tab") if direction == "previous" else ("ctrl", "tab")
        return Intent("tab", keys=keys)

    m = _ZOOM.match(simple)
    if m:
        direction = (m.group("dir") or "").lower() or ("in" if m.group("cn") == "放大" else "out")
        mod = "cmd" if _mac(platform) else "ctrl"
        return Intent("zoom", keys=(mod, "=" if direction == "in" else "-"))

    if _QUIT.match(simple):
        return Intent("quit", keys=("cmd" if _mac(platform) else "ctrl", "q"))

    if _CLOSE.match(simple):
        return Intent("close", keys=("cmd" if _mac(platform) else "ctrl", "w"))

    m = _TYPE.match(_clean(text).strip())
    if m:
        return _type_intent(m.group("body"))

    raw = _clean(text).strip().rstrip(_TAIL_PUNCT).strip()
    m = _OPEN.match(raw)
    if m:
        return _open_intent(m.group("app"))
    m = _OPEN_CN.match(raw)
    if m:
        intent = _open_intent(m.group("app"))
        if intent is not None:
            return intent
    return None


def _key_text(intent: Intent) -> str:
    return "+".join(intent.keys)


def _to_plan(intent: Intent, instruction: str = ""):
    from .skyfall_agent import Plan, PlanStep

    source = "instant:again" if intent.again else f"instant:{intent.kind}"
    if intent.kind == "stop":
        return Plan([], source="instant:stop", note="stop word")
    if intent.kind == "scroll":
        if intent.dx:
            step = PlanStep("scroll", text="0", note=f"dx={intent.dx}")
            return Plan([step], source="instant:scroll-x", note=f"scroll dx={intent.dx}")
        return Plan([PlanStep("scroll", text=str(intent.dy))],
                    source=source, note=f"scroll dy={intent.dy}")
    if intent.kind == "tab":
        return Plan([PlanStep("key", text=_key_text(intent), note="tab")],
                    source=source, note="previous tab" if "shift" in intent.keys else "next tab")
    if intent.kind == "zoom":
        return Plan([PlanStep("key", text=_key_text(intent), note="zoom")],
                    source=source, note="zoom " + ("in" if intent.keys[-1] == "=" else "out"))
    if intent.kind == "quit":
        return Plan([PlanStep("key", text=_key_text(intent), note="quit")],
                    source=source, note="quit app")
    if intent.kind == "close":
        return Plan([PlanStep("key", text=_key_text(intent), note="close window")],
                    source=source, note="close window")
    if intent.kind == "open":
        return Plan([PlanStep("open", app=intent.app)],
                    source=source, note=f"open {intent.app}")
    if intent.kind == "type":
        return Plan([PlanStep("type", text=intent.text)],
                    source=source, note=f"type {len(intent.text)} chars")
    return None


def plan(instruction: str, *, state: State | None = None, now: float | None = None,
         platform: str | None = None, path: str | Path | None = None, persist: bool = True):
    """Match `instruction` and build a Plan for it, or None.

    `state` keeps "again" in memory; without one the small JSON state at
    `path` (SKYDIVE_INSTANT_STATE or DEFAULT_STATE_PATH) is used, so "again"
    also works across one-shot CLI invocations. `persist=False` disables the
    file write for a state loaded from disk.
    """
    if not isinstance(instruction, str) or not instruction.strip():
        return None
    now = time.time() if now is None else float(now)
    simple = _simple(instruction)
    repeat_like = bool(simple) and bool(_REPEAT.match(simple))
    st = state
    if repeat_like and st is None:
        st = load_state(path)
    intent = match(instruction, state=st, now=now, platform=platform)
    if intent is None:
        return None
    built = _to_plan(intent, instruction)
    if built is None:
        return None
    if intent.kind != "stop":
        remembered = replace(intent, again=False)
        if state is not None:
            state.last = remembered
            state.at = now
        elif persist and not repeat_like:
            save_state(State(last=remembered, at=now), path)
        elif persist and repeat_like and st is not None:
            save_state(State(last=remembered, at=now), path)
    return built


def scroll_x_value(plan_obj) -> int:
    """The horizontal delta carried by an `instant:scroll-x` Plan."""
    m = re.search(r"dx=(-?\d+)", getattr(plan_obj, "note", "") or "")
    return int(m.group(1)) if m else 0


def run_scroll_x(agent, instruction: str, plan_obj, started: float, log: list[str]):
    """Execute a horizontal scroll through the driver (no PlanStep verb has dx)."""
    from .skyfall_agent import AgentResult

    dx = scroll_x_value(plan_obj)
    try:
        before = agent._observe()
    except Exception as exc:  # noqa: BLE001
        before = []
        log.append(f"instant scroll-x observe failed: {type(exc).__name__}: {exc}")
    receipt: dict[str, Any]
    error = ""
    try:
        driver = getattr(agent.device, "driver", None)
        if driver is not None and hasattr(driver, "scroll"):
            receipt = driver.scroll(0, dx)
        else:
            receipt = agent.device.act("scroll", None, str(dx))
    except Exception as exc:  # noqa: BLE001
        receipt, error = {}, f"{type(exc).__name__}: {exc}"
    try:
        after = agent._observe()
    except Exception:  # noqa: BLE001
        after = before
    changed = (not error) and agent._tree_key(before) != agent._tree_key(after)
    reason = error and f"scroll: {error}" or ("tree changed after scroll" if changed else "tree unchanged")
    step = {"action": "scroll", "verified": bool(changed), "reason": reason,
            "text": f"0,{dx}", "by": "instant", "calls": 0, "receipt": receipt,
            "ms": round((time.perf_counter() - started) * 1000.0, 2)}
    steps_out = [step]
    log.append(f"instant scroll-x dx={dx}: {reason}")
    result = AgentResult(
        instruction=instruction, status="done" if changed else "failed",
        plan_source=plan_obj.source, steps=steps_out, replans=0, calls=0,
        reason="" if changed else reason,
        log=list(log), wall_ms=(time.perf_counter() - started) * 1000.0,
        plan={"source": plan_obj.source, "note": plan_obj.note,
              "steps": [s.as_dict() for s in plan_obj.steps]},
        reads=agent._reads, memory_prefix=agent._prefix)
    if changed:
        result.summary_id = agent._record_summary(result)
    return result
