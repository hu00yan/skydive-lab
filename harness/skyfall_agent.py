"""The Skydive agent: one typed instruction -> a small verified flow of steps.

The reaction spine already answers "how do I act once, without acting on a
stale observation?". This file adds the missing layer above it -- a whole
instruction:

    instruction -> plan (template first, model only when no template fits)
                -> for each step: choose via cua_policy, act, verify
                -> on failure: replan (alternative target or planner repair)
                -> on success: record the flow in the memory layer's flow library

Every targeted step is run by `harness.skyfall_loop.SkyfallLoop`, not by a
parallel implementation: a synthetic change event triggers the step, the
loop re-reads the tree, asks the policy (`cua_policy.Policy` behind the
loop's `choose(query, elements)` contract), re-checks for a newer event at
the barge-in gate, acts, and re-reads the tree to verify. A flow that was
recorded earlier is looked up by the memory layer first and replayed; if a
replayed step stops verifying, the agent falls back to a fresh plan.

The memory layer is lane 1's `harness.skyfall_memory` (used as given, never
edited). Its flow API is a named state machine:

    recall_flow(name=...) -> list[Flow]
    save_flow(name, app=..., description=..., states=..., transitions=...)

`SkyfallMemoryLibrary` maps an N-step verified plan onto that schema: states
`s0..sN`, transition i from `s_i` to `s_{i+1}` carrying the plan step's JSON in
`action` and its expectation strings in `expect`, keyed by the flow name
`skyfall:<normalized instruction>`. On a later run `recall_flow` restores the
plan and the agent replays it; a stale replay falls back to a fresh plan.
`FlowLibrary` (`lookup` / `record`) is the agent's thin view over the backend;
`MemoryLayerBridge` still adapts any backend whose methods are named
differently, and `JsonlFlowLibrary` is the offline fallback when the memory
module is not importable.

CLI (offline, against a fake event stream and a synthetic Finder/TextEdit):

    python -m harness.skyfall_agent "打开 Finder 的下载文件夹"

Live mode takes `~/.capy/locks/screen.lock` itself (the same lock the other
live arms use) and goes through the foreground gate:

    python -m harness.skyfall_agent "打开 Finder 的下载文件夹" --live --min-idle 0
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Protocol

from cua_policy import Policy as CuaPolicy
from cua_policy import Rect, TreeNode

from .elements import Element
from . import skyfall_recover as recover
from .skyfall_loop import (Change, ListSource, SkyfallLoop, SystemClock, settle_tree,
                           tree_verify)
from .verify import Verdict

TARGET_VERBS = ("click", "press", "focus")
DIRECT_VERBS = ("open", "type", "key", "scroll")
ACTIONS = TARGET_VERBS + DIRECT_VERBS
SCREEN_LOCK = Path.home() / ".capy/locks/screen.lock"
DEFAULT_FLOWS = Path.home() / ".capy/work/skyfall-agent/flows.jsonl"
FLOW_SCHEMA = 1


# --------------------------------------------------------------- decisions


@dataclass
class AgentChoice:
    """The loop's `choose(query, elements)` answer, backed by cua_policy."""

    element: Element | None
    by: str                      # "pruner" | "model" | "none"
    ms: float
    calls: int = 0
    detail: str = ""
    decision: dict = field(default_factory=dict)


def _to_nodes(elements: list[Element]) -> list[TreeNode]:
    nodes: list[TreeNode] = []
    for index, el in enumerate(elements):
        meta = el.meta or {}
        state = {k: meta[k] for k in ("color", "colour", "fill", "bg", "enabled",
                                      "title", "text", "actions", "value", "focused",
                                      "selected", "window", "window_index") if k in meta}
        path = meta.get("path")
        nodes.append(TreeNode(str(index), el.role, el.label,
                              Rect(el.x, el.y, el.w, el.h),
                              tuple(path) if isinstance(path, (list, tuple)) else (),
                              state))
    return nodes


CLICKABLE_ROLES = frozenset({"button", "menubutton", "menu item", "checkbox", "radio",
                             "field", "link", "tab", "slider", "switch", "row", "cell",
                             "item", "menuitem", "image"})
EDITABLE_ROLES = frozenset({"editor", "field"})


def _pick_editable(elements: list[Element]) -> tuple[Element | None, str]:
    """Disambiguate several editable controls: focused, frontmost, largest."""
    if len(elements) == 1:
        return elements[0], "the only one"
    focused = [el for el in elements if (el.meta or {}).get("focused")]
    if len(focused) == 1:
        return focused[0], "the focused one"
    in_front = [el for el in elements if (el.meta or {}).get("window_index") == 0]
    pool = in_front or elements
    biggest = max(el.area for el in pool)
    top = [el for el in pool if el.area == biggest]
    if len(top) == 1:
        return top[0], "the largest one" + (" in the frontmost window" if in_front else "")
    return None, f"{len(elements)} editable controls, none focused or largest"


def _unique_editable(matches: list[Element]) -> Element | None:
    """Several identical unnamed editors: prefer the focused one, the frontmost
    window's, then the largest; still tied -> None (refuse as ambiguous)."""
    if not all((el.role or "").lower() in EDITABLE_ROLES for el in matches):
        return None
    if len({" ".join((el.label or "").lower().split()) for el in matches}) != 1:
        return None
    return _pick_editable(matches)[0]


EDITABLE_QUERY_ROLES = (
    ("editable area", "editor"), ("text area", "editor"), ("text view", "editor"),
    ("可编辑区域", "editor"), ("文本区域", "editor"), ("editor", "editor"),
    ("text field", "field"), ("search field", "field"), ("text box", "field"),
    ("textfield", "field"), ("输入框", "field"), ("文本框", "field"),
)


def _editable_role_for(query: str) -> str:
    """`editable area` names a role, not a label: a TextEdit document with
    text in it labels its editor with the document text."""
    q = re.sub(r"\s+", " ", (query or "").strip().lower())
    if not q:
        return ""
    for phrase, role in EDITABLE_QUERY_ROLES:
        if phrase in q:
            return role
    return ""


_WORD_CHAR = re.compile(r"[0-9a-z]")
_PLURAL_TAILS = frozenset({"s", "es", "'s"})


def _starts_word(text: str, at: int) -> bool:
    return at <= 0 or not _WORD_CHAR.match(text[at - 1])


def _ends_word(text: str, at: int) -> bool:
    """True when `text[:at]` ends on a word edge (a plain plural suffix is an edge)."""
    if at >= len(text):
        return True
    if not _WORD_CHAR.match(text[at]):
        return True
    return text[at:] in _PLURAL_TAILS


def _label_tier(query: str, label: str) -> int:
    """3 exact, 2 word-edge prefix, 1 word-edge substring, 0 none.

    Matching stays on word edges so a short name cannot pick a different word:
    "Red" must not match the menu item "Redo". A plain plural suffix ("Tags"
    for "tag") still counts as a prefix. Unicode-safe, case-folded; CJK has no
    word edges, so a CJK neighbour never breaks a match.
    """
    q = re.sub(r"\s+", " ", (query or "").strip().lower())
    text = re.sub(r"\s+", " ", (label or "").strip().lower())
    if not q or not text:
        return 0
    if q == text:
        return 3
    if text.startswith(q) and _ends_word(text, len(q)):
        return 2
    if q.startswith(text) and _ends_word(q, len(text)):
        return 2
    for at in range(len(text)):
        if (text.startswith(q, at) and _starts_word(text, at)
                and _ends_word(text, at + len(q))):
            return 1 if len(q) >= 2 else 0
    return 0


def _mirrored_in_windows(matches: list[Element]) -> tuple[Element | None, str]:
    """The same labelled row showing up in several app windows (e.g. Finder's
    sidebar after `cmd+n`). Only certain when every match has the same role,
    the same tail of its tree path, and exactly one sits in the frontmost
    window; anything else stays ambiguous."""
    if len(matches) < 2:
        return None, ""
    roles = {(el.role or "").lower() for el in matches}
    if len(roles) != 1:
        return None, ""
    paths = [(el.meta or {}).get("path") for el in matches]
    if any(not isinstance(path, (list, tuple)) or len(path) < 2 for path in paths):
        return None, ""
    tail = tuple(paths[0][-2:])
    if any(tuple(path[-2:]) != tail for path in paths):
        return None, ""
    by_window: dict[int, list[Element]] = {}
    for el in matches:
        by_window.setdefault((el.meta or {}).get("window_index", 0), []).append(el)
    if len(by_window) < 2:
        return None, ""
    front_index = min(by_window)
    if len(by_window[front_index]) != 1:
        return None, ""
    return by_window[front_index][0], " (the same row in the frontmost window)"


ROW_ROLES = frozenset({"row", "cell", "item", "text", "link", "tab", "menuitem",
                       "statictext"})


def _identical_row_choice(matches: list[Element]) -> tuple[Element | None, str]:
    """Several rows with the same label and role: take the one a person sees first.

    Finder's sidebar lists "Recents" twice, once under its smart folders and
    once under Locations; both open the same folder, so the first row on screen
    is the click a person makes. Prefer, in order: the focused or selected row,
    the frontmost window, then the top-most/left-most row. Rows that are not
    the same label (or are not rows at all, such as two files of one name) are
    left to the caller's refusal.
    """
    if len(matches) < 2:
        return None, ""
    if len({re.sub(r"\s+", " ", (el.label or "").strip().lower()) for el in matches}) != 1:
        return None, ""
    if len({(el.role or "").lower() for el in matches}) != 1:
        return None, ""
    if (matches[0].role or "").lower() not in ROW_ROLES:
        return None, ""
    focused = [el for el in matches
               if (el.meta or {}).get("focused") or (el.meta or {}).get("selected")]
    if len(focused) == 1:
        return focused[0], f" (the focused or selected one of {len(matches)} identical rows)"
    windows = [(el.meta or {}).get("window_index") for el in matches]
    if all(isinstance(w, int) for w in windows) and len(set(windows)) > 1:
        in_front = [el for el in matches
                    if (el.meta or {}).get("window_index") == min(windows)]
        if len(in_front) == 1:
            return in_front[0], f" (the same row in the frontmost of {len(matches)} rows)"
        matches = in_front
    top = min(matches, key=lambda el: (el.y, el.x))
    return top, f" (the top-most of {len(matches)} identical rows at y={top.y})"


def unique_label_choice(query: str, elements: list[Element]) -> AgentChoice | None:
    """Deterministic label match for trees the English-only pruner cannot read.

    `cua_policy._pruner._norm` keeps `[a-z0-9# ]` only, so a Chinese query is
    parsed as empty and the pruner refuses every non-Latin label. When the
    pruner refuses, an exact (then prefix, then substring) label match is
    still certain if it is unique; a tie is refused rather than broken by
    position. No model, no coordinates.
    """
    scored: list[tuple[int, Element]] = []
    for el in elements:
        tier = _label_tier(query, el.label)
        if tier:
            scored.append((tier, el))
    if not scored:
        role = _editable_role_for(query)
        if role:
            pool = [el for el in elements if (el.role or "").lower() == role]
            if not pool and role == "editor":
                pool = [el for el in elements if (el.role or "").lower() == "field"]
            if pool:
                chosen, note = _pick_editable(pool)
                if chosen is None:
                    return AgentChoice(
                        None, "none", 0.0,
                        detail=f"editable role declined for {query!r}: {note}; ambiguous")
                return AgentChoice(
                    chosen, "pruner", 0.0,
                    detail=f"the {role} for {query!r} by role: "
                           f"{chosen.role}:{chosen.label!r} ({note})")
        return None
    top = max(tier for tier, _ in scored)
    matches = [el for tier, el in scored if tier == top]
    note = ""
    if len(matches) > 1:
        clickable = [el for el in matches if (el.role or "").lower() in CLICKABLE_ROLES]
        if len(clickable) == 1:
            matches = clickable
            note = " (the clickable one)"
        else:
            editable = _unique_editable(matches)
            if editable is None:
                mirrored, why = _mirrored_in_windows(matches)
                if mirrored is not None:
                    matches = [mirrored]
                    note = why
                else:
                    row, why = _identical_row_choice(matches)
                    if row is None:
                        tier_name = {3: "exact", 2: "prefix", 1: "substring"}[top]
                        where = ", ".join(
                            f"{e.label!r}[{e.role}@{e.x},{e.y}]" for e in matches[:4])
                        return AgentChoice(
                            None, "none", 0.0,
                            detail=f"unique-label declined: {len(matches)} {tier_name} "
                                   f"matches for {query!r} ({where}); ambiguous")
                    matches = [row]
                    note = why
            else:
                matches = [editable]
                note = " (focused or frontmost editable area)"
    chosen = matches[0]
    tier_name = {3: "exact", 2: "prefix", 1: "substring"}[top]
    return AgentChoice(chosen, "pruner", 0.0,
                       detail=f"unique {tier_name} label match for {query!r}: "
                              f"{chosen.role}:{chosen.label!r}{note}")


LINK_WORDS = frozenset({"link", "hyperlink"})
LINK_ROLES = frozenset({"link"})


def image_link_choice(query: str, elements: list[Element]) -> AgentChoice | None:
    """The tree's only image-only link, for a query that names a link without a label.

    Safari exposes an image-only link (`<a><img src=...></a>` with no alt) as a
    link with no accessible name. When the query asks for a link and no label
    matched, the one link the tree cannot name by text is the only candidate:
    a vision-needed target resolved by elimination, with no model call.
    """
    words = set(re.findall(r"[a-z]+", (query or "").lower()))
    if not (words & LINK_WORDS):
        return None
    links = [el for el in elements
             if (el.role or "").lower() in LINK_ROLES
             and (el.meta or {}).get("image_only")]
    if len(links) != 1:
        return None
    chosen = links[0]
    return AgentChoice(
        chosen, "pruner", 0.0,
        detail=(f"vision-needed link: {query!r} matched no label, and the tree has "
                f"one image-only link {chosen.role}:{chosen.label!r}"))


class ElementPolicy:
    """`cua_policy.Policy` behind the loop's `choose(query, elements)` contract.

    `cua_policy` decides over `TreeNode`s; the harness and the loop speak
    `Element`. The adapter converts both ways and keeps the original Element
    (with its accessibility handle in `meta`) for the chosen node, so the act
    step still has everything the driver needs. `last` keeps the most recent
    choice so a following `type` step can read its text back.

    The policy is consulted first. Only when it refuses does a deterministic
    unique-label match (`unique_label_choice`) get a turn, because the pruner's
    vocabulary is English-only while the tree may be Chinese.
    """

    def __init__(self, model=None, *, min_confidence: str = "certain",
                 policy: CuaPolicy | None = None, label_fallback: bool = True,
                 vision: Callable[[str, list[Element]], Any] | None = None):
        self.policy = policy or CuaPolicy(model, min_confidence=min_confidence)
        self.label_fallback = label_fallback
        self.vision = vision
        self.last: AgentChoice | None = None
        self.decisions: list[dict] = []

    def choose(self, query: str, elements: list[Element]) -> AgentChoice:
        started = time.perf_counter()
        if not elements:
            choice = AgentChoice(None, "none", 0.0, detail="the tree is empty")
            self.last = choice
            return choice
        decision = self.policy.choose(query, _to_nodes(elements))
        ms = (time.perf_counter() - started) * 1000
        self.decisions.append(decision.as_dict())
        if decision.ok and decision.node_id is not None:
            element = elements[int(decision.node_id)]
            by = "pruner" if decision.by == "deterministic" else decision.by
            choice = AgentChoice(element, by if by in ("pruner", "model") else "none",
                                 ms, calls=decision.model_calls, detail=decision.reason,
                                 decision=decision.as_dict())
            self.last = choice
            return choice
        if self.label_fallback and decision.by == "none" and decision.model_calls == 0:
            fallback = unique_label_choice(query, elements)
            if fallback is None and self.vision is not None:
                try:
                    grounded = self.vision(query, elements)
                except Exception:  # noqa: BLE001 - a vision failure declines
                    grounded = None
                if grounded is not None and getattr(grounded, "element", None) is not None:
                    grounded.ms = (time.perf_counter() - started) * 1000.0
                    grounded.decision = decision.as_dict()
                    self.decisions.append({"status": "chosen", "by": "vision",
                                           "reason": getattr(grounded, "detail", "")})
                    self.last = grounded
                    return grounded
            if fallback is None:
                fallback = image_link_choice(query, elements)
            if fallback is not None and fallback.element is not None:
                fallback.ms = ms
                fallback.detail = f"{fallback.detail} (cua_policy declined: {decision.reason})"
                fallback.decision = decision.as_dict()
                self.decisions.append({"status": "chosen", "by": "deterministic",
                                       "reason": fallback.detail})
                self.last = fallback
                return fallback
            if fallback is not None:
                fallback.ms = ms
                fallback.detail = f"{fallback.detail} (cua_policy declined: {decision.reason})"
                self.last = fallback
                return fallback
        choice = AgentChoice(None, "none", ms, calls=decision.model_calls,
                             detail=decision.reason, decision=decision.as_dict())
        self.last = choice
        return choice

    @property
    def model_calls(self) -> int:
        return sum(int(d.get("model_calls") or 0) for d in self.decisions)


# ------------------------------------------------------------------- plans


@dataclass
class PlanStep:
    action: str                    # click | press | focus | open | type | key | scroll
    target: str = ""               # natural-language target for the policy
    alternatives: list[str] = field(default_factory=list)
    text: str = ""                 # text for type/key, app for open
    app: str = ""                  # app the step belongs to (open)
    expect: str = ""               # a substring that would prove the effect
    expect_any: list[str] = field(default_factory=list)
    note: str = ""
    strict: bool = False           # deterministic target: exactly one tree match or decline

    def queries(self) -> list[str]:
        out: list[str] = []
        for query in [self.target, *self.alternatives]:
            if query and query not in out:
                out.append(query)
        for query in list(out):
            for alias in label_aliases(query):
                if alias not in out:
                    out.append(alias)
        return out

    def as_dict(self) -> dict:
        out: dict[str, Any] = {"action": self.action}
        for key in ("target", "alternatives", "text", "app", "expect", "expect_any", "note"):
            value = getattr(self, key)
            if value:
                out[key] = value
        return out


@dataclass
class Plan:
    steps: list[PlanStep]
    source: str = ""               # template:<name> | model | model:replan | memory
    note: str = ""

    def as_dict(self) -> dict:
        return {"source": self.source, "note": self.note,
                "steps": [step.as_dict() for step in self.steps]}


COORD_KEYS = ("x", "y", "px", "py", "coord", "coords", "point", "position")
STEP_KEYS = frozenset({"action", "target", "alternatives", "text", "app", "expect",
                       "expect_any", "note"})


def plan_step_from_dict(raw: dict) -> PlanStep:
    """One step from a plan dict; rejects coordinates and unknown verbs."""
    if not isinstance(raw, dict):
        raise ValueError(f"a step must be an object, got {type(raw).__name__}")
    extra = set(raw) - STEP_KEYS
    if extra & set(COORD_KEYS):
        raise ValueError("a plan names targets, never coordinates")
    if extra:
        raise ValueError(f"unknown step fields: {sorted(extra)}")
    action = str(raw.get("action", "")).strip().lower()
    if action not in ACTIONS:
        raise ValueError(f"unsupported action {action!r}; known: {', '.join(ACTIONS)}")
    alternatives = raw.get("alternatives") or []
    if not isinstance(alternatives, list) or not all(isinstance(a, str) for a in alternatives):
        raise ValueError("alternatives must be a list of strings")
    expect_any = raw.get("expect_any") or []
    if not isinstance(expect_any, list) or not all(isinstance(a, str) for a in expect_any):
        raise ValueError("expect_any must be a list of strings")
    step = PlanStep(
        action=action,
        target=str(raw.get("target", "") or "").strip(),
        alternatives=[a.strip() for a in alternatives if a.strip()],
        text=str(raw.get("text", "") or ""),
        app=str(raw.get("app", "") or "").strip(),
        expect=str(raw.get("expect", "") or ""),
        expect_any=[a.strip() for a in expect_any if a.strip()],
        note=str(raw.get("note", "") or ""))
    if action in TARGET_VERBS and not step.target:
        raise ValueError(f"{action} needs a target")
    if action == "type" and not step.text:
        raise ValueError("type needs text")
    if action == "open" and not (step.app or step.text):
        raise ValueError("open needs an app")
    if action == "key" and not step.text:
        raise ValueError("key needs text")
    if action == "scroll" and not step.text:
        step.text = "-1"
    return step


def plan_from_dicts(steps: list[dict], *, source: str = "", note: str = "") -> Plan:
    return Plan([plan_step_from_dict(s) for s in steps], source=source, note=note)


# --------------------------------------------------------------- templates


FOLDERS: dict[str, tuple[str, str]] = {
    "下载": ("下载", "Downloads"), "downloads": ("下载", "Downloads"),
    "文稿": ("文稿", "Documents"), "documents": ("文稿", "Documents"),
    "桌面": ("桌面", "Desktop"), "desktop": ("桌面", "Desktop"),
    "应用程序": ("应用程序", "Applications"), "applications": ("应用程序", "Applications"),
}

APP_ALIASES = {
    "访达": "Finder", "文本编辑": "TextEdit", "备忘录": "Notes", "计算器": "Calculator",
    "终端": "Terminal", "系统设置": "System Settings", "日历": "Calendar",
    "邮件": "Mail", "音乐": "Music", "图片": "Photos", "预览": "Preview",
    "活动监视器": "Activity Monitor", "字典": "Dictionary", "地图": "Maps",
}

FINDER_HINT = re.compile(r"finder|访达", re.I)
FOLDER_ASK = re.compile(
    r"(?:打开|进入|查看|open|show|go\s+to)\s*(?:the\s+)?"
    r"(?:finder\s*(?:的|中|里|的文件夹|\s)*)?"
    r"(?:the\s+|名(?:为|叫)\s*[\"'“]?)?"
    r"(?P<folder>下载|downloads|文稿|documents|桌面|desktop|应用程序|applications)",
    re.I)
FOLDER_WORD = re.compile(r"文件夹|目录|folder", re.I)
TEXTEDIT_HINT = re.compile(r"textedit|文本编辑", re.I)
TYPE_BODY = re.compile(
    r"(?:输入|键入|写入|写|type|write)\s*(?:下面的?)?(?:文字|内容|文本|text)?\s*[:：]?\s*"
    r"[\"'“”「」『』]?(?P<body>.+?)[\"'“”「」『』]?\s*$", re.I)
NEW_DOC_HINT = re.compile(r"新建|新文档|新的?文档|new\s*(?:document|doc|file)", re.I)
_PLACEHOLDER_TEXT = re.compile(
    r"^(?:some\s+)?(?:(?:chinese|english|mixed(?:\s+chinese\s+and\s+ascii)?|sample|"
    r"test|placeholder|generic|any)\s+)+text$", re.I)
NOTES_HINT = re.compile(r"\bnotes?\b|备忘录", re.I)
NOTES_SEARCH_ASK = re.compile(
    r"(?:search\s+(?:in\s+)?(?:the\s+)?notes\s+for|(?:open\s+)?notes\s+(?:and\s+)?search\s+for"
    r"|搜索\s*(?:备忘录|notes)(?:里的|中的)?|在\s*(?:备忘录|notes)\s*(?:里|中)?(?:搜索|找))"
    r"\s*(?P<query>.+?)\s*$", re.I)
OPEN_APP = re.compile(
    r"^(?:请|please)?\s*(?:(?:打开|启动)\s*|(?:open|launch|start)\s+)"
    r"(?:应用(?:程序)?\s*|the\s+app\s+|app\s+)?"
    r"(?P<app>[\w\u4e00-\u9fff .&+'-]+?)\s*$", re.I)
NOT_APP = re.compile(
    r"^(?:it|that|this|them|they|something|anything|everything|things?|stuff|"
    r"app|application|apps|file|files|folder|folders|document|documents|doc|docs|"
    r"window|windows|tab|tabs|page|pages|link|links|url|website|webpage|door|doors|"
    r"pod\s+bay\s+doors|(?:something|anything|everything|nothing|someone)\b.*|"
    r"文件|文件夹|窗口|标签页|网页|链接|应用|程序|东西)$", re.I)


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _folder_steps(instruction: str) -> Plan | None:
    if not FINDER_HINT.search(instruction):
        return None
    match = FOLDER_ASK.search(instruction)
    if not match:
        return None
    key = match.group("folder").lower()
    tail = instruction[match.end():]
    tail = re.sub(r"^\s*(?:folder\s*)?(?:in\s+(?:the\s+)?finder|(?:and|in)\s+(?:the\s+)?finder)\s*$",
                  "", tail, flags=re.I)
    if re.search(r"\b(and|then|after|before)\b|[,;]|[，；]|然后|接着", tail, re.I):
        return None
    zh, en = FOLDERS[key]
    ordered = [zh, en] if _has_cjk(instruction) else [en, zh]
    return Plan([PlanStep("open", app="Finder"),
                 PlanStep("click", target=ordered[0], alternatives=ordered[1:],
                          app="Finder", expect_any=[zh, en], note=f"folder {zh}")],
                source="template:finder-folder")


def _textedit_steps(instruction: str) -> Plan | None:
    if not TEXTEDIT_HINT.search(instruction):
        return None
    if re.search(r"textedit\.app|textedit's|textedit\s+bundle", instruction, re.I):
        return None
    match = TYPE_BODY.search(instruction)
    if not match:
        return None
    body = match.group("body").strip().strip("\"'“”「」『』")
    body = re.split(r"\s+into\s+(?:the\s+)?(?:textedit|scratch|plain[- ]?text|document|doc)\b",
                    body, maxsplit=1, flags=re.I)[0].strip()
    if not body:
        return None
    if _PLACEHOLDER_TEXT.match(body):
        return None
    if re.search(r"\b(and|then)\b", instruction, re.I):
        return None
    steps = [PlanStep("open", app="TextEdit")]
    if NEW_DOC_HINT.search(instruction):
        steps.append(PlanStep("click", target="新建文稿",
                              alternatives=["New Document", "新建"], app="TextEdit"))
    steps.append(PlanStep("focus", target="editable area",
                          alternatives=["文本区域", "text field", "text area"]))
    steps.append(PlanStep("type", text=body, expect=body))
    return Plan(steps, source="template:textedit")


def _notes_search_steps(instruction: str) -> Plan | None:
    if not NOTES_HINT.search(instruction):
        return None
    match = NOTES_SEARCH_ASK.search(instruction)
    if not match:
        return None
    query = match.group("query").strip().strip("\"'“”「」『』")
    if not query or re.search(r"\b(and|then|after|before)\b|[,;]|[，；]|然后|接着", query, re.I):
        return None
    return Plan([PlanStep("open", app="Notes"),
                 PlanStep("click", target="Search", alternatives=["Search field", "Search notes", "搜索"],
                          app="Notes"),
                 PlanStep("type", text=query, expect=query)],
                source="template:notes-search")


def _open_app_steps(instruction: str, strict: bool = False) -> Plan | None:
    match = OPEN_APP.match(instruction.strip())
    if not match:
        return None
    app = match.group("app").strip().strip("的").strip()
    if not app:
        return None
    app = re.sub(r"^(?:the|a|an)\s+", "", app, flags=re.I)
    if app in APP_ALIASES:
        app = APP_ALIASES[app]
    if FOLDER_WORD.search(app) or any(k in app.lower() for k in FOLDERS) or NOT_APP.match(app):
        return None
    if (re.search(r"\b(and|then|with|using|for|into|from|after|before|about)\b|[,;:!?]",
                  app, re.I) or re.search(r"\bsearch\b", instruction, re.I)):
        return None
    if app.lower() in ("the downloads folder", "downloads folder"):
        return None
    app = app[:1].upper() + app[1:] if app.islower() else app
    return Plan([PlanStep("open", app=app)], source="template:open-app")


TEMPLATES: tuple[tuple[str, Callable[[str], Plan | None]], ...] = (
    ("notes-search", _notes_search_steps),
    ("finder-folder", _folder_steps),
    ("textedit", _textedit_steps),
    ("open-app", _open_app_steps),
)


class TemplatePlanner:
    """Plans the common shapes without a model; anything else is unplanned.

    `strict` stops the greedy open-app template from swallowing a compound
    task ("open Calculator and compute 7 plus 8"): it is used whenever a model
    planner sits behind the templates, so those instructions reach the model.
    """

    def __init__(self, strict: bool = False):
        self.strict = strict

    def plan(self, instruction: str, prefix: str = "") -> Plan | None:
        from . import instant
        quick = instant.plan(instruction)
        if quick is not None:
            return quick
        for name, builder in TEMPLATES:
            plan = builder(instruction, strict=self.strict) if name == "open-app" else builder(instruction)
            if plan is not None and plan.steps:
                return plan
        return None

    def replan(self, instruction: str, plan: Plan, index: int, failure: dict) -> Plan | None:
        return None


def load_script_plan(path: str | Path) -> Plan:
    """A step script frozen before a live run; same schema as a model plan."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    raw = payload.get("steps") if isinstance(payload, dict) else payload
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{path}: expected a non-empty 'steps' list")
    return plan_from_dicts(raw, source="script")


class ScriptPlanner:
    """A frozen script: the plan never changes, and there is nothing to repair."""

    def __init__(self, plan: Plan):
        self.frozen = plan

    def plan(self, instruction: str, prefix: str = "") -> Plan | None:
        return self.frozen

    def replan(self, instruction: str, plan: Plan, index: int, failure: dict) -> Plan | None:
        return None


PLAN_PROMPT = """You plan a short sequence of GUI steps for a macOS computer-use agent.
Reply with JSON only, no prose:
{{"steps": [{{"action": "open|click|focus|type|key", "target": "what to click (words, never coordinates)", "text": "text to type or key combo", "app": "app name"}}]}}
Rules: open launches or focuses an app; click/focus name an element by its visible label;
type writes the given text into the focused field; keep the plan to at most {limit} steps;
never include coordinates. Use Chinese or English labels as they appear on screen.
Examples:
- "打开 Finder 的下载文件夹" -> {{"steps": [{{"action": "open", "app": "Finder"}}, {{"action": "click", "target": "下载", "alternatives": ["Downloads"]}}]}}
- "在 TextEdit 新建文稿并输入 hello" -> {{"steps": [{{"action": "open", "app": "TextEdit"}}, {{"action": "click", "target": "新建文稿", "alternatives": ["New Document"]}}, {{"action": "focus", "target": "editable area"}}, {{"action": "type", "text": "hello"}}]}}
{memory}Task: {instruction}
"""

REPLAN_PROMPT = """A GUI step failed while running this task: {instruction}
Remaining plan: {remaining}
Failed step: {failed}
Reason: {reason}
Reply with JSON only: a replacement for the failed step and the steps after it.
Every step names a target in words (never coordinates). Same schema as:
{{"steps": [{{"action": "open|click|focus|type|key", "target": "...", "text": "...", "app": "..."}}]}}
"""


_ACTION_ALIASES = {"press": "key", "hotkey": "key", "shortcut": "key",
                   "menu": "click", "double_click": "click", "doubleclick": "click",
                   "write": "type", "input": "type", "launch": "open", "activate": "open"}


_COMBO_SYMBOLS = {"\u2318": "cmd", "\u2325": "alt", "\u21e7": "shift", "\u2303": "ctrl",
                  "\u23ce": "return", "\u21a9": "return", "\u232b": "delete",
                  "\u21e5": "tab", "\u238b": "esc"}


def _normalize_combo(text: str) -> str:
    """Planner-written key combos: symbols to names, and no accidental Shift.

    A model writes "Cmd+J" or "\u2318J" for what the keyboard means as cmd+j. The
    platform parser reads a capital letter as Shift, so cmd+J would be delivered
    as cmd+shift+j and do something else. Only an explicit shift modifier shifts.
    """
    raw = (text or "").strip()
    if not raw:
        return raw
    for symbol, name in _COMBO_SYMBOLS.items():
        if symbol in raw:
            joiner = "+" if symbol in "\u2318\u2325\u21e7\u2303" else ""
            raw = raw.replace(symbol, name + joiner)
    parts = [part.strip() for part in raw.split("+") if part.strip()]
    if not parts:
        return raw
    *modifiers, key = parts
    modifiers = [modifier.lower() for modifier in modifiers]
    if len(key) == 1 and key.isupper() and "shift" not in modifiers:
        key = key.lower()
    return "+".join(modifiers + [key])


def _coerce_step_dict(raw: dict) -> dict:
    """Map the common LLM verb/field variants onto the plan schema."""
    if set(raw) & set(COORD_KEYS):
        raise ValueError("a plan names targets, never coordinates")
    action = _ACTION_ALIASES.get(str(raw.get("action", "")).strip().lower(),
                                 str(raw.get("action", "")).strip().lower())
    target = raw.get("target") or raw.get("element") or raw.get("label") or raw.get("item") or ""
    text = raw.get("text") or raw.get("value") or ""
    app = raw.get("app") or raw.get("application") or ""
    if action == "key":
        text = raw.get("keys") or raw.get("key") or raw.get("combo") or text
        text = _normalize_combo(str(text))
    if action == "open" and not app:
        app = target or text
    step = {"action": action}
    if target:
        step["target"] = str(target)
    if text:
        step["text"] = str(text)
    if app:
        step["app"] = str(app)
    if raw.get("alternatives"):
        step["alternatives"] = raw["alternatives"]
    if raw.get("expect"):
        step["expect"] = raw["expect"]
    return step


def _parse_plan_json(raw: str) -> list[dict]:
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I).strip()
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in the reply")
    obj, _end = json.JSONDecoder().raw_decode(text[start:])
    steps = obj.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("JSON has no non-empty 'steps' list")
    return [_coerce_step_dict(s) for s in steps if isinstance(s, dict)]


_ZH_EN_LABELS = {
    "\u91cd\u65b0\u547d\u540d": "Rename", "\u91cd\u547d\u540d": "Rename",
    "\u65b0\u5efa\u6587\u4ef6\u5939": "New Folder", "\u65b0\u5efa\u6587\u7a3f": "New Document",
    "\u65b0\u5efa\u6807\u7b7e\u9875": "New Tab", "\u65b0\u5efa\u7a97\u53e3": "New Window",
    "\u9879\u76ee": "Items", "\u663e\u793a\u7b80\u4ecb": "Get Info", "\u7b80\u4ecb": "Get Info",
    "\u5236\u4f5c\u66ff\u8eab": "Make Alias", "\u521b\u5efa\u66ff\u8eab": "Make Alias",
    "\u79fb\u5230\u5e9f\u7eb8\u7bd3": "Move to Trash", "\u5feb\u901f\u67e5\u770b": "Quick Look",
    "\u6807\u7b7e": "Tags", "\u7ea2\u8272": "Red", "\u84dd\u8272": "Blue",
    "\u9ec4\u8272": "Yellow", "\u7eff\u8272": "Green", "\u6a59\u8272": "Orange",
    "\u7d2b\u8272": "Purple", "\u663e\u793a": "Show", "\u9690\u85cf": "Hide",
    "\u8def\u5f84\u680f": "Path Bar", "\u4fa7\u8fb9\u680f": "Sidebar",
    "\u5de5\u5177\u680f": "Toolbar", "\u72b6\u6001\u680f": "Status Bar",
    "\u901a\u7528": "General", "\u786c\u76d8": "Hard disks", "\u684c\u9762": "Desktop",
    "\u4e0b\u8f7d": "Downloads", "\u5e94\u7528\u7a0b\u5e8f": "Applications",
    "\u6587\u7a3f": "Documents", "\u504f\u597d\u8bbe\u7f6e": "Preferences",
    "\u8bbe\u7f6e": "Settings", "\u5206\u7ec4\u65b9\u5f0f": "Group By",
    "\u6392\u5e8f\u65b9\u5f0f": "Sort By", "\u540d\u79f0": "Name", "\u5927\u5c0f": "Size",
    "\u79cd\u7c7b": "Kind", "\u4fee\u6539\u65e5\u671f": "Date Modified",
    "\u7528\u4f5c\u9ed8\u8ba4": "Use as Defaults", "\u7528\u9ed8\u8ba4\u503c": "Use as Defaults",
    "\u8bbf\u8fbe": "Finder", "\u7ec8\u7aef": "Terminal", "\u6587\u672c\u7f16\u8f91": "TextEdit",
    "\u9884\u89c8": "Preview", "\u6253\u5f00": "Open", "\u5b58\u50a8": "Save",
    "\u53d6\u6d88": "Cancel", "\u5173\u95ed": "Close", "\u524d\u5f80": "Go",
    "\u6587\u4ef6\u5939": "Folder", "\u6587\u4ef6": "File",
}

_CJK = re.compile(r"[\u4e00-\u9fff]")


def label_aliases(query: str) -> list[str]:
    """English forms of a Chinese UI label, for a tree whose labels are English.

    The planner writes labels in whichever language it likes; Finder's menu
    here is English. "\u91cd\u65b0\u547d\u540d 3 \u4e2a\u9879\u76ee\u2026" becomes
    "Rename 3 Items\u2026" (… and the bare form both).
    """
    text = (query or "").strip()
    if not text or not _CJK.search(text):
        return []
    out = []
    translated = text
    for zh in sorted(_ZH_EN_LABELS, key=len, reverse=True):
        if zh in translated:
            translated = translated.replace(zh, " " + _ZH_EN_LABELS[zh] + " ")
    translated = translated.replace("\u4e2a", " ")  # the classifier: 3 \u4e2a\u9879\u76ee = 3 Items
    translated = re.sub(r"\s+([\u2026.,;:])", r"\1", translated)
    translated = re.sub(r"\s+", " ", translated).strip()
    if translated and translated != text:
        out.append(translated)
        bare = translated.rstrip("\u2026. ").strip()
        if bare and bare != translated:
            out.append(bare)
    return out


class ModelPlanner:
    """Plan from any text model: `complete(prompt) -> str` answering JSON.

    Only names, never coordinates: a plan with an `x`/`y` field is rejected
    outright, so a model cannot place a click.
    """

    def __init__(self, complete: Callable[[str], str], *, max_steps: int = 5):
        self.complete = complete
        self.max_steps = max_steps
        self.errors: list[str] = []

    def plan(self, instruction: str, prefix: str = "") -> Plan | None:
        memory = f"{prefix.rstrip()}\n\n" if prefix and prefix.strip() else ""
        prompt = PLAN_PROMPT.format(instruction=instruction, memory=memory,
                                    limit=self.max_steps)
        try:
            steps = _parse_plan_json(self.complete(prompt))
            plan = plan_from_dicts(steps[:self.max_steps], source="model")
        except Exception as exc:  # noqa: BLE001 - a bad reply is an unplanned task
            self.errors.append(str(exc))
            return None
        return plan

    def replan(self, instruction: str, plan: Plan, index: int, failure: dict) -> Plan | None:
        remaining = [s.as_dict() for s in plan.steps[index + 1:]]
        prompt = REPLAN_PROMPT.format(
            instruction=instruction, remaining=json.dumps(remaining, ensure_ascii=False),
            failed=json.dumps(plan.steps[index].as_dict(), ensure_ascii=False),
            reason=failure.get("reason", ""),
            limit=str(self.max_steps))
        try:
            steps = _parse_plan_json(self.complete(prompt))
            return plan_from_dicts(steps[:self.max_steps], source="model:replan")
        except Exception as exc:  # noqa: BLE001
            self.errors.append(str(exc))
            return None


class CompositePlanner:
    """Templates first, a model only when no template fits."""

    def __init__(self, *planners):
        self.planners = [p for p in planners if p is not None]

    def plan(self, instruction: str, prefix: str = "") -> Plan | None:
        for planner in self.planners:
            try:
                plan = planner.plan(instruction, prefix=prefix)
            except TypeError:
                plan = planner.plan(instruction)
            if plan is not None and plan.steps:
                return plan
        return None

    def replan(self, instruction: str, plan: Plan, index: int, failure: dict) -> Plan | None:
        for planner in self.planners:
            if hasattr(planner, "replan"):
                new = planner.replan(instruction, plan, index, failure)
                if new is not None and new.steps:
                    return new
        return None


# ------------------------------------------------------------- flow library


def normalize_instruction(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


class FlowLibrary(Protocol):
    def lookup(self, instruction: str) -> dict | None: ...
    def record(self, flow: dict) -> dict: ...


class JsonlFlowLibrary:
    """File-backed reference flow library: one verified flow per JSON line."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def record(self, flow: dict) -> dict:
        stored = dict(flow)
        stored.setdefault("id", "flow-" + uuid.uuid4().hex[:12])
        stored.setdefault("schema", FLOW_SCHEMA)
        stored.setdefault("recorded_at",
                          datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        stored["normalized"] = normalize_instruction(stored.get("instruction", ""))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(stored, ensure_ascii=False) + "\n")
        return stored

    def lookup(self, instruction: str) -> dict | None:
        if not self.path.exists():
            return None
        key = normalize_instruction(instruction)
        found: dict | None = None
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                flow = json.loads(line)
            except json.JSONDecodeError:
                continue
            if (flow.get("normalized") == key and flow.get("outcome") == "verified"
                    and flow.get("plan")):
                found = flow
        return found

    def flows(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                with contextlib.suppress(json.JSONDecodeError):
                    out.append(json.loads(line))
        return out


class MemoryLayerBridge:
    """Adapt lane 1's flow library to `lookup` / `record` without editing it.

    The agent only needs `lookup(instruction)` and `record(flow)`. If lane 1
    names them differently, this bridge maps to the first callable it finds.
    """

    LOOKUP_NAMES = ("lookup", "lookup_flow", "find_flow", "get_flow")
    RECORD_NAMES = ("record", "record_flow", "save_flow", "add_flow")

    def __init__(self, backend: Any):
        self.backend = backend

    def _method(self, names: Iterable[str]) -> Callable | None:
        for name in names:
            method = getattr(self.backend, name, None)
            if callable(method):
                return method
        return None

    def lookup(self, instruction: str) -> dict | None:
        method = self._method(self.LOOKUP_NAMES)
        if method is None:
            return None
        flow = method(instruction)
        if isinstance(flow, dict):
            return flow
        as_dict = getattr(flow, "as_dict", None)
        return as_dict() if callable(as_dict) else None

    def record(self, flow: dict) -> dict:
        method = self._method(self.RECORD_NAMES)
        if method is None:
            return flow
        stored = method(flow)
        return stored if isinstance(stored, dict) else flow


def flow_name(instruction: str) -> str:
    return "skyfall:" + normalize_instruction(instruction)


class SkyfallMemoryLibrary:
    """Lane 1's `harness.skyfall_memory.Memory` behind the agent's flow calls.

    No edits to lane 1: this only calls `recall_flow(name=...)` and
    `save_flow(name, app=, description=, states=, transitions=)`. A plan of N
    steps becomes N+1 states (`s0` before the first step, `sN` after the
    last); transition i stores the step's JSON in `action` and is keyed by
    `expect`. The flow's description is the original instruction, its app the
    first app the plan names.
    """

    def __init__(self, memory: Any):
        self.memory = memory

    @staticmethod
    def _expectations(step: dict) -> list[str]:
        out = []
        for value in [step.get("expect"), *(step.get("expect_any") or [])]:
            if value and value not in out:
                out.append(str(value))
        return out

    def lookup(self, instruction: str) -> dict | None:
        try:
            flows = self.memory.recall_flow(name=flow_name(instruction), touch=True)
        except Exception:  # noqa: BLE001 - a memory read must not break the run
            return None
        for flow in flows:
            steps = []
            for tr in getattr(flow, "transitions", ()) or ():
                try:
                    steps.append(json.loads(tr.action))
                except (TypeError, ValueError):
                    return None
            if not steps:
                return None
            return {
                "id": flow.name,
                "instruction": flow.description or instruction,
                "normalized": normalize_instruction(instruction),
                "outcome": "verified",
                "apps": [flow.app] if getattr(flow, "app", "") else [],
                "plan": steps,
                "uses": getattr(flow, "uses", 0),
            }
        return None

    def record(self, flow: dict) -> dict:
        steps = list(flow.get("plan") or [])
        if not steps:
            return flow
        state_names = [f"s{i}" for i in range(len(steps) + 1)]
        transitions = [
            {"from": state_names[i], "to": state_names[i + 1],
             "action": json.dumps(step, ensure_ascii=False),
             "expect": self._expectations(step)}
            for i, step in enumerate(steps)]
        apps = flow.get("apps") or []
        app = apps[0] if apps else "any"
        saved = self.memory.save_flow(
            flow_name(flow.get("instruction", "")), app=app,
            description=str(flow.get("instruction", "")),
            states=state_names, transitions=transitions,
            preconditions=[f"app:{app}"])
        return {**flow, "id": saved.name}

    def prefix(self, app: str | None = None, *, max_tokens: int = 320,
               query: str | None = None, session_id: str | None = None) -> str:
        fn = getattr(self.memory, "memory_prefix", None)
        if not callable(fn):
            return ""
        try:
            return str(fn(app, max_tokens=max_tokens, query=query, session_id=session_id) or "")
        except TypeError:
            pass
        except Exception:  # noqa: BLE001 - a memory read must not break the run
            return ""
        try:
            return str(fn(app, max_tokens=max_tokens) or "")
        except Exception:  # noqa: BLE001
            return ""

    def pins(self, app: str | None = None, *, window: str | None = None,
             limit: int = 64, max_age: float | None = None) -> list[dict]:
        fn = getattr(self.memory, "pins", None)
        if not callable(fn):
            return []
        try:
            rows = fn(app, window=window, limit=limit, max_age=max_age)
        except TypeError:
            try:
                rows = fn(app, window=window, limit=limit)
            except Exception:  # noqa: BLE001
                return []
        except Exception:  # noqa: BLE001
            return []
        return [
            {"app": r.app, "window": r.window, "role": r.role, "label": r.label,
             "path": list(r.path), "rect": list(r.rect)}
            for r in rows or []
        ]

    def remember_pin_miss(self, app: str, window: str, *, role: str, label: str = "",
                          path: Iterable[int] = ()) -> None:
        fn = getattr(self.memory, "record_pin_miss", None)
        if not callable(fn):
            return
        try:
            fn(app, window, role=role, label=label, path=tuple(path))
        except Exception:  # noqa: BLE001
            pass

    def save_task(self, session_id: str, **fields: Any) -> None:
        fn = getattr(self.memory, "save_task", None)
        if not callable(fn):
            return
        try:
            fn(session_id, **fields)
        except Exception:  # noqa: BLE001 - task state is best-effort
            pass

    def remember_pin(self, app: str, window: str, *, role: str, label: str = "",
                     path: Iterable[int] = (), rect: Iterable[int] = (0, 0, 0, 0)) -> None:
        fn = getattr(self.memory, "remember_pin", None)
        if not callable(fn):
            return
        try:
            fn(app, window, role=role, label=label, path=tuple(path), rect=tuple(rect))
        except Exception:  # noqa: BLE001
            pass

    def record_summary(self, session_id: str, lines: Iterable[str]) -> bool:
        fn = getattr(self.memory, "remember_summary", None)
        if not callable(fn):
            return False
        try:
            fn(session_id, list(lines))
            return True
        except Exception:  # noqa: BLE001
            return False


def open_library(path: str | Path | None = None) -> FlowLibrary:
    if path is not None:
        return JsonlFlowLibrary(path)
    try:
        from .skyfall_memory import default_memory
    except Exception:  # noqa: BLE001 - no memory layer on this checkout
        return JsonlFlowLibrary(DEFAULT_FLOWS)
    return SkyfallMemoryLibrary(default_memory())


# ------------------------------------------------------------------- device


class Device(Protocol):
    def observe(self) -> list[Element]: ...
    def act(self, action: str, element: Element | None = None, text: str = "") -> dict: ...
    def activate(self, app: str) -> dict: ...
    def frontmost(self) -> str: ...
    def verify_focus(self, element: Element) -> dict: ...
    def verify_typed(self, element: Element, expected: str) -> dict: ...


def incremental_default() -> bool:
    """The live CLI keeps incremental observation off unless SKYFALL_INCREMENTAL=1.

    The 2026-12-27 live pass (results/skyfall-live-eval/summary20-incremental.json)
    missed its pre-registered gate: p50 712.4 ms (gate <= 600) and 19/20 tasks
    (the E9 gate-fallback bug is fixed here). Off by default until a pass passes.
    """
    raw = os.environ.get("SKYFALL_INCREMENTAL", "0").strip().lower()
    return raw in ("1", "true", "on", "yes")


def _match_element(element: Element, tree: list[Element]) -> Element | None:
    """The same target in a fresh tree: role+label, then rect or path."""
    meta = element.meta or {}
    rect = (element.x, element.y, element.w, element.h)
    path = tuple(meta.get("path") or ())
    hits = [el for el in tree
            if el.role == element.role and el.label == element.label]
    if not hits:
        return None
    if len(hits) == 1:
        return hits[0]
    exact = [el for el in hits if (el.x, el.y, el.w, el.h) == rect]
    if exact:
        return exact[0]
    by_path = [el for el in hits if tuple((el.meta or {}).get("path") or ()) == path]
    return by_path[0] if by_path else None


class BackgroundRefused(RuntimeError):
    """A step that needs the pointer or a key event in background (bg_ax) mode."""


class DriverDevice:
    """A `harness.driver` Driver as the agent's device.

    `window_bindings` maps an app name to the window title its steps are bound
    to (`{"Finder": "skyfall-eval"}`). Observations then read only that
    window and refuse when another window of the app is in front, and
    activating the app raises the bound window instead of whatever the app
    opens at.

    With `incremental=True` observations go through `IncrementalObserver`:
    the first read of an app/window is full, later reads re-read only what the
    app's AX notification stream said changed, and a read with no new event
    reuses the cached tree. `last_exact` says whether the last tree came from a
    full read (True) or from the notification-informed incremental path
    (False); the agent turns a failed verification on a False tree into a full
    re-read and re-verify.
    """

    def __init__(self, driver, *, window_bindings: dict[str, str] | None = None,
                 incremental: bool = False, hint_pump_s: float = 0.002,
                 settle_idle_ms: float = 8.0, settle_timeout_s: float = 0.12,
                 carry_ttl_s: float = 4.0, background: bool = False):
        self.driver = driver
        self.window_bindings = {k.strip().lower(): v.strip()
                                for k, v in (window_bindings or {}).items()
                                if k and str(v or "").strip()}
        self.background = bool(background)
        self.target_app: str = ""
        if self.background:
            incremental = False
        self.incremental = bool(incremental)
        self.hint_pump_s = max(0.0, float(hint_pump_s))
        self.settle_idle_s = max(0.0, float(settle_idle_ms) / 1000.0)
        self.settle_timeout_s = max(0.0, float(settle_timeout_s))
        self.carry_ttl_s = max(0.0, float(carry_ttl_s))
        self._inc = None
        self._inc_ctx = None
        self._inc_elements: list[Element] = []
        self._inc_at = 0.0
        self._stream = None
        self._stream_pid: int | None = None
        self._stream_seq = 0
        self._stream_dropped = 0
        self.last_mode = "full"
        self.last_exact = True
        self.mode_counts: dict[str, int] = {}
        self._observe_log = os.environ.get("SKYFALL_OBSERVE_LOG", "")
        self.cold_reason = ""
        self.stream_reason = ""

    def _binding_for(self, app: str) -> str | None:
        return self.window_bindings.get((app or "").strip().lower())

    DEEP_APPS = {"system settings": 10, "系统设置": 10, "safari": 10}

    def _observe_spec(self, front: str) -> tuple[dict, str | None]:
        window = self._binding_for(front)
        depth = self.DEEP_APPS.get((front or "").strip().lower())
        if depth is not None:
            kwargs = {"depth": depth, "limit": 800}
            if window:
                kwargs["window"] = window
            return kwargs, window
        if window:
            return {"window": window}, window
        return {}, None

    def observe(self, *, fresh: bool = False) -> list[Element]:
        if self.background or not self.incremental:
            return self._direct_observe()
        try:
            return self._incremental_observe(force_full=fresh)
        except Exception as exc:  # noqa: BLE001 - see below
            if type(exc).__name__ == "WindowMismatch":
                raise
            self._drop_incremental()
        elements = self._direct_observe()
        self._set_mode("full-error", exact=True)
        return elements

    def _direct_observe(self) -> list[Element]:
        if self.background:
            return self._background_observe()
        try:
            front = self.driver.frontmost()
        except Exception:  # noqa: BLE001 - an unknown front simply runs unbound
            front = ""
        kwargs, _window = self._observe_spec(front)
        return self.driver.elements(**kwargs)

    def observe_unclipped(self) -> list[Element]:
        """The bound window's whole tree, including rows above/below the fold.

        The clipped read is what keeps a 41-row list cheap; this one is only
        asked when a queried target is missing from it, to find out whether
        the row exists but is scrolled out of view.
        """
        try:
            front = self.driver.frontmost()
        except Exception:  # noqa: BLE001 - an unknown front simply runs unbound
            front = ""
        kwargs, _window = self._observe_spec(front)
        kwargs.pop("limit", None)
        try:
            return list(self.driver.elements(**kwargs, limit=1200, clip=False) or [])
        except Exception:  # noqa: BLE001 - no unclipped read is not a failure
            return []

    def scroll_into_view(self, element: Element) -> bool:
        """Bring a clipped element into view: AXScrollToVisible, else a wheel scroll.

        Finder's sidebar rows expose no scroll action, so the fallback points
        the wheel at the hosting window (the element's own column, near the
        window's bottom edge) and scrolls until the clipped read shows the
        row. A row that never appears leaves the step failed as before.
        """
        handle = (element.meta or {}).get("handle")
        ax = getattr(self.driver, "ax", None)
        if (handle is not None and ax is not None
                and "AXScrollToVisible" in ((element.meta or {}).get("actions") or [])):
            try:
                if ax.perform(handle, "AXScrollToVisible") == 0:
                    return True
            except Exception:  # noqa: BLE001 - fall through to the wheel
                pass
        move = getattr(self.driver, "move", None)
        if not callable(move):
            move = getattr(getattr(self.driver, "events", None), "move", None)
        wheel = getattr(self.driver, "scroll", None)
        if not callable(move) or not callable(wheel):
            return False
        try:
            tree = self.observe_unclipped()
        except Exception:  # noqa: BLE001
            tree = []
        host = next((e for e in tree
                     if (e.role or "") == "window" and e.x <= element.cx <= e.x + e.w),
                    None)
        if host is None or host.h < 120:
            return False
        x = min(max(element.cx, host.x + 20), host.x + host.w - 20)
        y = host.y + host.h - 40
        move(x, y)
        for _ in range(10):
            wheel(-6)
            time.sleep(0.12)
            try:
                seen = self.observe()
            except Exception:  # noqa: BLE001 - an unreadable window is not a scroll
                return False
            if any((e.role, e.label) == (element.role, element.label) for e in seen):
                return True
        return False

    def _background_observe(self) -> list[Element]:
        """Read the target app by name; the frontmost app is never consulted."""
        app = self.target_app
        if not app:
            try:
                app = self.driver.frontmost() or ""
            except Exception:  # noqa: BLE001
                app = ""
        if not app:
            return []
        window = self._binding_for(app)
        if window:
            try:
                return list(self.driver.elements(app=app, window=window) or [])
            except Exception as exc:  # noqa: BLE001 - fall back to the app-wide read
                if type(exc).__name__ != "WindowMismatch":
                    raise
        try:
            return list(self.driver.elements(app=app) or [])
        except Exception as exc:  # noqa: BLE001 - a failed background read is an answer
            raise BackgroundRefused(
                f"background read of {app!r} failed: {type(exc).__name__}: {exc}") from exc

    # -------------------------------------------------------- incremental path

    def _set_mode(self, mode: str, *, exact: bool, stats=None) -> None:
        self.last_mode = mode
        self.last_exact = bool(exact)
        self.mode_counts[mode] = self.mode_counts.get(mode, 0) + 1
        if not self._observe_log:
            return
        row = {"t": round(time.time(), 3), "mode": mode, "exact": bool(exact)}
        if stats is not None:
            row.update(calls=int(getattr(stats, "calls", 0)),
                       nodes_read=int(getattr(stats, "nodes_read", 0)),
                       nodes_kept=int(getattr(stats, "nodes_kept", 0)),
                       ms=round(float(getattr(stats, "ms", 0.0)), 2))
            inc = self._inc
            if inc is not None:
                try:
                    row["roots"] = [
                        [r.title, inc._subtree_size(r.node)] for r in inc._roots]
                except Exception:  # noqa: BLE001
                    pass
            row["why"] = self.cold_reason
            row["stream_reason"] = self.stream_reason
        try:
            with open(self._observe_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
        except OSError:
            pass

    def _drop_incremental(self) -> None:
        self._inc = None
        self._inc_ctx = None
        self._inc_elements = []
        self._stop_stream()

    def _stop_stream(self) -> None:
        stream, self._stream = self._stream, None
        self._stream_pid = None
        self._stream_seq = 0
        self._stream_dropped = 0
        if stream is not None:
            try:
                stream.stop()
            except Exception:  # noqa: BLE001 - a dead stream only costs a full read
                pass

    def _start_stream(self, pid: int | None) -> None:
        self._stop_stream()
        if pid is None:
            return
        try:
            from .skyfall_notify import NotificationStream
            stream = NotificationStream(int(pid), ax=self.driver.ax,
                                        cap=2048, retain=True).start()
        except Exception:  # noqa: BLE001 - no stream means no hints, full reads
            return
        self._stream = stream
        self._stream_pid = int(pid)
        self._stream_seq = 0
        self._stream_dropped = 0

    def _mark_stream_seen(self) -> None:
        stream = self._stream
        if stream is None:
            return
        try:
            seqs = [int(e.seq) for e in stream.events]
        except Exception:  # noqa: BLE001
            seqs = []
        if seqs:
            self._stream_seq = max(seqs)
        self._stream_dropped = int(getattr(stream, "dropped", 0))

    def _drain_events(self, *, settle: bool = True):
        """Events since the last observation, or None when the stream cannot vouch."""
        stream = self._stream
        if stream is None:
            self.stream_reason = "no-stream"
            return None
        if int(getattr(stream, "dropped", 0)) != self._stream_dropped:
            self.stream_reason = "dropped"
            return None
        try:
            stream.pump(self.hint_pump_s)
        except Exception as exc:  # noqa: BLE001
            self.stream_reason = f"pump:{type(exc).__name__}"
            return None
        if settle:
            fresh = [e for e in stream.events if int(e.seq) > self._stream_seq]
            if fresh:
                last_raw = stream.raw
                deadline = time.perf_counter() + self.settle_timeout_s
                quiet_at = time.perf_counter() + self.settle_idle_s
                while time.perf_counter() < deadline:
                    left = max(0.0, deadline - time.perf_counter())
                    try:
                        stream.pump(min(0.004, left))
                    except Exception:  # noqa: BLE001
                        return None
                    if stream.raw != last_raw:
                        last_raw = stream.raw
                        quiet_at = time.perf_counter() + self.settle_idle_s
                    if time.perf_counter() >= quiet_at:
                        break
        if int(getattr(stream, "dropped", 0)) != self._stream_dropped:
            self.stream_reason = "dropped2"
            return None
        events = [e for e in list(stream.events) if int(e.seq) > self._stream_seq]
        if events:
            first = min(int(e.seq) for e in events)
            if first > self._stream_seq + 1:
                self.stream_reason = f"gap:{self._stream_seq}->{first}"
                return None  # a deliverable event was lost between reads
            self._stream_seq = max(int(e.seq) for e in events)
        self.stream_reason = ""
        return events

    def _incremental_observe(self, *, force_full: bool = False) -> list[Element]:
        from .driver_macos import Unsupported
        from .skyfall_observe import ChangeHint, IncrementalObserver

        caps = self.driver.capabilities()
        if not caps.tree:
            raise Unsupported(caps.reason or "accessibility tree is unavailable")
        try:
            front = self.driver.frontmost()
        except Exception:  # noqa: BLE001 - an unknown front simply runs unbound
            front = ""
        kwargs, window = self._observe_spec(front)
        depth = int(kwargs.get("depth", 8))
        limit = int(kwargs.get("limit", 400))
        pid = None
        ax = getattr(self.driver, "ax", None)
        if ax is not None:
            try:
                pid = ax.front_pid()
            except Exception:  # noqa: BLE001
                pid = None
        ctx = ((front or "").strip().lower(), kwargs.get("window") or "",
               depth, limit, pid)
        now = time.perf_counter()
        if force_full or self._inc is None or ctx != self._inc_ctx \
                or (now - self._inc_at) > self.carry_ttl_s:
            self.cold_reason = ("force" if force_full else "no-cache" if self._inc is None
                                else "ctx" if ctx != self._inc_ctx else "ttl")
            return self._cold_observe(window, depth, limit, ctx, pid, now)

        events = self._drain_events()
        if events is None:
            self.cold_reason = "stream"
            return self._cold_observe(window, depth, limit, ctx, pid, now)
        if not events:
            self._set_mode("carry", exact=False)
            return list(self._inc_elements)

        hints: list[ChangeHint] = []
        seen: set[tuple] = set()
        for event in events:
            name = str(getattr(event, "name", "") or "")
            element = getattr(event, "element", None) or None
            try:
                el_key = int(element) if element else 0
            except (TypeError, ValueError):
                el_key = id(element)
            key = (name, el_key)
            if key in seen:
                continue
            seen.add(key)
            hints.append(ChangeHint(name=name, element=element))
        try:
            elements = list(self._inc.observe(hints, window=window))
        finally:
            if self._stream is not None:
                try:
                    self._stream.release_retained()
                except Exception:  # noqa: BLE001
                    pass
        stats = self._inc.stats
        mode = stats.mode or "incremental"
        exact = mode in ("cold", "full", "fallback")
        self._inc_elements = elements
        self._inc_at = time.perf_counter()
        self._set_mode(mode, exact=exact, stats=stats)
        return list(elements)

    def _cold_observe(self, window, depth, limit, ctx, pid, now) -> list[Element]:
        from .skyfall_observe import IncrementalObserver

        self._start_stream(None)
        observer = IncrementalObserver(self.driver, depth=depth, limit=limit)
        elements = list(observer.observe(None, window=window))
        self._start_stream(pid)
        self._inc = observer
        self._inc_ctx = ctx
        self._inc_elements = elements
        self._inc_at = time.perf_counter()
        stats = observer.stats
        mode = stats.mode or "cold"
        self._mark_stream_seen()
        self._set_mode(mode, exact=True, stats=stats)
        return list(elements)

    def _refresh_target(self, element: Element, action: str) -> Element | None:
        """Gate before acting: drop or relocate a target the screen moved under.

        Applies any notification the stream collected since the last observation
        (incremental, so only the hinted branch is re-read), then probes the
        target handle's role/geometry (~3 IPC) and full-re-reads when the target
        is dead or moved. A target that no longer exists returns None and is not
        clicked.
        """
        if not self.incremental or element is None:
            return element
        meta = element.meta or {}
        if action not in ("click", "press", "focus") or meta.get("menu"):
            return element
        try:
            tree = self._incremental_observe(force_full=False)
        except Exception:  # noqa: BLE001 - keep the last observation on a failed refresh
            return element
        if self.last_mode != "carry":
            matched = _match_element(element, tree)
            if matched is None:
                try:
                    tree = self.observe(fresh=True)
                except Exception:  # noqa: BLE001
                    return None
                matched = _match_element(element, tree)
                if matched is None:
                    return None
            element = matched
        handle = (element.meta or {}).get("handle")
        if handle is None:
            return element
        try:
            from .driver_macos import normalise_role
            ax = self.driver.ax
            role = normalise_role(ax.attr(handle, "AXRole"))
            pos = ax.attr(handle, "AXPosition")
            size = ax.attr(handle, "AXSize")
        except Exception:  # noqa: BLE001 - an unreadable target is re-read fresh
            role, pos, size = None, None, None
        moved = (isinstance(pos, tuple) and isinstance(size, tuple)
                 and (abs(pos[1] - element.x) > 1 or abs(pos[2] - element.y) > 1
                      or abs(size[1] - element.w) > 1 or abs(size[2] - element.h) > 1))
        if role != element.role or moved or pos is None or size is None:
            try:
                tree = self.observe(fresh=True)
            except Exception:  # noqa: BLE001 - a failed refresh falls back to the old target
                return element
            return _match_element(element, tree)
        return element

    def menu_elements(self) -> list[Element]:
        """The front app's menu-bar items, for a click the window tree cannot answer."""
        fn = getattr(self.driver, "menu_elements", None)
        if not callable(fn):
            return []
        try:
            return list(fn() or [])
        except Exception:  # noqa: BLE001 - no menu source is simply no fallback
            return []

    def act(self, action: str, element: Element | None = None, text: str = "") -> dict:
        if self.background:
            return self._act_background(action, element, text)
        if action == "click" and element is not None and (element.meta or {}).get("menu"):
            return self.driver.act("press", element, text)
        if element is not None and action in ("click", "rightclick", "doubleclick",
                                              "press", "focus"):
            fresh = self._refresh_target(element, action)
            if fresh is None:
                return {"did": "missed", "stale": True, "target": element.label}
            element = fresh
        if action in ("rightclick", "doubleclick") and element is not None:
            # A right-click opens the context menu (Finder's Tags live there);
            # a double-click opens a folder or a document.
            return self.driver.click(element.cx, element.cy,
                                     button="right" if action == "rightclick" else "left",
                                     double=action == "doubleclick")
        return self.driver.act(action, element, text)

    def _act_background(self, action: str, element: Element | None, text: str) -> dict:
        """The bg_ax path: AXPress, AXValue writes and window closes only.

        No pointer event, no key event, no foreground change. A step the
        accessibility model cannot express raises BackgroundRefused so the
        caller can route it to a virtual display or the exclusive screen.
        """
        if element is not None and action in ("click", "press", "focus"):
            fresh = self._refresh_target(element, action)
            if fresh is None:
                return {"did": "missed", "stale": True, "target": element.label}
            element = fresh
        if action in ("click", "press"):
            if element is None:
                raise BackgroundRefused(f"{action} needs an element in background mode")
            if (element.meta or {}).get("menu"):
                return {**self.driver.act("press", element, text), "mode": "background"}
            actions = list((element.meta or {}).get("actions") or [])
            if "AXPress" not in actions:
                raise BackgroundRefused(
                    f"{element.label!r} exposes no AXPress (actions: {actions}); "
                    "background mode will not move the pointer")
            return {**self.driver.act("press", element, text), "mode": "background"}
        if action == "focus":
            if element is None:
                raise BackgroundRefused("focus needs an element in background mode")
            return {**self.driver.act("focus", element, text), "mode": "background"}
        if action == "type":
            if element is None:
                raise BackgroundRefused("type needs an element handle in background mode")
            setter = getattr(self.driver, "set_value", None)
            if not callable(setter):
                raise BackgroundRefused("this driver has no AXValue setter")
            receipt = setter(element, text)
            return {**receipt, "did": "executed", "action": "type", "mode": "background"}
        if action == "key":
            combo = (text or "").strip().lower().replace(" ", "")
            if combo in ("cmd+w", "command+w"):
                return self._background_close_window()
            raise BackgroundRefused(
                f"key {text!r} needs the foreground; background mode only maps cmd+w "
                "to AXCloseButton")
        if action == "scroll":
            raise BackgroundRefused("scroll needs the foreground; background mode refuses it")
        if action == "open":
            return self.activate(text)
        raise BackgroundRefused(f"unsupported background action {action!r}")

    def _background_close_window(self) -> dict:
        """Close the target app's front standard window through AXCloseButton."""
        app = self.target_app
        if not app:
            raise BackgroundRefused("no target app to close a window of")
        ax = getattr(self.driver, "ax", None)
        if ax is None:
            raise BackgroundRefused("no accessibility backend to close a window")
        pid = ax.pid_named(app)
        if pid is None:
            raise BackgroundRefused(f"{app!r} is not running")
        windows = ax.attr(ax.app(pid), "AXWindows") or []
        standards = [w for w in windows
                     if ax.attr(w, "AXSubrole") in (None, "", "AXStandardWindow")]
        if not standards:
            raise BackgroundRefused(f"{app!r} has no standard window to close")
        win = standards[0]
        title = str(ax.attr(win, "AXTitle") or "")
        btn = ax.attr(win, "AXCloseButton")
        if btn is None:
            raise BackgroundRefused(f"window {title!r} exposes no AXCloseButton")
        err = ax.perform(btn, "AXPress")
        if err != 0:
            raise BackgroundRefused(f"AXPress on AXCloseButton failed with AX error {err}")
        time.sleep(float(getattr(self.driver, "settle", 0.1) or 0.0))
        return {"did": "executed", "action": "key", "closed": title,
                "via": "AXCloseButton", "mode": "background"}

    def activate(self, app: str) -> dict:
        if self.background:
            return self._background_open(app)
        window = self._binding_for(app)
        if window:
            try:
                return self.driver.activate(app, window=window)
            except TypeError:
                pass
        return self.driver.activate(app)

    def _background_open(self, app: str) -> dict:
        """`open -g` the app and read its window tree; the frontmost app stays put."""
        opener = getattr(self.driver, "open_app", None)
        if not callable(opener):
            raise BackgroundRefused("this driver cannot open an app in the background")
        receipt = opener(app)
        self.target_app = app
        deadline = time.time() + 2.5
        count = 0
        while True:
            try:
                count = len(self._background_observe())
            except Exception:  # noqa: BLE001 - not readable yet
                count = 0
            if count or time.time() >= deadline:
                break
            time.sleep(0.15)
        if not count:
            raise BackgroundRefused(
                f"{app!r} opened in the background but exposes no readable window tree")
        return {"opened": app, "pid": receipt.get("pid"), "background": True,
                "elements": count, "frontmost_untouched": True}

    def frontmost(self) -> str:
        return self.driver.frontmost()

    def bound_window_open(self, app: str) -> bool | None:
        """Whether the bound window for `app` is still open (None when unbound)."""
        window = self._binding_for(app)
        if not window:
            return None
        check = getattr(self.driver, "bound_window_open", None)
        if not callable(check):
            return None
        try:
            return check(app, window)
        except Exception:  # noqa: BLE001 - an unreadable answer is not "closed"
            return None

    def verify_focus(self, element: Element) -> dict:
        return self.driver.verify_focus(element)

    def verify_typed(self, element: Element, expected: str) -> dict:
        return self.driver.verify_typed(element, expected)

    def screen_locked(self) -> bool | None:
        try:
            return self.driver.screen_locked()
        except Exception:  # noqa: BLE001
            return None


class DemoDevice:
    """A synthetic Finder + TextEdit screen for the offline CLI and tests.

    It behaves like the real thing on the two flows the templates produce:
    activating an app changes the frontmost app, clicking a sidebar row opens
    that folder (and changes the tree), New Document shows an editor, and
    typing lands only in a focused editor and is read back by `verify_typed`.
    """

    SIDEBAR = ("最近使用", "应用程序", "桌面", "下载", "文稿")
    FOLDER_FILES = {"下载": ("report.pdf", "notes.txt"), "文稿": ("letter.txt",)}

    def __init__(self):
        self.app = "TextEdit"
        self.folder = "最近使用"
        self.document = False
        self.editor_text = ""
        self.focused: str | None = None
        self.focus_history: list[str] = []
        self.actions: list[dict] = []

    def _finder_elements(self) -> list[Element]:
        out = [Element("window", f"Finder — {self.folder}", 0, 0, 400, 24, "code")]
        for index, name in enumerate(self.SIDEBAR):
            out.append(Element("row", name, 10, 40 + index * 28, 160, 24, "code",
                               meta={"selected": name == self.folder}))
        for index, name in enumerate(self.FOLDER_FILES.get(self.folder, ())):
            out.append(Element("cell", name, 220, 40 + index * 28, 240, 24, "code"))
        return out

    def _textedit_elements(self) -> list[Element]:
        out = [Element("window", "TextEdit", 0, 0, 400, 24, "code")]
        if not self.document:
            out.append(Element("button", "新建文稿", 40, 60, 120, 32, "code"))
        else:
            out.append(Element("editor", "editable area", 40, 100, 600, 320, "code",
                               meta={"text": self.editor_text}))
        return out

    def observe(self) -> list[Element]:
        return self._finder_elements() if self.app == "Finder" else self._textedit_elements()

    def _find(self, element: Element) -> Element | None:
        for candidate in self.observe():
            if (candidate.role, candidate.label) == (element.role, element.label):
                return candidate
        return None

    def act(self, action: str, element: Element | None = None, text: str = "") -> dict:
        self.actions.append({"action": action,
                             "target": None if element is None else element.label,
                             "text": text})
        if action == "click":
            hit = self._find(element) if element is not None else None
            if hit is None:
                return {"did": "missed"}
            if self.app == "Finder" and hit.label in self.SIDEBAR:
                self.folder = hit.label
            elif self.app == "TextEdit" and hit.label in ("新建文稿", "New Document"):
                self.document = True
                self.editor_text = ""
            return {"did": "clicked", "label": hit.label}
        if action == "focus":
            hit = self._find(element) if element is not None else None
            if hit is None:
                return {"did": "missed"}
            self.focused = hit.label
            self.focus_history.append(hit.label)
            return {"did": "focused", "label": hit.label}
        if action == "type":
            if self.focused in ("editable area", "文本区域", "text field") and self.document:
                self.editor_text = text
                return {"did": "typed", "landed": True}
            return {"did": "typed", "landed": False}
        if action == "key":
            return {"did": "key", "combo": text}
        if action == "scroll":
            return {"did": "scroll"}
        return {"did": action}

    def activate(self, app: str) -> dict:
        self.app = app
        self.focused = None
        return {"app": app, "frontmost": True}

    def frontmost(self) -> str:
        return self.app

    def verify_focus(self, element: Element) -> dict:
        ok = self.focused == element.label
        return {"ok": ok, "why": f"{element.label!r} {'has' if ok else 'does not have'} keyboard focus"}

    def verify_typed(self, element: Element, expected: str) -> dict:
        from .driver import _text_landed
        seen = self.editor_text if self.document else ""
        return {"expected": expected, "seen": seen,
                "ok": bool(expected) and _text_landed(expected, seen)}


# -------------------------------------------------------------------- agent


@dataclass
class AgentResult:
    instruction: str
    status: str                       # done | failed | unplanned | cancelled
    plan_source: str = ""
    steps: list[dict] = field(default_factory=list)
    replans: int = 0
    calls: int = 0
    reused: bool = False
    flow_id: str | None = None
    recorded: bool = False
    reason: str = ""
    log: list[str] = field(default_factory=list)
    wall_ms: float = 0.0
    plan: dict | None = None
    reads: int = 0
    pins_reused: int = 0
    pins_learned: int = 0
    summary_id: str = ""
    memory_prefix: str = ""
    planner_calls: int = 0
    planner_network: bool = False
    planner_backends: list[str] = field(default_factory=list)
    planner_ms: list[float] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "instruction": self.instruction, "status": self.status,
            "plan_source": self.plan_source, "plan": self.plan,
            "steps": self.steps, "replans": self.replans, "calls": self.calls,
            "reused": self.reused, "flow_id": self.flow_id, "recorded": self.recorded,
            "reason": self.reason, "log": self.log, "wall_ms": round(self.wall_ms, 2),
            "reads": self.reads, "pins_reused": self.pins_reused,
            "pins_learned": self.pins_learned, "summary_id": self.summary_id,
            "memory_prefix": self.memory_prefix,
            "planner_calls": self.planner_calls,
            "planner_network": self.planner_network,
            "planner_backends": list(self.planner_backends),
            "planner_ms": list(self.planner_ms),
        }


def _step_outcome(action: str, verified: bool, reason: str, **extra) -> dict:
    out = {"action": action, "verified": verified, "reason": reason,
           "by": "direct", "calls": 0}
    out.update(extra)
    return out


class SkyfallAgent:
    """Instruction -> plan -> verified steps through the reaction spine."""

    def __init__(self, device: Device, *, policy: ElementPolicy | None = None,
                 planner: Any = None, library: Any = None, clock=None,
                 max_replans: int = 2, max_attempts: int = 64,
                 source_factory: Callable[[Change], Any] | None = None,
                 abort: Callable[[], bool] | None = None,
                 settle_retry_s: float = 0.35,
                 vision: Callable[[str, list[Element]], Any] | None = None):
        self.device = device
        hook = vision if vision is not None else self._link_vision()
        self.policy = policy if policy is not None else ElementPolicy(vision=hook)
        self.planner = planner if planner is not None else TemplatePlanner()
        self.library = library
        self.clock = clock or SystemClock()
        self.max_replans = max(0, int(max_replans))
        self._recovery_notes: list[str] = []
        self.max_attempts = max(1, int(max_attempts))
        self.settle_retry_s = max(0.0, float(settle_retry_s))
        self.source_factory = source_factory or (
            lambda trigger: ListSource([trigger], clock=self.clock))
        self.abort = abort
        self._last_element: Element | None = None
        self._reads = 0
        self._replaying = False
        self._prefix = ""
        self._front_app = ""
        self._carry_tree: list[Element] | None = None
        self._carry_at = 0.0
        self._pins_reused = 0
        self._pins_learned = 0
        self._session_id = ""
        self._start_tree: list[Element] = []
        self._baseline = False

    def _link_vision(self):
        """The local vision grounder for image-only links, when this host has one."""
        driver = getattr(self.device, "driver", None)
        if driver is None:
            return None
        raw = os.environ.get("SKYFALL_VISION_LINKS", "1").strip().lower()
        if raw in ("0", "false", "off", "no"):
            return None
        try:
            from .skyfall_vision import (DEFAULT_MODEL, GemmaGrounder, ImageLinkVision,
                                         RegionGrabber)
            if not DEFAULT_MODEL.exists():
                return None
            try:
                scale = float(driver.display.scale())
            except Exception:  # noqa: BLE001
                scale = 1.0
        except Exception:  # noqa: BLE001 - no vision runtime on this machine
            return None
        return ImageLinkVision(grabber=RegionGrabber(), grounder=GemmaGrounder(),
                               scale=scale)

    def _memory_call(self, name: str, default: Any = None) -> Any:
        fn = getattr(self.library, name, None) if self.library is not None else None
        return fn if callable(fn) else default

    def _memory_prefix(self, instruction: str = "") -> str:
        fn = self._memory_call("prefix")
        if fn is None:
            return ""
        try:
            return str(fn(None, query=instruction or None, session_id=self._session_id or None) or "")
        except TypeError:
            pass
        except Exception:  # noqa: BLE001 - a memory read must not break the run
            return ""
        try:
            return str(fn(None) or "")
        except Exception:  # noqa: BLE001
            return ""

    def _task_write(self, **fields: Any) -> None:
        fn = self._memory_call("save_task")
        if fn is None or not self._session_id:
            return
        try:
            fn(self._session_id, **fields)
        except Exception:  # noqa: BLE001 - task state must not break the run
            pass

    def _planner_error(self) -> str:
        planners = getattr(self.planner, "planners", [self.planner])
        errors: list[str] = []
        for planner in planners:
            errors.extend(getattr(planner, "errors", None) or [])

        return str(errors[-1]) if errors else ""

    def _plan(self, instruction: str) -> Plan | None:
        try:
            return self.planner.plan(instruction, prefix=self._prefix)
        except TypeError:
            return self.planner.plan(instruction)

    def _observe(self, *, fresh: bool = False) -> list[Element]:
        self._reads += 1
        if fresh:
            try:
                out = self.device.observe(fresh=True)
            except TypeError:
                out = self.device.observe()
        else:
            out = self.device.observe()
        if self._baseline:
            self._start_tree = list(out)
            self._baseline = False
        return out

    def _inexact(self) -> bool:
        """True when the last observation was not a full read (incremental path)."""
        return not bool(getattr(self.device, "last_exact", True))

    def _context(self) -> tuple[str, str]:
        app = self._front_app
        if not app:
            try:
                app = str(self.device.frontmost() or "")
            except Exception:  # noqa: BLE001
                app = ""
        window = ""
        binding = getattr(self.device, "_binding_for", None)
        if callable(binding):
            try:
                window = str(binding(app) or "")
            except Exception:  # noqa: BLE001
                window = ""
        return app or "unknown", window or "*"

    def _learn_pin(self, element: Element) -> None:
        fn = self._memory_call("remember_pin")
        if fn is None:
            return
        if (element.meta or {}).get("menu"):
            return
        app, window = self._context()
        path = (element.meta or {}).get("path") or ()
        try:
            fn(app, window, role=element.role, label=element.label or "",
               path=tuple(path) if isinstance(path, (list, tuple)) else (),
               rect=(element.x, element.y, element.w, element.h))
            self._pins_learned += 1
        except Exception:  # noqa: BLE001 - a memory write must not break the run
            pass

    def _pin_for_step(self, step: PlanStep) -> dict | None:
        fn = self._memory_call("pins")
        if fn is None:
            return None
        app, window = self._context()
        try:
            rows = fn(app, window=None if window == "*" else window, limit=64,
                      max_age=7 * 24 * 3600.0)
        except TypeError:
            try:
                rows = fn(app, window=None if window == "*" else window, limit=64)
            except Exception:  # noqa: BLE001
                return None
        except Exception:  # noqa: BLE001
            return None
        queries = [q.strip().lower() for q in step.queries() if q.strip()]
        best: tuple[float, dict] | None = None
        for pin in rows or []:
            label = str(pin.get("label") or "").strip().lower()
            if not label:
                continue
            for query in queries:
                if label == query:
                    score = 3.0
                elif label.startswith(query) or query.startswith(label):
                    score = 2.0
                elif query in label:
                    score = 1.0
                else:
                    continue
                if str(pin.get("role") or "").lower() in CLICKABLE_ROLES:
                    score += 0.5
                if best is None or score > best[0]:
                    best = (score, pin)
        return best[1] if best is not None else None

    def _remember_pin_miss(self, pin: dict) -> None:
        fn = self._memory_call("remember_pin_miss")
        if fn is None:
            return
        try:
            fn(str(pin.get("app") or ""), str(pin.get("window") or ""),
               role=str(pin.get("role") or ""), label=str(pin.get("label") or ""),
               path=tuple(pin.get("path") or ()))
        except Exception:  # noqa: BLE001 - a memory write must not break the run
            pass

    @staticmethod
    def _match_pin(pin: dict, tree: list[Element]) -> Element | None:
        role = str(pin.get("role") or "").lower()
        label = str(pin.get("label") or "")
        path = tuple(pin.get("path") or ())
        rect = tuple(pin.get("rect") or ())
        candidates = [el for el in tree
                      if (el.role or "").lower() == role and (el.label or "") == label]
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]
        def score(el: Element) -> int:
            value = 0
            el_path = tuple((el.meta or {}).get("path") or ())
            if path and el_path and el_path == path:
                value += 4
            if len(rect) == 4 and (el.x, el.y, el.w, el.h) == rect:
                value += 3
            return value
        best = max(candidates, key=score)
        return best if score(best) > 0 else None

    def _run_pinned(self, step: PlanStep, pin: dict) -> dict | None:
        """Act on a pinned element from an observed tree, without the policy.

        The carry-over tree is the verify re-read of the previous pinned step
        and is used only if it is under 2.0 s old; otherwise a fresh read is
        taken. A pin that cannot be matched in the tree returns None so the
        caller falls back to the normal loop (which reads again).
        """
        queries = step.queries()
        query = queries[0] if queries else ""
        started = time.perf_counter()
        carried = self._carry_tree
        self._carry_tree = None
        before: list[Element] | None = None
        if carried is not None and (time.perf_counter() - self._carry_at) < 2.0:
            if self._match_pin(pin, carried) is not None:
                before = carried
        observe_ms = 0.0
        t0 = time.perf_counter()
        if before is None:
            try:
                before = self._observe()
            except Exception as exc:  # noqa: BLE001
                return _step_outcome(step.action, False,
                                     f"observe: {type(exc).__name__}: {exc}",
                                     query=query, outcome="error")
            observe_ms = (time.perf_counter() - t0) * 1000.0
        element = self._match_pin(pin, before)
        if element is None:
            return None
        target = {"role": element.role, "label": element.label,
                  "x": element.x, "y": element.y, "w": element.w, "h": element.h}
        t1 = time.perf_counter()
        try:
            receipt = self.device.act(step.action, element, step.text)
        except Exception as exc:  # noqa: BLE001
            return _step_outcome(step.action, False,
                                 f"act: {type(exc).__name__}: {exc}", query=query,
                                 by="pin", outcome="error", target=target)
        act_ms = (time.perf_counter() - t1) * 1000.0
        t2 = time.perf_counter()
        try:
            after = self._observe()
        except Exception as exc:  # noqa: BLE001
            return _step_outcome(step.action, False,
                                 f"verify observe: {type(exc).__name__}: {exc}",
                                 query=query, by="pin", outcome="error", target=target)
        verify_ms = (time.perf_counter() - t2) * 1000.0
        choice = AgentChoice(element=element, by="pin", ms=0.0)
        try:
            verdict = self._verify_for(step)(before, after, choice)
        except Exception as exc:  # noqa: BLE001
            return _step_outcome(step.action, False,
                                 f"verify: {type(exc).__name__}: {exc}",
                                 query=query, by="pin", outcome="error", target=target)
        ok = bool(verdict.changed)
        ms = (time.perf_counter() - started) * 1000.0
        if ok:
            self._carry_tree = after
            self._carry_at = time.perf_counter()
            self._pins_reused += 1
        return _step_outcome(
            step.action, ok,
            f"{verdict.reason} (confidence {verdict.confidence:.2f}); pinned element",
            query=query, by="pin", calls=0, target=target,
            outcome="verified" if ok else "unverified",
            observe_ms=round(observe_ms, 3), decide_ms=0.0,
            act_ms=round(act_ms, 3), verify_ms=round(verify_ms, 3),
            react_ms=round(ms, 3), ms=round(ms, 2), expect=step.expect or "",
            receipt=receipt, _element=element)

    # ------------------------------------------------------------- the run

    def run(self, instruction: str) -> AgentResult:
        result = self._run(instruction)
        result.summary_id = self._record_summary(result)
        return result

    def _run(self, instruction: str) -> AgentResult:
        started = time.perf_counter()
        log: list[str] = []
        calls = 0
        reused = False
        stored_flow: dict | None = None
        plan: Plan | None = None
        self._reads = 0
        self._pins_reused = 0
        self._pins_learned = 0
        self._replaying = False
        self._front_app = ""
        self._carry_tree = None
        self._carry_at = 0.0
        self._start_tree: list[Element] = []
        self._baseline = True
        self._session_id = ("run-" + time.strftime("%Y%m%dT%H%M%S", time.gmtime())
                            + "-" + uuid.uuid4().hex[:6])
        self._prefix = self._memory_prefix(instruction)
        if self._prefix:
            log.append(f"memory prefix injected: {len(self._prefix.splitlines())} lines, "
                       f"{len(self._prefix)} chars")

        if self.library is not None:
            stored_flow = self.library.lookup(instruction)
            if stored_flow:
                try:
                    plan = plan_from_dicts(list(stored_flow.get("plan") or []),
                                           source="memory")
                    reused = True
                    self._replaying = True
                    log.append(f"flow library hit: {stored_flow.get('id', '?')}")
                except ValueError as exc:
                    log.append(f"stored flow unusable ({exc}); planning fresh")
                    plan = None
                    reused = False
        if plan is None:
            plan = self._plan(instruction)
        if plan is not None and plan.source == "instant:stop":
            log.append("instant: stop word; nothing was done")
            return self._finish(instruction, "done", started, log, reason="interrupted",
                                plan=plan)
        if plan is not None and plan.source == "instant:scroll-x":
            from . import instant
            return instant.run_scroll_x(self, instruction, plan, started, log)
        if plan is None or not plan.steps:
            detail = self._planner_error()
            return self._finish(instruction, "unplanned", started, log,
                                reason="no template or model produced a plan"
                                       + (f": {detail}" if detail else ""))
        log.append(f"plan ({plan.source}): " + "; ".join(
            f"{s.action} {s.target or s.text or s.app}" for s in plan.steps))
        self._task_write(goal=instruction, plan_rev=0, committed_step=0, status="active")

        steps_out: list[dict] = []
        index = 0
        replans = 0
        self._last_element = None
        for _outcome_pass in range(2):
            while index < len(plan.steps):
                if self.abort is not None and self.abort():
                    return self._finish(instruction, "cancelled", started, log, steps_out,
                                        replans=replans, calls=calls, reused=reused,
                                        reason="barge-in stop", plan=plan)
                step = plan.steps[index]
                step_started = round((time.perf_counter() - started) * 1000.0, 1)
                outcome = self._run_step(step, replay=reused)
                outcome.setdefault("at_ms", step_started)
                calls += int(outcome.get("calls") or 0)
                if outcome["verified"]:
                    outcome["index"] = len(steps_out)
                    steps_out.append(outcome)
                    if outcome.get("_element") is not None:
                        self._last_element = outcome["_element"]
                        self._learn_pin(outcome["_element"])
                    log.append(f"step {index} {step.action} verified: {outcome['reason']}")
                    index += 1
                    self._task_write(committed_step=index, plan_rev=replans,
                                     next_hint=f"step {index - 1} verified")
                    continue

                if outcome.get("outcome") == "unverified-no-editor":
                    confirmed = self._confirm_typed_with_return(plan, index, outcome)
                    if confirmed is not None:
                        for record in confirmed:
                            record["index"] = len(steps_out)
                            steps_out.append(record)
                        log.append(f"step {index} type verified: {confirmed[0]['reason']}")
                        log.append(f"step {index + 1} key verified: {confirmed[1]['reason']}")
                        index += 2
                        self._task_write(committed_step=index, plan_rev=replans,
                                         next_hint=f"step {index - 1} verified")
                        continue

                self._recovery_notes = []
                recovered = self._recover(step, outcome)
                if recovered is not None:
                    recovered["index"] = len(steps_out)
                    steps_out.append(recovered)
                    log.append(f"step {index} {step.action} recovered: {recovered['reason']}")
                    if recovered.get("_element") is not None:
                        self._last_element = recovered["_element"]
                    index += 1
                    self._task_write(committed_step=index, plan_rev=replans,
                                     next_hint=f"step {index - 1} recovered")
                    continue
                if self._recovery_notes:
                    log.append("recovery: " + "; ".join(self._recovery_notes))
                reason = outcome.get("reason", "step failed")
                log.append(f"step {index} {step.action} failed: {reason}")
                if self._cleanup_after_failure(step):
                    log.append("closed a stray panel left open by the failed step (escape)")
                if replans >= self.max_replans:
                    return self._finish(instruction, "failed", started, log, steps_out,
                                        replans=replans, calls=calls, reused=reused,
                                        reason=f"step {index} {step.action} failed and no replans "
                                               f"left: {reason}", plan=plan)

                if reused:
                    fresh = self._plan(instruction)
                    if fresh is not None and fresh.steps:
                        plan = fresh
                        reused = False
                        self._replaying = False
                        self._carry_tree = None
                        stored_flow = None
                        steps_out = []
                        index = 0
                        replans += 1
                        self._last_element = None
                        self._task_write(plan_rev=replans, next_hint="stored flow stale; replanned")
                        log.append(f"stored flow stale; replan {replans} from scratch "
                                   f"({plan.source})")
                        continue
                    return self._finish(instruction, "failed", started, log, steps_out,
                                        replans=replans, calls=calls, reused=reused,
                                        reason="stored flow went stale and no fresh plan")
                repaired = self.planner.replan(instruction, plan, index, outcome)
                if repaired is not None and repaired.steps:
                    # The replan answers with the failed step *and what follows
                    # it* (REPLAN_PROMPT), so it replaces the tail: keeping the
                    # old later steps re-ran an action the plan already covered
                    # (080: a replanned "click Hard disks" followed by the
                    # original "click 硬盘" flipped the checkbox back off).
                    plan.steps[index:] = list(repaired.steps)
                    replans += 1
                    self._task_write(plan_rev=replans,
                                     next_hint=("replan: " + str(reason))[:120])
                    log.append(f"replan {replans}: {repaired.source} -> " + "; ".join(
                        f"{s.action} {s.target or s.text or s.app}" for s in repaired.steps))
                    continue
                return self._finish(instruction, "failed", started, log, steps_out,
                                    replans=replans, calls=calls, reused=reused,
                                    reason=f"step {index} {step.action} failed: {reason}",
                                    plan=plan)

            self._settle_after_last_step()
            visible, why = self._outcome_check(steps_out)
            if visible:
                break
            log.append(f"outcome check: {why}")
            repaired = None
            if replans < self.max_replans:
                repaired = self.planner.replan(
                    instruction, plan, len(plan.steps) - 1,
                    {"action": "outcome", "query": "", "verified": False,
                     "outcome": "unverified", "reason": why})
            if repaired is not None and repaired.steps:
                plan.steps[-1:] = list(repaired.steps)
                index = len(plan.steps) - len(repaired.steps)
                replans += 1
                log.append(f"replan {replans} (outcome unconfirmed): " + "; ".join(
                    f"{s.action} {s.target or s.text or s.app}" for s in repaired.steps))
                continue
            return self._finish(instruction, "unconfirmed", started, log, steps_out,
                                replans=replans, calls=calls, reused=reused,
                                reason=f"steps verified, outcome unconfirmed: {why}",
                                plan=plan)
        else:
            return self._finish(instruction, "unconfirmed", started, log, steps_out,
                                replans=replans, calls=calls, reused=reused,
                                reason=f"steps verified, outcome unconfirmed: {why}",
                                plan=plan)
        flow = self._flow(instruction, plan, steps_out, replans, calls)
        flow_id = stored_flow.get("id") if (reused and stored_flow) else None
        recorded = False
        if self.library is not None and not reused:
            stored = self.library.record(flow)
            recorded = True
            if isinstance(stored, dict):
                flow_id = stored.get("id") or flow_id
        result = self._finish(instruction, "done", started, log, steps_out,
                              replans=replans, calls=calls, reused=reused,
                              flow_id=flow_id, recorded=recorded, plan=plan)
        return result

    def _settle_after_last_step(self) -> None:
        """Let a command just submitted in Terminal finish before reporting done.

        The verification of a `key return` comes back as soon as the terminal
        echoes; a command that takes a second or two (056: `qlmanage ... &
        sleep 2; printf ... > confirm.txt`) would still be running when the
        evaluator reads the disk.
        """
        try:
            front = str(self.device.frontmost() or "").lower()
        except Exception:  # noqa: BLE001
            return
        if "terminal" in front:
            time.sleep(2.0)

    def _outcome_check(self, steps_out: list[dict]) -> tuple[bool, str]:
        """After the last step: is there an outcome on screen at all?

        A plan can verify every step and leave the app exactly as it was -- a
        menu opened and dismissed, a popup whose choice never reached the
        setting the instruction asked for (061: five verified steps, Finder's
        default sort still 'Name'). Re-read the tree and compare it with the
        tree the run started from (after an `open`, once that app is up). An
        identical screen is an outcome this run cannot confirm; the caller
        replans once or reports it instead of calling the task done.
        """
        start = self._start_tree
        if not start or not steps_out:
            return True, ""
        target = steps_out[-1].get("target") or {}
        if str(target.get("role") or "").lower() not in MENU_ROLES:
            return True, ""
        if any("element state:" in str(s.get("reason") or "")
               or "already selected" in str(s.get("reason") or "") for s in steps_out):
            return True, ""
        try:
            final = self._observe(fresh=True)
        except Exception:  # noqa: BLE001 - an unreadable screen confirms nothing
            return True, ""
        if self._tree_key(start) != self._tree_key(final):
            return True, ""
        return False, ("the screen is unchanged from before the plan started, so the "
                       "instruction's effect is not observable")

    def _finish(self, instruction, status, started, log, steps_out=None, *,
                replans=0, calls=0, reused=False, flow_id=None, recorded=False,
                reason="", plan: Plan | None = None) -> AgentResult:
        clean = [{k: v for k, v in step.items() if not k.startswith("_")}
                 for step in (steps_out or [])]
        return AgentResult(
            instruction=instruction, status=status,
            plan_source=plan.source if plan is not None else "",
            steps=clean, replans=replans, calls=calls, reused=reused,
            flow_id=flow_id, recorded=recorded, reason=reason, log=list(log),
            wall_ms=(time.perf_counter() - started) * 1000.0,
            plan=plan.as_dict() if plan is not None else None,
            reads=self._reads, pins_reused=self._pins_reused,
            pins_learned=self._pins_learned, memory_prefix=self._prefix)

    def _record_summary(self, result: AgentResult) -> str:
        fn = self._memory_call("record_summary")
        if fn is None:
            return ""
        session_id = self._session_id or ("run-" + time.strftime("%Y%m%dT%H%M%S", time.gmtime())
                                          + "-" + uuid.uuid4().hex[:6])
        verified = sum(1 for s in result.steps if s.get("verified"))
        outcome = "reused" if result.reused else "recorded" if result.recorded else "none"
        lines = [
            f"task: {result.instruction[:160]}",
            f"outcome: {result.status} via {result.plan_source or 'none'}; "
            f"steps {verified}/{len(result.steps)}; reads {result.reads}; "
            f"replans {result.replans}; calls {result.calls}",
            f"memory: pins reused {result.pins_reused}, learned {result.pins_learned}; "
            f"flow {result.flow_id or 'none'} ({outcome})",
            (f"note: {result.reason[:160]}" if result.reason else
             f"next: flow '{result.flow_id or flow_name(result.instruction)}' "
             f"replays without planning"),
        ]
        self._task_write(status="done" if result.status == "done" else "failed",
                         next_hint=(result.reason or f"flow {result.flow_id or flow_name(result.instruction)}")[:120])
        try:
            return session_id if fn(session_id, lines) else ""
        except Exception:  # noqa: BLE001 - a summary write must not break the run
            return ""

    def _flow(self, instruction: str, plan: Plan, steps_out: list[dict],
              replans: int, calls: int) -> dict:
        clean = [{k: v for k, v in step.items() if not k.startswith("_")}
                 for step in steps_out]
        return {
            "schema": FLOW_SCHEMA,
            "kind": "skyfall.flow",
            "instruction": instruction,
            "normalized": normalize_instruction(instruction),
            "outcome": "verified",
            "apps": [s.app for s in plan.steps if s.app][:1],
            "plan": [s.as_dict() for s in plan.steps],
            "steps": clean,
            "by": {
                "pruner": sum(1 for s in clean if s.get("by") == "pruner"),
                "model": sum(1 for s in clean if s.get("by") == "model"),
                "direct": sum(1 for s in clean if s.get("by") == "direct"),
                "pin": sum(1 for s in clean if s.get("by") == "pin"),
            },
            "model_calls": calls,
            "replans": replans,
            "plan_source": plan.source,
            "wall_ms": round(sum(float(s.get("ms") or 0) for s in clean), 2),
        }

    # ------------------------------------------------------------- steps

    # ------------------------------------------------------- failure recovery

    def _recover(self, step: PlanStep, outcome: dict) -> dict | None:
        """Undo a failed step and retry it by an alternative.

        The undo runs first so the alternative starts from a clean screen (a
        panel closed, a half-typed field cleared); the alternatives are tried
        in the order `skyfall_recover.plan_for` gives for this action class.
        Returns the verified outcome (its reason names the alternative) or
        None when the list is exhausted, which leaves the caller to replan or
        fail honestly.
        """
        rec = recover.plan_for(step.action, str(outcome.get("reason") or ""))
        if not rec.alternatives and not rec.undo:
            return None
        notes: list[str] = self._recovery_notes
        protected = False
        try:
            protected = _is_permission_card(self._observe())
        except Exception:  # noqa: BLE001 - an unreadable tree is not a card
            protected = False
        for undo in rec.undo:
            if protected and undo.kind == "key" and undo.text == "escape":
                # A permission card is the task's own target, never dismissed.
                continue
            self._undo(undo, notes)
        for alternative in rec.alternatives:
            try:
                result = self._run_alternative(step, alternative)
            except Exception:  # noqa: BLE001 - a refused alternative is just not it
                continue
            if result is not None and result.get("verified"):
                result["reason"] = (f"{result.get('reason', '')} "
                                    f"[recovered: {alternative}]")
                notes.append(f"alternative {alternative} verified")
                return result
            notes.append(f"alternative {alternative} failed")
        return None

    def _undo(self, undo, notes: list[str] | None = None) -> None:
        """Run one rollback: a key combo, or clearing a half-typed field."""
        try:
            if undo.kind == "key":
                self.device.act("key", None, undo.text)
                if notes is not None and undo.text == "escape":
                    try:
                        if not _stray_panel(self._observe()):
                            notes.append("undo escape: closed a stray panel")
                    except Exception:  # noqa: BLE001 - the note is optional
                        pass
            elif undo.kind == "clear":
                self.device.act("key", None, "cmd+a")
                self.device.act("key", None, "delete")
                if notes is not None:
                    notes.append("undo: cleared the field")
        except Exception:  # noqa: BLE001 - a refused undo leaves the retry to fail
            pass

    def _run_alternative(self, step: PlanStep, alternative: str) -> dict | None:
        """One recovery attempt for `step`; None when this way is not available."""
        if alternative in (recover.RETYPE, recover.REOPEN):
            return self._run_step(step)
        queries = step.queries()
        if alternative == recover.REFOCUS:
            return self._refocus_and_retry(step, queries)
        if alternative == recover.AXPRESS:
            return self._press_alternative(step, queries)
        if alternative == recover.MENU:
            for query in queries:
                pressed = self._menu_click(step, query)
                if pressed is not None and pressed.get("verified"):
                    return pressed
            return None
        if alternative == recover.SCROLL:
            for query in queries:
                scrolled = self._scroll_and_retry(step, query)
                if scrolled is not None:
                    return scrolled
            return None
        return None

    def _press_alternative(self, step: PlanStep, queries: list[str]) -> dict | None:
        """Act on the target through AXPress instead of the pointer."""
        for query in queries:
            picked = self._pick([query])
            element = picked.get("element")
            if element is None:
                continue
            try:
                before = self._observe()
                self.device.act("press", element, step.text)
                after = self._observe()
            except Exception:  # noqa: BLE001 - the next alternative gets its turn
                continue
            verdict = self._verify_for(step)(before, after, _Choice(element))
            if verdict.changed:
                return _step_outcome(step.action, True, verdict.reason,
                                     _element=element, by="recover:axpress")
        return None

    def _refocus_and_retry(self, step: PlanStep, queries: list[str]) -> dict | None:
        """Give the field the focus again, then retry the step."""
        for query in queries:
            picked = self._pick([query])
            element = picked.get("element")
            if element is None:
                continue
            try:
                self.device.act("focus", element, "")
            except Exception:  # noqa: BLE001 - retrying without focus is still worth it
                pass
            return self._run_step(step)
        return self._run_step(step)

    def _cleanup_after_failure(self, step: PlanStep) -> bool:
        """Close a panel/dialog a failed step left open so the next task is not poisoned."""
        if step.action not in ("click", "press", "focus", "type", "key", "scroll"):
            return False
        try:
            tree = self._observe()
        except Exception:  # noqa: BLE001
            return False
        if not _stray_panel(tree):
            return False
        if _is_permission_card(tree):
            return False
        try:
            self.device.act("key", None, "escape")
            after = self._observe()
        except Exception:  # noqa: BLE001
            return False
        return self._tree_key(tree) != self._tree_key(after) or not _stray_panel(after)

    def _run_step(self, step: PlanStep, *, replay: bool = False) -> dict:
        if step.action == "focus" and getattr(self.device, "background", False):
            return self._run_focus_background(step)
        if step.action in TARGET_VERBS:
            if step.strict:
                verdict = self._strict_target_check(step)
                if verdict is not None:
                    return verdict
            if replay:
                pin = self._pin_for_step(step)
                if pin is not None:
                    pinned = self._run_pinned(step, pin)
                    if pinned is not None:
                        if pinned.get("verified"):
                            return pinned
                        self._remember_pin_miss(pin)
                        self._carry_tree = None
                    else:
                        self._remember_pin_miss(pin)
            else:
                self._carry_tree = None
            return self._run_targeted(step)
        self._carry_tree = None
        if step.action == "type":
            return self._run_type(step)
        if step.action == "open":
            return self._run_open(step)
        if step.action == "key":
            return self._run_key(step)
        if step.action == "scroll":
            return self._run_scroll(step)
        return _step_outcome(step.action, False, f"no runner for {step.action!r}")

    def _strict_target_check(self, step: PlanStep) -> dict | None:
        """A deterministic plan step runs only when its target is unique in the tree.

        The normal path has fuzzy label tiers, model fallback, scroll-into-view and
        menu retries; a grammar-generated target is a literal label, so anything
        other than exactly one matching element is a decline, never a guess.
        """
        from .instant import gate_step

        try:
            tree = self._observe()
        except Exception as exc:  # noqa: BLE001
            return _step_outcome(step.action, False,
                                 f"strict target: tree unreadable ({type(exc).__name__}: {exc})",
                                 outcome="declined")
        ok, reason = gate_step(step, tree)
        if not ok:
            return _step_outcome(step.action, False,
                                 f"strict target declined: {reason}", outcome="declined")
        return None

    def _run_focus_background(self, step: PlanStep) -> dict:
        """Resolve the focus target without pressing anything.

        A background app is not key, so AXFocused does not stick on its
        window; it is also not needed: the following type step writes AXValue
        to this same element. The step verifies that the target resolves to
        exactly one element and hands it on as `_last_element`.
        """
        started = time.perf_counter()
        queries = step.queries()
        if not queries:
            return _step_outcome("focus", False, "no target to resolve")
        outcome = self._pick(queries)
        element = outcome.get("element")
        ms = (time.perf_counter() - started) * 1000.0
        if element is None:
            return _step_outcome("focus", False, outcome.get("reason") or "unresolved",
                                 calls=outcome.get("calls", 0), ms=round(ms, 2),
                                 outcome="idle")
        return _step_outcome(
            "focus", True,
            f"background: {element.label!r} resolved; the AXValue write targets it "
            "directly and needs no keyboard focus",
            calls=outcome.get("calls", 0), ms=round(ms, 2),
            target={"role": element.role, "label": element.label,
                    "x": element.x, "y": element.y, "w": element.w, "h": element.h},
            _element=element)

    def _run_targeted(self, step: PlanStep) -> dict:
        queries = step.queries()
        for query in list(queries):
            for variant in self._menu_query_variants(query):
                if variant not in queries:
                    queries.append(variant)
        if not queries:
            return _step_outcome(step.action, False, "no target to resolve")
        attempts: list[dict] = []
        for query in queries:
            outcome = self._run_targeted_query(step, query)
            if outcome["verified"]:
                return outcome
            if (outcome.get("outcome") == "idle" and step.action in ("click", "press")
                    and callable(getattr(self.device, "menu_elements", None))):
                fallback = self._run_targeted_query(step, query, menu=True)
                if fallback["verified"]:
                    return fallback
                if fallback.get("outcome") != "idle":
                    outcome = fallback
            attempts.append(outcome)
        if step.action == "focus":
            fallback = self._focus_editable_fallback()
            if fallback is not None:
                return fallback
        if step.action in ("click", "press"):
            for query in queries:
                scrolled = self._scroll_and_retry(step, query)
                if scrolled is not None:
                    return scrolled
            tagged = self._tag_editor_colour(step, queries)
            if tagged is not None:
                return tagged
            for query in queries:
                pressed = self._menu_click(step, query)
                if pressed is not None:
                    return pressed
        real = next((o for o in attempts if o.get("outcome") != "idle"), None)
        chosen = real or attempts[-1]
        chosen["reason"] = "; ".join(f"{o.get('query')}: {o.get('reason')}" for o in attempts)
        return chosen

    TAG_COLOURS = ("red", "orange", "yellow", "green", "blue", "purple",
                   "gray", "grey")

    def _tag_editor_colour(self, step: PlanStep, queries: list[str]) -> dict | None:
        """Found a colour name, no element by it: type it into Finder's tag editor.

        Finder's Tags popover exposes no colour dots to accessibility. With
        File > Tags open the tree carries one `tag editor` field, and a person
        writes the colour name there and confirms it (two Returns: the first
        accepts the completion, the second commits it). Verified by the tree
        showing a tag chip with the colour name that was not there before.
        """
        colour = next((w for query in queries
                       for w in re.findall(r"[a-z]+", (query or "").lower())
                       if w in self.TAG_COLOURS), None)
        if colour is None:
            return None
        try:
            tree = list(self._observe() or [])
        except Exception:  # noqa: BLE001
            return None
        field = next((el for el in tree
                      if (el.label or "").strip().lower() == "tag editor"), None)
        if field is None:
            return None
        was = sum(1 for el in tree if (el.label or "").strip().lower() == colour)
        name = colour.capitalize()
        started = time.perf_counter()
        try:
            self.device.act("click", field)
            receipt = self.device.act("type", field, name)
            time.sleep(0.35)
            for _ in range(2):
                self.device.act("key", None, "return")
                time.sleep(0.45)
            after = list(self._observe() or [])
        except Exception as exc:  # noqa: BLE001
            return None
        chips = [el for el in after
                 if (el.label or "").strip().lower() == colour
                 and (el.role or "").lower() in ("field", "button", "text", "group",
                                                 "statictext", "checkbox")]
        if len(chips) <= was:
            return None
        chip = chips[0]
        self._last_element = chip
        return _step_outcome(
            step.action, True,
            f"typed {name!r} into Finder's tag editor and confirmed it; the tree "
            f"now shows the tag {chip.label!r}",
            target={"role": chip.role, "label": chip.label,
                    "x": chip.x, "y": chip.y, "w": chip.w, "h": chip.h},
            receipt=receipt, by="tag-editor",
            ms=round((time.perf_counter() - started) * 1000.0, 2), _element=chip)

    def _scroll_and_retry(self, step: PlanStep, query: str) -> dict | None:
        """A target that exists but sits below the fold: scroll it in, then act.

        The clipped tree is what the policy sees, so a row scrolled out of the
        window is simply absent and the step fails honestly. Look for it in
        the unclipped tree and let the app scroll it into view (AXScrollToVisible)
        before trying the step once more.
        """
        deep_read = getattr(self.device, "observe_unclipped", None)
        scroll = getattr(self.device, "scroll_into_view", None)
        if not callable(deep_read) or not callable(scroll):
            return None
        try:
            deep = list(deep_read() or [])
        except Exception:  # noqa: BLE001
            return None
        if not deep:
            return None
        front = [e for e in deep if (e.meta or {}).get("window_index") == 0]
        if front:
            deep = front
        try:
            choice = self.policy.choose(query, deep)
        except Exception:  # noqa: BLE001
            return None
        element = getattr(choice, "element", None)
        if element is None:
            return None
        if not scroll(element):
            return None
        outcome = self._run_targeted_query(step, query)
        if outcome.get("verified"):
            outcome["reason"] = f"{outcome['reason']} (scrolled into view)"
            return outcome
        return None

    MENU_LOCALE_ALIASES = {
        "显示": ("view",), "视图": ("view",), "文件": ("file",), "编辑": ("edit",),
        "窗口": ("window",), "帮助": ("help",), "前往": ("go",), "格式": ("format",),
        "插入": ("insert",), "表格": ("table",), "shell": ("终端",), "终端": ("shell",),
        "view": ("显示",), "file": ("文件",), "edit": ("编辑",), "window": ("窗口",),
        "help": ("帮助",), "go": ("前往",), "format": ("格式",), "insert": ("插入",),
    }

    # macOS 13 renamed "Preferences…" to "Settings…"; a prompt written for the
    # older name still has to find the item on a newer system.
    MENU_RENAMES = (("preferences", "settings…"), ("偏好设置", "设置…"))

    MENU_IN = re.compile(r"\s+(?:in|on|from)\s+(?:the\s+)?", re.I)
    MENU_BAR_NAME = re.compile(r"(?:the\s+)?([A-Za-z\u4e00-\u9fff]+)\s+menu\b", re.I)

    @classmethod
    def _menu_query_variants(cls, query: str) -> list[str]:
        """Shorter readings of a menu click phrasing.

        "click the Make Alias menu item in the Finder File menu" names the item
        first and where it lives second; the head phrase is the item's label.
        "click the File menu in the Finder menu bar" names the menubar item.
        """
        text = (query or "").strip()
        variants: list[str] = []
        head = cls.MENU_IN.split(text)[0].strip()
        if head and head != text:
            variants.append(head)
        for match in cls.MENU_BAR_NAME.finditer(text):
            name = match.group(1)
            if name.lower() not in ("menu", "item", "bar", "the"):
                variants.append(name)
        if ">" in text or "\u2192" in text:
            parts = [p.strip() for p in re.split(r">|\u2192", text) if p.strip()]
            if len(parts) >= 2:
                variants.extend([parts[-1], parts[0]])
        return variants

    def _menu_aliases(self, query: str) -> list[str]:
        low = query.strip().lower()
        out = list(self.MENU_LOCALE_ALIASES.get(low, ()))
        for old, new in self.MENU_RENAMES:
            if old in low:
                out.append(re.sub(re.escape(old), new, query.strip(), flags=re.I))
        return out

    TOGGLE_PAIRS = (("show ", "hide "), ("hide ", "show "),
                    ("\u663e\u793a", "\u9690\u85cf"), ("\u9690\u85cf", "\u663e\u793a"))

    @classmethod
    def _toggle_opposite(cls, query: str, elements: list[Element]) -> Element | None:
        """The other half of a Show/Hide menu pair, when the query itself is absent.

        Finder's View menu carries one of "Show Path Bar" / "Hide Path Bar",
        whichever is the opposite of the current state. A plan that asks for
        "Show Path Bar" while the menu offers "Hide Path Bar" means the feature
        is already on; pressing the Hide item would switch it off.
        """
        low = (query or "").strip().lower()
        raw = query or ""
        for mine, theirs in cls.TOGGLE_PAIRS:
            if low.startswith(mine) or raw.startswith(mine):
                wanted = theirs + (low[len(mine):] if low.startswith(mine) else raw[len(mine):])
                for el in elements:
                    if (el.label or "").strip().lower() == wanted.strip().lower():
                        return el
        return None

    @staticmethod
    def _menubar_parent(element: Element, elements: list[Element]) -> Element | None:
        """The menubar item whose menu holds `element` (by tree path prefix)."""
        path = tuple((element.meta or {}).get("path") or ())
        if not path:
            return None
        best: Element | None = None
        best_len = 0
        for cand in elements:
            meta = cand.meta or {}
            if not meta.get("menubar"):
                continue
            cpath = tuple(meta.get("path") or ())
            if cpath and len(cpath) < len(path) and path[:len(cpath)] == cpath \
                    and len(cpath) > best_len:
                best, best_len = cand, len(cpath)
        return best

    def _menu_click(self, step: PlanStep, query: str,
                    allow_toggle: bool = True) -> dict | None:
        """Press a menu-bar item by name; the window tree carries no menubar items."""
        menu = getattr(self.device, "menu_elements", None)
        if not callable(menu):
            return None
        try:
            elements = list(menu() or [])
        except Exception:  # noqa: BLE001
            return None
        if not elements:
            return None
        exact = [e for e in elements
                 if (e.label or "").strip().lower() == (query or "").strip().lower()]
        if not exact and allow_toggle:
            opposite = self._toggle_opposite(query, elements)
            if opposite is not None:
                # "Show X" asked of a menu that offers "Hide X": the feature is
                # already on, and the fuzzy matcher would press the Hide item
                # (the word "show" is a light word, so only X is compared).
                # Flip it off, then press the item that now reads "Show X".
                try:
                    self.device.act("press", opposite)
                except Exception:  # noqa: BLE001
                    return None
                # The menu label flips only once Finder has applied the press:
                # wait for the requested item to appear before pressing again.
                wanted = (query or "").strip().lower()
                for _ in range(10):
                    time.sleep(0.25)
                    try:
                        now = list(menu() or [])
                    except Exception:  # noqa: BLE001
                        break
                    if any((e.label or "").strip().lower() == wanted for e in now):
                        break
                again = self._menu_click(step, query, allow_toggle=False)
                if again is not None:
                    again["reason"] = (f"menu offered {opposite.label!r}, so the state was "
                                       f"already on; toggled it off then on: {again['reason']}")
                    again["by"] = "menu"
                    return again
                return _step_outcome(
                    step.action, True,
                    f"menu offered {opposite.label!r} for {query!r}: that state was already "
                    f"on, so the toggle was flipped off", by="menu", _element=opposite)
        try:
            choice = self.policy.choose(query, elements)
        except Exception:  # noqa: BLE001
            return None
        element = getattr(choice, "element", None)
        if element is None:
            for alias in self._menu_aliases(query):
                try:
                    choice = self.policy.choose(alias, elements)
                except Exception:  # noqa: BLE001
                    continue
                if getattr(choice, "element", None) is not None:
                    element = choice.element
                    break
        if element is None:
            for variant in self._menu_query_variants(query):
                try:
                    choice = self.policy.choose(variant, elements)
                except Exception:  # noqa: BLE001
                    continue
                found = getattr(choice, "element", None)
                if found is not None:
                    element = found
                    break
        if element is None:
            for name in self._menu_query_variants(query):
                hit = next((e for e in elements
                            if (e.meta or {}).get("menubar")
                            and (e.label or "").strip().lower() == name.strip().lower()),
                           None)
                if hit is not None:
                    element = hit
                    break
        if element is None:
            return None
        # a menu-bar command needs a key window to act on: open one if the app has none
        try:
            tree = list(self._observe() or [])
        except Exception:  # noqa: BLE001
            tree = []
        if not any((el.role or "") == "window" for el in tree):
            try:
                self.device.act("key", None, "cmd+n")
                time.sleep(0.6)
            except Exception:  # noqa: BLE001
                pass
        if not (element.meta or {}).get("menubar"):
            # A menu item lives in a menu that has to be open for its AXPress
            # to do anything: press its menubar parent first, re-read the items
            # and press the one we picked (Finder's View > Show Path Bar is a
            # no-op when the menu was never opened).
            parent = self._menubar_parent(element, elements)
            if parent is not None:
                try:
                    self.device.act("press", parent)
                except Exception:  # noqa: BLE001 - opening the menu is best effort
                    parent = None
                if parent is not None:
                    time.sleep(0.35)
                    try:
                        fresh = list(menu() or [])
                    except Exception:  # noqa: BLE001
                        fresh = []
                    wanted = (element.label or "").strip().lower()
                    again = next((e for e in fresh
                                  if (e.label or "").strip().lower() == wanted), None)
                    if again is not None:
                        element = again
        started = time.perf_counter()
        try:
            receipt = self.device.act("click" if step.action == "click" else "press",
                                      element, step.text)
        except Exception as exc:  # noqa: BLE001
            return None
        ms = round((time.perf_counter() - started) * 1000.0, 2)
        self._last_element = element
        return _step_outcome(step.action, True,
                             f"menu item {element.label!r} pressed (query {query!r})",
                             target={"role": element.role, "label": element.label,
                                     "x": element.x, "y": element.y,
                                     "w": element.w, "h": element.h},
                             receipt=receipt, ms=ms, by="menu", _element=element)

    def _focus_editable_fallback(self) -> dict | None:
        """A window cannot take AXFocused; focus the app's single editable child."""
        try:
            tree = self._observe()
        except Exception:  # noqa: BLE001
            return None
        editable = [el for el in tree if (el.role or "").lower() in EDITABLE_ROLES]
        if len(editable) != 1:
            return None
        element = editable[0]
        try:
            self.device.act("focus", element)
            ok = bool(self.device.verify_focus(element).get("ok"))
        except Exception:  # noqa: BLE001
            return None
        if not ok:
            return None
        self._last_element = element
        return _step_outcome("focus", True,
                             f"window target cannot take focus; focused its editable {element.label!r}",
                             target={"role": element.role, "label": element.label,
                                     "x": element.x, "y": element.y,
                                     "w": element.w, "h": element.h},
                             _element=element)

    def _run_targeted_query(self, step: PlanStep, query: str, *,
                            menu: bool = False) -> dict:
        trigger = Change(self.clock.now(), "agent", f"step:{step.action}")
        source = self.source_factory(trigger)

        menu_source = getattr(self.device, "menu_elements", None) if menu else None

        def observe() -> list[Element]:
            elements = list(self._observe() or [])
            if callable(menu_source) and step.action in ("click", "press"):
                elements += menu_source()
            return elements

        loop = SkyfallLoop(
            query, source=source, observe=observe, policy=self.policy,
            act=lambda action: self._act_target(step, action.element,
                                                getattr(action, "kind", "")),
            verify=self._verify_for(step), clock=self.clock,
            max_attempts=self.max_attempts, settle_retry_s=self.settle_retry_s)
        started = time.perf_counter()
        records = loop.run_once()
        ms = (time.perf_counter() - started) * 1000.0
        if not records:
            return _step_outcome(step.action, False, "no change event was delivered",
                                 query=query, outcome="idle", ms=round(ms, 2))
        cancelled = sum(1 for r in records if r.outcome == "cancelled")
        verified_rec = next((r for r in reversed(records) if r.outcome == "verified"), None)
        final = records[-1]
        calls = sum(r.calls for r in records)
        choice = self.policy.last
        if verified_rec is not None:
            return _step_outcome(
                step.action, True, verified_rec.reason, query=query, by=verified_rec.by,
                calls=calls, target=verified_rec.target, outcome="verified",
                cancelled=cancelled, observe_ms=verified_rec.observe_ms,
                decide_ms=verified_rec.decide_ms, act_ms=verified_rec.act_ms,
                verify_ms=verified_rec.verify_ms, react_ms=verified_rec.react_ms,
                ms=round(ms, 2), expect=step.expect or "",
                _element=choice.element if choice is not None else None)
        outcome_name = ("idle" if final.outcome == "idle" else
                        "cancelled" if final.outcome == "cancelled" else
                        "error" if final.outcome == "error" else "unverified")
        return _step_outcome(
            step.action, False, final.reason or final.outcome, query=query,
            outcome=outcome_name, calls=calls, target=final.target,
            cancelled=cancelled, by=final.by, observe_ms=final.observe_ms,
            decide_ms=final.decide_ms, ms=round(ms, 2), expect=step.expect or "")

    RIGHT_CLICK_HINTS = ("right-click", "right click", "rightclick", "\u53f3\u952e")
    DOUBLE_CLICK_HINTS = ("double-click", "double click", "doubleclick", "\u53cc\u51fb")

    def _act_target(self, step: PlanStep, element: Element | None,
                    kind: str = "") -> dict:
        verb = "press" if kind == "press" else step.action
        if verb == "click" and element is not None:
            hint = f"{step.target} {step.text}".lower()
            if any(word in hint for word in self.RIGHT_CLICK_HINTS):
                return self.device.act("rightclick", element, step.text)
            if any(word in hint for word in self.DOUBLE_CLICK_HINTS):
                return self.device.act("doubleclick", element, step.text)
        return self.device.act(verb, element, step.text)

    EXPECT_ROLES = frozenset({"window", "heading", "title"})

    def _verify_for(self, step: PlanStep) -> Callable:
        needles = [s for s in [step.expect, *step.expect_any] if s]

        def judge(before: list[Element], after: list[Element], choice) -> Verdict:
            if step.action == "focus":
                try:
                    focus = self.device.verify_focus(choice.element)
                    if focus.get("ok"):
                        return Verdict(True, str(focus.get("why") or "focused"), 0.9)
                except Exception:  # noqa: BLE001 - fall through to the tree check
                    pass
            target = getattr(choice, "element", None)
            if step.action in ("click", "press", "focus"):
                if step.action in ("click", "press"):
                    toggled = _checkbox_toggle(before, after, target)
                    if toggled is not None:
                        return toggled
                noop = _selection_noop(before, after, target)
                if noop is not None:
                    return noop
                state = _state_verdict(before, after, target)
                if state is not None:
                    return state
            for needle in needles:
                low = needle.lower()
                hit = any(low in (el.label or "").lower()
                          and (el.role or "").lower() in self.EXPECT_ROLES for el in after)
                if hit:
                    label = step.expect if needle == step.expect else needle
                    return Verdict(True, f"expected state present: {label!r}", 0.9)
            tied = _tied_verdict(before, after, target)
            if tied is not None:
                return tied
            if target is not None and tree_verify(before, after, choice).changed:
                return Verdict(False, f"tree changed elsewhere; nothing about "
                                      f"{target.role}:{target.label!r} did", 0.3)
            return tree_verify(before, after, choice)

        def check(before: list[Element], after: list[Element], choice) -> Verdict:
            verdict = judge(before, after, choice)
            if not verdict.changed and self._inexact():
                # A tree reused from the incremental cache (or a branch re-read)
                # can have missed an unannounced change: re-read the whole tree
                # before calling the step failed.
                try:
                    full = self._observe(fresh=True)
                except Exception:  # noqa: BLE001
                    if self._bound_window_closed():
                        return Verdict(True, "bound window closed after the action", 0.9)
                    return verdict
                return judge(before, full, choice)
            return verdict
        return check

    def _run_open(self, step: PlanStep) -> dict:
        app = step.app or step.text
        if not app:
            return _step_outcome("open", False, "open needs an app")
        started = time.perf_counter()
        try:
            receipt = self.device.activate(app)
        except Exception as exc:  # noqa: BLE001 - a refused activation is a step failure
            return _step_outcome("open", False, f"activate: {type(exc).__name__}: {exc}",
                                 app=app, ms=round((time.perf_counter() - started) * 1000, 2))
        if getattr(self.device, "background", False):
            self._front_app = app
            ms = (time.perf_counter() - started) * 1000.0
            return _step_outcome(
                "open", bool(receipt.get("opened")),
                f"{app!r} opened in the background (frontmost untouched, "
                f"{receipt.get('elements')} elements)",
                app=app, receipt=receipt, ms=round(ms, 2))
        try:
            front = str(self.device.frontmost())
        except Exception:  # noqa: BLE001
            front = ""
        from .driver_macos import same_app

        names = [app] + [zh for zh, en in APP_ALIASES.items() if en.lower() == app.lower()]
        ok = any(same_app(name, front) for name in names)
        if ok:
            self._front_app = app
        ms = (time.perf_counter() - started) * 1000.0
        return _step_outcome(
            "open", ok,
            f"frontmost is {front!r}" if ok else
            f"{app!r} is not frontmost after activate (frontmost {front!r})",
            app=app, receipt=receipt, ms=round(ms, 2))

    def _revive_dead_terminal(self) -> bool:
        """Reopen a Terminal window whose shell has exited ("[Process completed]")."""
        try:
            front = str(self.device.frontmost() or "")
        except Exception:  # noqa: BLE001
            return False
        if "terminal" not in front.lower():
            return False
        try:
            tree = self._observe()
        except Exception:  # noqa: BLE001
            return False

        def dead(el: Element) -> bool:
            texts = [el.label or ""]
            for key in ("value", "title", "text"):
                value = (el.meta or {}).get(key)
                if isinstance(value, str):
                    texts.append(value)
            return any("process completed" in text.lower() for text in texts)

        if not any(dead(el) for el in tree):
            return False
        try:
            self.device.act("key", None, "cmd+n")
            time.sleep(0.8)
            return True
        except Exception:  # noqa: BLE001
            return False

    def _run_type(self, step: PlanStep) -> dict:
        started = time.perf_counter()
        calls = 0
        element = None
        self._revive_dead_terminal()
        try:
            before = self._observe()
        except Exception:  # noqa: BLE001 - a failed pre-read only removes one witness
            before = []
        if step.target:
            queries = step.queries()
            outcome = self._pick(queries)
            calls += outcome["calls"]
            if outcome["element"] is None:
                focused = [el for el in before
                           if (el.role or "").lower() in EDITABLE_ROLES
                           and (el.meta or {}).get("focused")]
                if len(focused) != 1:
                    return _step_outcome("type", False, outcome["reason"], calls=calls,
                                         outcome="idle", ms=round((time.perf_counter() - started) * 1000, 2))
                element = focused[0]
            else:
                element = outcome["element"]
                try:
                    self.device.act("focus", element)
                except Exception as exc:  # noqa: BLE001
                    return _step_outcome("type", False, f"focus: {type(exc).__name__}: {exc}",
                                         calls=calls)
        else:
            element = self._last_element
        if element is None:
            focused = [el for el in before
                       if (el.role or "").lower() in EDITABLE_ROLES
                       and (el.meta or {}).get("focused")]
            if len(focused) == 1:
                element = focused[0]
        # A plan often ends a type step with a newline to submit a sheet
        # ("type /path/to/folder\n" in Go-to-Folder). Typed in one go, the
        # sheet closes on the Return and the text is no longer anywhere to
        # read back, so the step looks like a failure after it worked. Type
        # the text, verify it, then press Return.
        text = step.text or ""
        submit = text.endswith("\n") or text.endswith("\r")
        if submit:
            text = text[:-1]
        try:
            receipt = self.device.act("type", element, text)
        except Exception as exc:  # noqa: BLE001
            return _step_outcome("type", False, f"type: {type(exc).__name__}: {exc}",
                                 calls=calls)
        ok, why = self._verify_typed(element, text, before, receipt=receipt)
        if ok and submit:
            try:
                self.device.act("key", None, "return")
                why += "; then Return (the step text ended with a newline)"
                time.sleep(0.25)
            except Exception as exc:  # noqa: BLE001
                why += f"; the trailing Return failed: {type(exc).__name__}: {exc}"
        outcome = "verified" if ok else ("unverified-no-editor" if element is None else "unverified")
        ms = (time.perf_counter() - started) * 1000.0
        return _step_outcome("type", ok, why, calls=calls, text=step.text,
                             receipt=receipt, by="direct", ms=round(ms, 2),
                             outcome=outcome, _element=element)

    def _verify_typed(self, element: Element | None, expected: str,
                      before: list[Element], receipt: dict | None = None) -> tuple[bool, str]:
        """Read the typed text back, or prove it landed by diffing the tree text.

        A reader the platform cannot answer (TextEdit's AXValue is not a plain
        string) is not a pass: the fresh tree is compared with the tree before
        typing and the text must be newly present. No witness at all -> refused.
        """
        why = "no editor element to read back"
        if element is not None:
            try:
                back = self.device.verify_typed(element, expected)
                if back.get("ok"):
                    return True, f"read back {back.get('seen')!r}"
                why = f"read back {back.get('seen')!r}"
            except Exception as exc:  # noqa: BLE001
                why = f"read-back failed: {type(exc).__name__}: {exc}"
        try:
            after = self._observe()
        except Exception as exc:  # noqa: BLE001
            return False, f"{why}; tree re-read failed: {type(exc).__name__}: {exc}"
        was, now = _text_hits(before, expected), _text_hits(after, expected)
        if now > was:
            return True, (f"typed text present in tree text ({was} -> {now} "
                          f"occurrences); {why}")
        if self._inexact():
            try:
                full = self._observe(fresh=True)
            except Exception:  # noqa: BLE001
                full = None
            if full is not None and _text_hits(full, expected) > was:
                return True, (f"typed text present in tree text after full re-read "
                              f"({was} -> {_text_hits(full, expected)} occurrences); {why}")
        if (element is not None and receipt
                and (element.role or "").lower() in EDITABLE_ROLES
                and receipt.get("typed") == expected
                and int(receipt.get("characters") or 0) >= len(expected)):
            try:
                focused = bool(self.device.verify_focus(element).get("ok"))
            except Exception:  # noqa: BLE001
                focused = False
            if focused:
                return True, (f"text unreadable ({why}); verified by keystroke receipt of "
                              f"{len(expected)} chars into the focused {element.role}")
        return False, f"{why}; typed text {expected!r} not in the tree text"

    def _confirm_typed_with_return(self, plan: Plan, index: int,
                                   typed: dict) -> list[dict] | None:
        """A rename sheet with no readable editor is proven by its outcome.

        Finder's new-folder sheet exposes no editor element to read back, so
        the typed name is only observable once the following Return commits
        it: the new tree must carry the typed text as a label change. If the
        next step is not Return, or the tree does not show it, the step stays
        a clean refusal.
        """
        if index + 1 >= len(plan.steps):
            return None
        key_step = plan.steps[index + 1]
        if key_step.action != "key" or key_step.text.strip().lower() not in ("return", "enter"):
            return None
        text = str(typed.get("text") or "")
        if not text:
            return None
        try:
            before = self._observe()
            receipt = self.device.act("key", None, key_step.text)
            was = _label_hits(before, text)
            after = self._observe()
            deadline = time.perf_counter() + 1.2
            while _label_hits(after, text) <= was and time.perf_counter() < deadline:
                time.sleep(0.15)
                after = self._observe()
        except Exception:  # noqa: BLE001
            return None
        now = _label_hits(after, text)
        if now <= was:
            return None
        type_record = _step_outcome(
            "type", True,
            f"no editor to read back; the new tree shows {text!r} as a label "
            f"after Return ({was} -> {now})",
            text=text, receipt=typed.get("receipt"), by="direct")
        key_record = _step_outcome(
            "key", True,
            f"tree changed after {key_step.text}; {text!r} is now a label in the tree",
            text=key_step.text, receipt=receipt)
        return [type_record, key_record]

    def _pick(self, queries: list[str]) -> dict:
        try:
            tree = self._observe()
        except Exception as exc:  # noqa: BLE001
            return {"element": None, "calls": 0,
                    "reason": f"observe: {type(exc).__name__}: {exc}"}
        reasons = []
        calls = 0
        for query in queries:
            choice = self.policy.choose(query, tree)
            calls += int(choice.calls or 0)
            if choice.element is not None:
                return {"element": choice.element, "calls": calls, "reason": choice.detail}
            reasons.append(f"{query!r}: {choice.detail}")
        return {"element": None, "calls": calls, "reason": "; ".join(reasons)}

    def _bound_window_closed(self) -> bool:
        """A post-key observation refusal counts only when the bound window is gone.

        A key that closes the bound window (cmd+w) leaves nothing bound to
        read; the app's remaining window list, not the refusal alone, proves
        the close happened.
        """
        check = getattr(self.device, "bound_window_open", None)
        if not callable(check):
            return False
        app, window = self._context()
        if not window or window == "*":
            return False
        try:
            return check(app) is False
        except Exception:  # noqa: BLE001 - an unreadable window list is not proof
            return False

    def _run_key(self, step: PlanStep) -> dict:
        started = time.perf_counter()
        try:
            before = self._observe()
        except Exception as exc:  # noqa: BLE001
            return _step_outcome("key", False, f"key: {type(exc).__name__}: {exc}",
                                 text=step.text)
        if self._commits(step.text):
            # A Return sent in the same breath as the last typed character is
            # taken as accepting the field's autocompletion, not as a submit:
            # give the field a moment to finish the edit first.
            time.sleep(0.15)
        try:
            receipt = self.device.act("key", None, step.text)
        except Exception as exc:  # noqa: BLE001
            return _step_outcome("key", False, f"key: {type(exc).__name__}: {exc}",
                                 text=step.text)
        try:
            after = self._observe()
        except Exception as exc:  # noqa: BLE001
            if self._bound_window_closed():
                ms = (time.perf_counter() - started) * 1000.0
                return _step_outcome("key", True, "bound window closed after key",
                                     text=step.text, receipt=receipt, ms=round(ms, 2))
            return _step_outcome("key", False, f"key: {type(exc).__name__}: {exc}",
                                 text=step.text)
        changed, why = self._key_landed(before, after, step.text)
        if not changed:
            noop = _focus_already_held(before, after, step.text)
            if noop is not None:
                changed, why = True, noop.reason
        if not changed and self.settle_retry_s > 0:
            # A key pressed while a sheet is still animating in (a Go to Folder
            # field, a rename field) can be dropped with the tree left exactly
            # as it was: press it once more before calling the step failed.
            try:
                receipt = self.device.act("key", None, step.text)
            except Exception:  # noqa: BLE001
                pass
            else:
                try:
                    retried = self._observe()
                except Exception:  # noqa: BLE001
                    if self._bound_window_closed():
                        changed, why = True, "bound window closed after key"
                    retried = None
                if retried is not None:
                    changed, why = self._key_landed(before, retried, step.text)
                    if changed:
                        why += " (key retried once the tree stayed unchanged)"
        ok = changed
        ms = (time.perf_counter() - started) * 1000.0
        return _step_outcome("key", ok, why, text=step.text, receipt=receipt,
                             ms=round(ms, 2))

    @staticmethod
    def _commits(combo: str) -> bool:
        return (combo or "").strip().lower() in ("return", "enter")

    def _key_landed(self, before: list[Element], after: list[Element],
                    combo: str = "") -> tuple[bool, str]:
        """Did the key change the tree? Poll a lagging or cached read first."""
        if self._tree_key(before) != self._tree_key(after):
            if self.settle_retry_s > 0 and self._commits(combo):
                # Return closes a sheet or starts a page load: the first tree
                # change is only the address bar collapsing, the page arrives
                # a moment later. Let it settle before the next step looks.
                settle_tree(self._observe, before, after, clock=self.clock,
                            poll_s=0.05, quiet_s=0.75, cap_s=1.8)
                return True, "tree changed after key (settled)"
            return True, "tree changed after key"
        if self._inexact():
            try:
                full = self._observe(fresh=True)
            except Exception:  # noqa: BLE001
                full = None
            if full is not None and self._tree_key(before) != self._tree_key(full):
                return True, "tree changed after key (full re-read)"
        if self.settle_retry_s > 0:
            # The tree can lag a key press (a focus ring, an address-bar
            # popup, a page loading after Return): poll until it has been
            # quiet for ~450 ms (cap 1.6 s).
            settled = settle_tree(self._observe, before, after, clock=self.clock,
                                  poll_s=0.05, quiet_s=0.45, cap_s=1.6)
            if self._tree_key(before) != self._tree_key(settled):
                return True, "tree changed after key (settle poll)"
        if self._inexact():
            # A key that focuses an address bar posts no AX notification on
            # some apps, so an incrementally cached tree can stay stale for
            # the whole settle window: read the window in full once more.
            try:
                full = self._observe(fresh=True)
            except Exception:  # noqa: BLE001
                full = None
            if full is not None and self._tree_key(before) != self._tree_key(full):
                return True, "tree changed after key (full re-read)"
        return False, "tree unchanged after key"

    def _run_scroll(self, step: PlanStep) -> dict:
        started = time.perf_counter()
        try:
            before = self._observe()
            receipt = self.device.act("scroll", None, step.text)
            after = self._observe()
        except Exception as exc:  # noqa: BLE001
            return _step_outcome("scroll", False, f"scroll: {type(exc).__name__}: {exc}",
                                 text=step.text)
        changed = self._tree_key(before) != self._tree_key(after)
        if not changed and self._inexact():
            try:
                full = self._observe(fresh=True)
            except Exception:  # noqa: BLE001
                full = None
            if full is not None:
                changed = self._tree_key(before) != self._tree_key(full)
        ms = (time.perf_counter() - started) * 1000.0
        return _step_outcome("scroll", changed,
                             "tree changed after scroll" if changed else "tree unchanged",
                             text=step.text, receipt=receipt, ms=round(ms, 2))

    @staticmethod
    def _tree_key(elements: list[Element]) -> tuple:
        return tuple((e.role, e.label, e.x, e.y, e.w, e.h,
                      (e.meta or {}).get("value"), bool((e.meta or {}).get("focused")),
                      bool((e.meta or {}).get("selected")))
                     for e in elements)


class _Choice:
    """The bit of a policy choice the verifier reads: the element it picked."""

    __slots__ = ("element",)

    def __init__(self, element: Element):
        self.element = element


def _element_sig(el: Element) -> tuple:
    return (el.role, el.label, el.x, el.y, el.w, el.h)


def _checkbox_toggle(before: list[Element], after: list[Element],
                     target: Element | None) -> Verdict | None:
    """A checkbox/radio click verifies on its own AXValue flipping 0 <-> 1.

    A radio is the same contract as a checkbox: the tree can change around it
    (a hover, a toolbar relayout) while the control itself never flipped, and
    a click swallowed by an overlay leaves the value at 0 until the AXPress
    fallback runs. Judge the control, not the surrounding tree.
    """
    role = (target.role or "").lower() if target is not None else ""
    if role not in ("checkbox", "radio"):
        return None
    sig = _element_sig(target)
    was = next((e for e in before if _element_sig(e) == sig), None)
    now = next((e for e in after if _element_sig(e) == sig), None)
    if was is None or now is None:
        return None
    before_value = (was.meta or {}).get("value")
    after_value = (now.meta or {}).get("value")
    if before_value is None or after_value is None:
        return None
    if before_value != after_value:
        return Verdict(True, f"{role} {target.label!r} value changed "
                              f"{before_value!r} -> {after_value!r}", 0.95)
    return Verdict(False, f"{role} {target.label!r} value unchanged at "
                           f"{after_value!r} after the click", 0.9)


FOCUS_FIELD_ROLES = ("field", "text field", "search field", "combo box", "editor")


def _focus_already_held(before: list[Element], after: list[Element],
                        combo: str) -> Verdict | None:
    """A shortcut that focuses a text field is a verified no-op when it already has it.

    cmd+L on a Safari window whose smart search field already holds the focus
    changes nothing at all: the tree before and after is identical, the field
    is still focused, and the next step types into it either way.
    """
    if "+" not in (combo or ""):
        return None

    def focused_field(elements: list[Element]) -> Element | None:
        return next((e for e in elements
                     if (e.meta or {}).get("focused")
                     and (e.role or "").lower() in FOCUS_FIELD_ROLES), None)

    was, now = focused_field(before), focused_field(after)
    if was is None or now is None:
        return None
    if (was.role, was.label) != (now.role, now.label):
        return None
    return Verdict(True, f"focus was already on {now.role}:{now.label!r}; "
                          f"{combo!r} changed nothing", 0.85)


def _selection_noop(before: list[Element], after: list[Element],
                    target: Element | None) -> Verdict | None:
    """A click on an element that was already selected is a verified no-op.

    Finder's icons and rows keep AXSelected across a click on the same item,
    so the tree before and after is identical. The click cannot be shown to
    have failed: E8 clicked the file E7 had just renamed (still selected).
    """
    if target is None:
        return None
    sig = _element_sig(target)
    was = next((e for e in before if _element_sig(e) == sig), None)
    now = next((e for e in after if _element_sig(e) == sig), None)
    if was is None or now is None:
        return None
    if bool((was.meta or {}).get("selected")) and bool((now.meta or {}).get("selected")):
        return Verdict(True, f"target {target.role}:{target.label!r} was already selected; "
                              f"a click on a selected element is a no-op", 0.85)
    return None


def _state_verdict(before: list[Element], after: list[Element],
                   target: Element | None) -> Verdict | None:
    """The tree did not change, but the target's own state shows the action.

    A click on an already-selected row leaves the tree identical, and a button
    whose press only sets a flag can show it on itself: `focused`, `selected`,
    `checked`, `expanded`, a changed `value`, or a control that became
    disabled because the press consumed it. Every claim is read from the
    element's own before/after state, so nothing here is guessed.
    """
    if target is None:
        return None
    sig = _element_sig(target)
    was = next((e for e in before if _element_sig(e) == sig), None)
    now = next((e for e in after if _element_sig(e) == sig), None)
    if now is None:
        return None
    was_meta = (was.meta or {}) if was is not None else {}
    now_meta = now.meta or {}
    for key in ("focused", "selected", "checked", "expanded", "pressed"):
        if now_meta.get(key) and not was_meta.get(key):
            return Verdict(True, f"element state: {target.role}:{target.label!r} is now {key}",
                           0.85)
    if was is not None and was_meta.get("value") != now_meta.get("value") \
            and now_meta.get("value") not in (None, ""):
        return Verdict(True, f"element state: {target.role}:{target.label!r} value "
                              f"{was_meta.get('value')!r} -> {now_meta.get('value')!r}", 0.85)
    if was_meta.get("enabled") is not False and now_meta.get("enabled") is False:
        return Verdict(True, f"element state: {target.role}:{target.label!r} is disabled "
                              "after the action", 0.8)
    return None


MENU_ROLES = frozenset({"menu", "menuitem", "menubar", "menu bar", "popup", "menubutton",
                          "menu button"})


def _tied_verdict(before: list[Element], after: list[Element],
                  target: Element | None) -> Verdict | None:
    """A tree change counts only when it is about the target itself.

    The loop's default check accepts *any* tree change at confidence 0.50, so a
    popover closing or a menu dismissing verified a click that never did
    anything: 061 reported five verified steps while Finder's default sort
    stayed 'Name'. Accept only what the target owns: it is gone from the tree,
    it moved or resized, its own state or subtree changed, or the keyboard
    focus moved onto it. Everything else is unverified and the step retries or
    fails loudly.
    """
    if target is None:
        return None
    sig = _element_sig(target)
    was = next((e for e in before if _element_sig(e) == sig), None)
    now = next((e for e in after if _element_sig(e) == sig), None)
    if now is None:
        return Verdict(True, f"tree re-read: {target.role}:{target.label!r} is gone after "
                              "the action", 0.9)
    if was is not None and (was.x, was.y, was.w, was.h) != (now.x, now.y, now.w, now.h):
        return Verdict(True, f"{target.role}:{target.label!r} moved after the action", 0.7)
    path = tuple((now.meta or {}).get("path") or ())

    def inside(el: Element) -> bool:
        other = tuple((el.meta or {}).get("path") or ())
        return bool(path) and len(other) > len(path) and other[:len(path)] == path

    def shape(elements: list[Element]) -> list[tuple]:
        return [(e.role, e.label, e.x, e.y) for e in elements if inside(e)]

    if shape(before) != shape(after):
        return Verdict(True, f"the subtree of {target.role}:{target.label!r} changed "
                              "after the action", 0.75)
    focus_before = next((e for e in before if (e.meta or {}).get("focused")), None)
    focus_after = next((e for e in after if (e.meta or {}).get("focused")), None)
    if focus_after is not None and (
            focus_before is None
            or _element_sig(focus_after) != _element_sig(focus_before)) and (
            _element_sig(focus_after) == sig or inside(focus_after)):
        return Verdict(True, f"focus moved to {focus_after.role}:{focus_after.label!r} "
                              "after the action", 0.8)
    # The window the target sits in changed, and not only by a menu coming or
    # going: a sidebar row that swaps the pane, a press that adds its controls.
    window = (now.meta or {}).get("window_index")

    def in_window(elements: list[Element]) -> set[tuple]:
        return {(e.role, e.label, e.x, e.y) for e in elements
                if window is None or (e.meta or {}).get("window_index") == window}

    appeared = in_window(after) - in_window(before)
    vanished = in_window(before) - in_window(after)
    real = [shape for shape in list(appeared) + list(vanished)
            if (shape[0] or "").lower() not in MENU_ROLES]
    if real:
        return Verdict(True, f"the window around {target.role}:{target.label!r} changed "
                              f"after the action ({len(real)} elements)", 0.6)
    return None


def _label_hits(elements: list[Element], needle: str) -> int:
    """How many elements carry `needle` in their own label (a folder row)."""
    low = (needle or "").lower()
    if not low:
        return 0
    return sum(1 for el in elements if low in (el.label or "").lower())


def _text_hits(elements: list[Element], needle: str) -> int:
    """How many elements carry `needle` in their label or meta text/value."""
    low = (needle or "").lower()
    if not low:
        return 0
    hits = 0
    for el in elements:
        meta = el.meta or {}
        texts = [el.label or "", str(meta.get("text") or ""),
                 str(meta.get("title") or "")]
        value = meta.get("value")
        if isinstance(value, str):
            texts.append(value)
        if any(low in t.lower() for t in texts):
            hits += 1
    return hits


def _stray_panel(elements: list[Element]) -> bool:
    """A panel/dialog left open by a failed step (an extra window or a sheet)."""
    if any((el.role or "").lower() in ("sheet", "dialog", "alert", "popover")
           for el in elements):
        return True
    windows = {(el.meta or {}).get("window_index") for el in elements}
    windows.discard(None)
    return len(windows) > 1


_PERMISSION_PHRASE = re.compile(
    r"\b(would like to|wants to|is requesting|requests? (permission|access))\b"
    r".{0,80}\b(notifications?|camera|microphone|location|contacts|photos?|access)\b",
    re.IGNORECASE)
_ALLOW_LABELS = frozenset({"allow", "allow once"})
_DENY_LABELS = frozenset({"don’t allow", "don't allow", "block", "not now", "deny",
                          "never allow"})


def _is_permission_card(elements: list[Element]) -> bool:
    """A browser/OS permission prompt: never dismissed with Escape.

    Its buttons are the task's own target, so a card a failed step left on
    screen is not a stray panel to close: the next attempt answers it.
    """
    labels = [(el.label or "").strip() for el in elements if el.label]
    if any(_PERMISSION_PHRASE.search(label) for label in labels):
        return True
    low = {label.lower() for label in labels}
    return bool(low & _ALLOW_LABELS) and bool(low & _DENY_LABELS)


# ---------------------------------------------------------------------- cli


def parse_window_bindings(values: Iterable[str]) -> dict[str, str]:
    """`["Finder=skyfall-eval", ...]` -> {"Finder": "skyfall-eval"}."""
    out: dict[str, str] = {}
    for raw in values or []:
        if "=" not in raw:
            raise ValueError(f"--window expects APP=TITLE, got {raw!r}")
        app, title = raw.split("=", 1)
        if not app.strip() or not title.strip():
            raise ValueError(f"--window expects APP=TITLE, got {raw!r}")
        out[app.strip()] = title.strip()
    return out


@contextlib.contextmanager
def screen_lock(path: str | Path = SCREEN_LOCK, timeout: float = 600.0,
                poll: float = 0.2):
    """Exclusive flock on the shared screen lock; never holds it past the block."""
    lock_path = Path(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+")
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"screen lock {lock_path} is held (waited {timeout:.0f}s)") from None
                time.sleep(poll)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _print_result(result: AgentResult, as_json: bool,
                  planner_stats: object | None = None) -> None:
    if planner_stats is not None:
        result.planner_calls = int(getattr(planner_stats, "model_calls", 0))
        result.planner_network = int(getattr(planner_stats, "network_calls", 0)) > 0
        result.planner_backends = list(getattr(planner_stats, "backends", []))
        result.planner_ms = list(getattr(planner_stats, "ms", []))
    if as_json:
        print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
        return
    print(f"instruction: {result.instruction}")
    print(f"status: {result.status}  plan: {result.plan_source}  "
          f"steps: {sum(1 for s in result.steps if s.get('verified'))}/{len(result.steps)}  "
          f"reads: {result.reads}  pins: {result.pins_reused} reused/{result.pins_learned} learned  "
          f"calls: {result.calls}  replans: {result.replans}  wall: {result.wall_ms:.1f} ms  "
          f"planner: {result.planner_calls} call(s)"
          + (f" {result.planner_backends}" if result.planner_backends else "")
          + (" net" if result.planner_network else ""))
    for line in result.log:
        print(f"  {line}")
    if result.flow_id:
        print(f"flow: {result.flow_id} ({'recorded' if result.recorded else 'reused'})")
    if result.reason and result.status != "done":
        print(f"reason: {result.reason}")


def magpie_complete(model: str, base_url: str = "http://127.0.0.1:3425/v1",
                    max_tokens: int = 3000, timeout: float = 45.0,
                    retries: int = 3, deadline: float = 120.0,
                    fallback_model: str | None = None,
                    fallback_max_tokens: int = 4000,
                    backoff: float = 1.5) -> Callable[[str], str]:
    """`complete(prompt) -> str` for the local Magpie gateway (no API key).

    Bounded in wall time: every request has its own `timeout`, retries back
    off exponentially, and the whole call gives up after `deadline` seconds so
    a hung gateway is reported as a failed planner call (a decidable result)
    instead of eating the task's whole budget. `fallback_model` is one last
    attempt on another model when the primary never answered.
    """
    import urllib.error
    import urllib.request

    url = base_url.rstrip("/") + "/chat/completions"

    def _call(prompt: str, which: str, tokens: int, wait: float) -> str:
        body = json.dumps({"model": which,
                           "messages": [{"role": "user", "content": prompt}],
                           "max_tokens": tokens,
                           "temperature": 0}).encode("utf-8")
        req = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=wait) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return (data["choices"][0]["message"].get("content") or "")

    def complete(prompt: str) -> str:
        started = time.monotonic()
        last: Exception | None = None
        routes: list[tuple[str, int]] = [(model, max_tokens)]
        if fallback_model and fallback_model != model:
            # The backup gets a bounded answer: the plan is a few hundred
            # tokens of JSON, and a large max_tokens makes a free provider hang
            # (measured 2026-12-30: opencode-zen deepseek timed out 2/3 at 16000;
            # at 2000 its JSON was sometimes cut off, at 4000 it answered in
            # 6-24 s with complete JSON).
            backup = (fallback_model, min(max_tokens, fallback_max_tokens))
            routes.extend([backup, backup, (model, max_tokens)])
        else:
            routes.extend([(model, max_tokens)] * (max(1, retries) - 1))
        for index, (which, tokens) in enumerate(routes):
            left = deadline - (time.monotonic() - started)
            if left <= 1.0:
                break
            try:
                text = _call(prompt, which, tokens, min(timeout, left))
                if not (text or "").strip():
                    # an empty answer (a tool-call reply, say) is not a plan
                    raise ValueError("empty planner reply")
                return text
            except (urllib.error.HTTPError, urllib.error.URLError, OSError,
                    ValueError, KeyError, IndexError) as exc:
                last = exc
            time.sleep(max(0.0, min(backoff * (2 ** min(index, 3)), 8.0)))
        raise RuntimeError(f"planner model {model}"
                           + (f" (fallback {fallback_model})" if fallback_model else "")
                           + f": {type(last).__name__}: {last} "
                             f"(gave up after {time.monotonic() - started:.0f}s)")

    return complete


def _run_agent(agent: SkyfallAgent, instruction: str) -> AgentResult:
    """A driver exception (e.g. ForegroundBusy) becomes a JSON failure, not a traceback."""
    try:
        return agent.run(instruction)
    except Exception as exc:  # noqa: BLE001 - the CLI must always emit a result
        return AgentResult(instruction, "failed",
                           reason=f"{type(exc).__name__}: {exc}",
                           log=[f"driver exception: {type(exc).__name__}: {exc}"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m harness.skyfall_agent",
        description="Instruction -> small verified plan -> flow recorded in the memory layer.")
    parser.add_argument("instruction", help="what to do, e.g. 打开 Finder 的下载文件夹")
    parser.add_argument("--live", action="store_true",
                        help="run against the real screen (takes the shared screen lock)")
    parser.add_argument("--background", action="store_true",
                        help="live only: bg_ax mode — open -g, AXPress, AXValue and "
                             "AXCloseButton only; no pointer, no key events, no foreground "
                             "change (refuses steps that need them)")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    parser.add_argument("--flows", default=None,
                        help="JSONL flow file instead of the memory layer "
                             "(harness.skyfall_memory); 'none' disables the flow library")
    parser.add_argument("--plan", default=None,
                        help="JSON file of frozen plan steps (source: script)")
    parser.add_argument("--max-replans", type=int, default=2)
    parser.add_argument("--min-idle", type=int, default=0,
                        help="live only: HID idle seconds required before foreground input")
    parser.add_argument("--budget", type=float, default=60.0,
                        help="live only: seconds the foreground session may hold")
    parser.add_argument("--lock-timeout", type=float, default=600.0)
    parser.add_argument("--window", action="append", default=[], metavar="APP=TITLE",
                        help="live only: bind APP's steps to the window titled TITLE "
                             "(repeatable; refuse when another window is in front)")
    parser.add_argument("--crop-vision", action="store_true",
                        help="live only: when the tree policy refuses, crop the window (or "
                             "matching element region) with ScreenCaptureKit and ground the "
                             "point with Gemma 4 E2B (env SKYFALL_CROP=1 also enables it)")
    parser.add_argument("--crop-threshold", type=int, default=200,
                        help="node count above which a refusal is recorded as a big-tree trigger")
    parser.add_argument("--vision-grounder", default=None,
                        help="crop-vision grounder: gemma (on-device, default) or deepseek "
                             "(HTTP via Magpie; env SKYFALL_GROUNDER)")
    parser.add_argument("--planner-model", default=None,
                        help="OpenAI-compatible model name on the Magpie gateway used to plan "
                             "instructions no template covers")
    parser.add_argument("--planner-base-url", default=os.environ.get(
        "SKYFALL_PLANNER_BASE_URL", "http://127.0.0.1:3425/v1"))
    parser.add_argument("--planner-max-tokens", type=int, default=3000)
    parser.add_argument("--planner-timeout", type=float, default=45.0,
                        help="seconds one planner request may take")
    parser.add_argument("--planner-retries", type=int, default=3)
    parser.add_argument("--planner-deadline", type=float, default=120.0,
                        help="seconds the whole planner call may take before it gives up")
    parser.add_argument("--planner-fallback-model", default=os.environ.get(
        "SKYFALL_PLANNER_FALLBACK_MODEL",
        "opencode-zen-free/deepseek-v4.1-flash-free"),
        help="backup planner model, tried as soon as the primary fails to answer")
    parser.add_argument("--planner-steps", type=int, default=8)
    parser.add_argument("--mode", default=None, choices=("local", "hybrid", "cloud"),
                        help="Skyfall planning mode: deterministic fast path first, then "
                             "a local model (local), local then cloud (hybrid), or cloud (cloud)")
    parser.add_argument("--config", default=None,
                        help="Skyfall config JSON (mode, local model, cloud endpoint/key)")
    args = parser.parse_args(argv)
    bindings = parse_window_bindings(args.window)

    library = None if args.flows == "none" else open_library(args.flows)
    agent_kwargs = {"library": library, "max_replans": args.max_replans}
    planner_stats = None
    if args.plan:
        planner = ScriptPlanner(load_script_plan(args.plan))
    elif args.planner_model:
        planner = CompositePlanner(
            TemplatePlanner(),
            ModelPlanner(magpie_complete(args.planner_model, args.planner_base_url,
                                         args.planner_max_tokens,
                                         timeout=args.planner_timeout,
                                         retries=args.planner_retries,
                                         deadline=args.planner_deadline,
                                         fallback_model=args.planner_fallback_model or None),
                         max_steps=args.planner_steps))
    elif args.mode or args.config:
        from .skyfall_modes import PlannerStats, build_planner, load_config

        cfg = load_config(args.config)
        mode = args.mode or cfg.get("mode")
        planner_stats = PlannerStats()
        planner = build_planner(mode, cfg, stats=planner_stats)
    else:
        planner = TemplatePlanner()

    if not args.live:
        device = DemoDevice()
        agent = SkyfallAgent(device, planner=planner, **agent_kwargs)
        result = _run_agent(agent, args.instruction)
        _print_result(result, args.json, planner_stats)
        return 0 if result.status == "done" else 1

    from .driver_macos import MacDriver

    try:
        with screen_lock(timeout=args.lock_timeout):
            driver = MacDriver(allow_foreground=not args.background, min_idle=args.min_idle)
            locked = driver.screen_locked()
            if locked:
                result = AgentResult(args.instruction, "failed",
                                     reason="screen is locked; AX hides every window")
                _print_result(result, args.json, planner_stats)
                return 3
            if args.background:
                device = DriverDevice(driver, window_bindings=bindings, background=True)
                agent = SkyfallAgent(device, planner=planner, **agent_kwargs)
                result = _run_agent(agent, args.instruction)
            else:
                with driver.foreground(budget=args.budget):
                    device = DriverDevice(driver, window_bindings=bindings,
                                          incremental=incremental_default())
                    policy = None
                    if args.crop_vision or os.environ.get("SKYFALL_CROP", "") in ("1", "true", "yes"):
                        from .skyfall_clip import ClipCapturer, CropVisionPolicy
                        from .skyfall_grounder_http import make_grounder

                        policy = CropVisionPolicy(
                            ElementPolicy(), device=device, capturer=ClipCapturer(),
                            grounder=make_grounder(args.vision_grounder),
                            max_nodes=args.crop_threshold)
                    agent = SkyfallAgent(device, policy=policy, planner=planner, **agent_kwargs)
                    result = _run_agent(agent, args.instruction)
    except TimeoutError as exc:
        result = AgentResult(args.instruction, "failed", reason=str(exc))
        _print_result(result, args.json, planner_stats)
        return 4
    _print_result(result, args.json, planner_stats)
    return 0 if result.status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
