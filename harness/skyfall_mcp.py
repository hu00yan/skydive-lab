"""Local MCP server: drive this Mac through the Skydive harness from any MCP client.

Other apps (Claude Code, Cursor, Codex, any MCP client) can call the same
observe -> decide -> act -> verify spine Skydive uses instead of building their
own screenshot loop. The server speaks newline-delimited JSON-RPC 2.0 on stdio
(the MCP stdio transport) and implements the slice a tools-only client uses:
`initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`.

Tools:

    status   mode, permissions, screen lock/idle, frontmost app
    observe  the accessibility tree with short-lived refs (`e0`, `e1`, ...)
    act      one click / press / focus / type / key / scroll, verified by re-read
    task     a whole instruction through the skyfall_agent (plan -> verified steps)
    listen   recent audio transcripts from lane B's JSONL store, when present

Modes:

    python3 -m harness.skyfall_mcp            # demo: synthetic Finder/TextEdit
    python3 -m harness.skyfall_mcp --live     # the real Mac

Live mode takes the shared `~/.capy/locks/screen.lock` flock around every call
and goes through MacDriver's foreground gate (idle, unlocked screen, budget,
restore whoever was in front on exit). A missing permission is never an empty
tree: `status` reports the grant and the System Settings pane to enable.

Client config (Claude Code / Cursor style, stdio):

    {
      "mcpServers": {
        "skydive": {
          "command": "python3",
          "args": ["-m", "harness.skyfall_mcp", "--live", "--min-idle", "0"],
          "cwd": "/path/to/skydive-lab"
        }
      }
    }
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .elements import Element
from .skyfall_agent import (ACTIONS, SCREEN_LOCK, TARGET_VERBS, AgentResult, DemoDevice,
                            DriverDevice, ElementPolicy, SkyfallAgent, TemplatePlanner,
                            open_library, parse_window_bindings, screen_lock)
from .skyfall_loop import tree_digest, tree_verify

SERVER_NAME = "skydive-mcp"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
PROTOCOL_LATEST = PROTOCOL_VERSIONS[0]
DEFAULT_TRANSCRIPTS = Path.home() / ".capy/work/skydive-audio/transcripts.jsonl"
DEFAULT_FLOWS = "none"

GRANT_HELP = {
    "tree": ("System Settings > Privacy & Security > Accessibility: enable the app hosting "
             "this process, then restart it"),
    "capture": ("System Settings > Privacy & Security > Screen Recording: enable the app "
                "hosting this process"),
    "input": ("start the server with --live (foreground input is gated and only starts "
              "when the screen is unlocked and the idle/budget gate allows)"),
}


class ProtocolError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ------------------------------------------------------------------ backends


class DemoBackend:
    """A synthetic Finder/TextEdit screen: no screen, no permissions, no input."""

    mode = "demo"
    lock_timeout = 0.0
    budget = 0.0

    def __init__(self):
        self.device = DemoDevice()

    @contextlib.contextmanager
    def screen(self, timeout: float | None = None):
        yield

    @contextlib.contextmanager
    def foreground(self, budget: float | None = None):
        yield {}

    def observe(self, *, app: str | None = None, window: str | None = None,
                limit: int | None = None) -> list[Element]:
        return self.device.observe()

    def frontmost(self) -> str:
        return self.device.frontmost()

    def act(self, action: str, element: Element | None = None, text: str = "") -> dict:
        return self.device.act(action, element, text)

    def verify_typed(self, element: Element, expected: str) -> dict:
        return self.device.verify_typed(element, expected)

    def activate(self, app: str) -> dict:
        return self.device.activate(app)

    def screen_locked(self) -> bool:
        return False

    def status(self) -> dict:
        return {
            "mode": "demo",
            "permissions": {"accessibility": True, "screen_recording": True,
                            "input": True, "screen_locked": False,
                            "idle_seconds": None, "foreground_ready": True,
                            "missing": [], "help": []},
            "frontmost": self.frontmost(),
            "notes": ["demo mode: a synthetic Finder/TextEdit screen; nothing real moves"],
        }

    def task(self, instruction: str, max_replans: int = 2) -> AgentResult:
        agent = SkyfallAgent(self.device, planner=TemplatePlanner(),
                             max_replans=max_replans)
        return agent.run(instruction)


class LiveBackend:
    """The real Mac through MacDriver; every call holds the shared screen lock."""

    mode = "live"

    def __init__(self, *, min_idle: int = 0, budget: float = 60.0,
                 lock_path: str | Path = SCREEN_LOCK, lock_timeout: float = 120.0,
                 bindings: dict[str, str] | None = None, flows: str | None = DEFAULT_FLOWS):
        from .driver_macos import MacDriver

        self.driver = MacDriver(allow_foreground=True, min_idle=min_idle)
        self.device = DriverDevice(self.driver, window_bindings=bindings or {})
        self.budget = float(budget)
        self.min_idle = int(min_idle)
        self.lock_path = Path(lock_path)
        self.lock_timeout = float(lock_timeout)
        self.library = None if flows in (None, "", "none") else open_library(flows)

    @contextlib.contextmanager
    def screen(self, timeout: float | None = None):
        wait = self.lock_timeout if timeout is None else timeout
        with screen_lock(self.lock_path, timeout=wait):
            yield

    @contextlib.contextmanager
    def foreground(self, budget: float | None = None):
        with self.driver.foreground(budget=self.budget if budget is None else float(budget)) as s:
            yield s

    def observe(self, *, app: str | None = None, window: str | None = None,
                limit: int | None = None) -> list[Element]:
        if app or window or limit is not None:
            kwargs: dict[str, Any] = {}
            if app:
                kwargs["app"] = app
            if window:
                kwargs["window"] = window
            if limit is not None:
                kwargs["limit"] = int(limit)
            return self.driver.elements(**kwargs)
        return self.device.observe()

    def frontmost(self) -> str:
        try:
            return self.driver.frontmost()
        except Exception:  # noqa: BLE001 - an unknown front is reported as unknown
            return ""

    def act(self, action: str, element: Element | None = None, text: str = "") -> dict:
        return self.device.act(action, element, text)

    def verify_typed(self, element: Element, expected: str) -> dict:
        return self.driver.verify_typed(element, expected)

    def activate(self, app: str) -> dict:
        return self.device.activate(app)

    def screen_locked(self) -> bool | None:
        try:
            return self.driver.screen_locked()
        except Exception:  # noqa: BLE001
            return None

    def status(self) -> dict:
        caps = self.driver.capabilities()
        idle: int | None = None
        with contextlib.suppress(Exception):
            idle = self.driver.idle_seconds()
        locked = self.screen_locked()
        missing = caps.missing()
        return {
            "mode": "live",
            "permissions": {
                "accessibility": bool(caps.tree),
                "screen_recording": bool(caps.capture),
                "input": bool(caps.input),
                "screen_locked": locked,
                "idle_seconds": idle,
                "min_idle": self.min_idle,
                "foreground_ready": bool(caps.input and not locked),
                "missing": missing,
                "reason": caps.reason,
                "help": [GRANT_HELP[m] for m in missing if m in GRANT_HELP],
            },
            "frontmost": self.frontmost(),
            "scale": caps.scale,
            "notes": [],
        }

    def task(self, instruction: str, max_replans: int = 2) -> AgentResult:
        if self.screen_locked():
            return AgentResult(instruction, "failed",
                               reason="screen is locked; AX hides every window")
        agent = SkyfallAgent(self.device, planner=TemplatePlanner(),
                             library=self.library, max_replans=max_replans)
        return agent.run(instruction)


# ------------------------------------------------------------------ schemas

TOOL_DEFS: list[dict] = [
    {
        "name": "status",
        "description": ("What this host can do right now: server mode, Accessibility and "
                        "Screen Recording permission, whether the screen is locked, the "
                        "idle seconds, the foreground gate and the frontmost app. Call it "
                        "first; a missing permission comes with the System Settings pane to "
                        "enable."),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "observe",
        "description": ("Read the current accessibility tree and return it as a list of "
                        "elements with a short-lived ref (`e0`, `e1`, ...). Pass a ref to "
                        "`act`. Coordinates are screen points; nothing is clicked."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "read this app instead of the frontmost one"},
                "window": {"type": "string", "description": "read only this app window title"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 400, "default": 60,
                          "description": "maximum elements returned (default 60)"},
                "query": {"type": "string",
                          "description": "also resolve this natural-language target and report the chosen ref"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "act",
        "description": ("Perform one action and verify it by re-reading the tree: click, "
                        "press, focus, type, key (combo like 'cmd+s') or scroll (text = "
                        "pixels). Name the target with a ref from the last observe, a "
                        "natural-language query, or x/y for a point click. Typing verifies "
                        "by reading the control's text back."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": list(ACTIONS)},
                "app": {"type": "string",
                        "description": "live: raise this app for this action, then give the front back"},
                "ref": {"type": "string", "description": "element ref from the last observe"},
                "query": {"type": "string", "description": "natural-language target, resolved without a model"},
                "x": {"type": "integer"}, "y": {"type": "integer"},
                "text": {"type": "string", "description": "text for type/key, pixels for scroll"},
                "verify": {"type": "boolean", "default": True},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "task",
        "description": ("Run a multi-step instruction to completion through the Skydive "
                        "agent: plan -> verified steps -> result. Use it for a whole goal "
                        "instead of individual acts."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "instruction": {"type": "string"},
                "max_replans": {"type": "integer", "minimum": 0, "maximum": 8, "default": 2},
            },
            "required": ["instruction"],
            "additionalProperties": False,
        },
    },
    {
        "name": "listen",
        "description": ("Recent audio transcripts captured in real time (lane B). Returns "
                        "entries newer than `since`; available=false with a reason while "
                        "no transcript store exists."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "since": {"type": "integer", "description": "last seq already seen"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20},
            },
            "additionalProperties": False,
        },
    },
]

TOOLS_BY_NAME = {t["name"]: t for t in TOOL_DEFS}


# ------------------------------------------------------------------ helpers


def _opt_str(args: dict, key: str) -> str | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ProtocolError(-32602, f"argument {key!r} must be a string")
    return value


def _req_str(args: dict, key: str) -> str:
    value = _opt_str(args, key)
    if value is None or not value.strip():
        raise ProtocolError(-32602, f"missing required string argument {key!r}")
    return value


def _int(args: dict, key: str, default: int, *, lo: int, hi: int) -> int:
    value = args.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolError(-32602, f"argument {key!r} must be an integer")
    if value < lo or value > hi:
        raise ProtocolError(-32602, f"argument {key!r} must be between {lo} and {hi}")
    return value


def _element_view(ref: str, el: Element) -> dict:
    view: dict[str, Any] = {"ref": ref, "role": el.role, "label": el.label,
                            "x": el.x, "y": el.y, "w": el.w, "h": el.h}
    meta = el.meta or {}
    value = meta.get("value")
    if isinstance(value, (str, int, float, bool)):
        if isinstance(value, str) and len(value) > 160:
            value = value[:157] + "..."
        view["value"] = value
    if meta.get("focused"):
        view["focused"] = True
    if meta.get("selected"):
        view["selected"] = True
    if meta.get("window"):
        view["window"] = meta["window"]
    return view


def _target_view(el: Element | None) -> dict | None:
    if el is None:
        return None
    meta = el.meta or {}
    out = {"role": el.role, "label": el.label, "x": el.x, "y": el.y, "w": el.w, "h": el.h}
    if "value" in meta and isinstance(meta["value"], (str, int, float, bool)):
        out["value"] = meta["value"] if not isinstance(meta["value"], str) \
            else meta["value"][:160]
    return out


def _tool_result(payload: Any, *, is_error: bool = False) -> dict:
    text = json.dumps(payload, ensure_ascii=False)
    out: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": is_error}
    if isinstance(payload, dict):
        out["structuredContent"] = payload
    return out


# ------------------------------------------------------------------ server


class SkydiveMcp:
    """The MCP server: one backend, one observe-ref table, JSON-RPC in and out."""

    def __init__(self, backend: Any, *, transcripts: str | Path | None = None,
                 version: str = SERVER_VERSION):
        self.backend = backend
        self.transcripts = Path(transcripts) if transcripts else DEFAULT_TRANSCRIPTS
        self.version = version
        self.refs: dict[str, Element] = {}
        self.started_at = time.time()
        self.observe_count = 0
        self.task_count = 0

    # ------------------------------------------------------------- protocol

    def handle(self, message: Any) -> dict | None:
        """One decoded JSON-RPC message -> one response, or None for a notification."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" \
                or not isinstance(message.get("method"), str):
            mid = message.get("id") if isinstance(message, dict) else None
            return self._error(mid, -32600, "Invalid Request")
        method = message["method"]
        mid = message.get("id")
        if mid is None:
            return None  # notifications/initialized, notifications/cancelled, ...
        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return self._error(mid, -32602, "params must be an object")
        try:
            if method == "initialize":
                result = self._initialize(params)
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOL_DEFS}
            elif method == "tools/call":
                result = self._tools_call(params)
            elif method == "resources/list":
                result = {"resources": []}
            elif method == "prompts/list":
                result = {"prompts": []}
            else:
                return self._error(mid, -32601, f"Method not found: {method}")
        except ProtocolError as exc:
            return self._error(mid, exc.code, exc.message)
        except Exception as exc:  # noqa: BLE001 - a tool crash is still a tool answer
            if method == "tools/call":
                result = _tool_result({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                                      is_error=True)
            else:
                return self._error(mid, -32603, f"Internal error: {type(exc).__name__}: {exc}")
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    @staticmethod
    def _error(mid: Any, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}

    def _initialize(self, params: dict) -> dict:
        asked = params.get("protocolVersion")
        version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_LATEST
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": self.version},
            "instructions": ("Observe before acting. `status` first when a permission may be "
                             "missing. `act` and `task` move the real mouse/keyboard in live "
                             "mode; every action is verified by re-reading the tree."),
        }

    def _tools_call(self, params: dict) -> dict:
        name = params.get("name")
        if not isinstance(name, str) or name not in TOOLS_BY_NAME:
            raise ProtocolError(-32602, f"Unknown tool: {name}")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise ProtocolError(-32602, "arguments must be an object")
        schema = TOOLS_BY_NAME[name]["inputSchema"]
        allowed = set(schema.get("properties", {}))
        extra = sorted(set(arguments) - allowed)
        if extra:
            raise ProtocolError(-32602, f"Unknown argument(s) for {name}: {', '.join(extra)}")
        handler = getattr(self, f"tool_{name}")
        payload = handler(arguments)
        if isinstance(payload, dict):
            ok = payload.get("ok")
            return _tool_result(payload, is_error=(ok is False))
        return _tool_result(payload)

    # ---------------------------------------------------------------- tools

    def tool_status(self, args: dict) -> dict:
        started = time.perf_counter()
        with self.backend.screen(timeout=min(5.0, getattr(self.backend, "lock_timeout", 5.0) or 5.0)):
            info = self.backend.status()
        info.update({
            "ok": True,
            "server": {"name": SERVER_NAME, "version": self.version,
                       "protocol": PROTOCOL_LATEST},
            "observe_count": self.observe_count,
            "task_count": self.task_count,
            "uptime_s": round(time.time() - self.started_at, 1),
            "ms": round((time.perf_counter() - started) * 1000, 1),
        })
        return info

    def tool_observe(self, args: dict) -> dict:
        app = _opt_str(args, "app")
        window = _opt_str(args, "window")
        query = _opt_str(args, "query")
        limit = _int(args, "limit", 60, lo=1, hi=400)
        started = time.perf_counter()
        with self.backend.screen():
            elements = list(self.backend.observe(app=app, window=window) or [])
            frontmost = self.backend.frontmost()
        self.observe_count += 1
        shown = elements[:limit]
        self.refs = {f"e{i}": el for i, el in enumerate(shown)}
        payload: dict[str, Any] = {
            "ok": True,
            "frontmost": frontmost,
            "count": len(elements),
            "returned": len(shown),
            "truncated": len(elements) > len(shown),
            "elements": [_element_view(ref, el) for ref, el in self.refs.items()],
            "ms": round((time.perf_counter() - started) * 1000, 1),
        }
        if query:
            choice = ElementPolicy().choose(query, elements)
            ref_of = {id(el): ref for ref, el in self.refs.items()}
            chosen_ref = None if choice.element is None else ref_of.get(id(choice.element))
            payload["query"] = query
            payload["by"] = choice.by
            payload["detail"] = choice.detail
            payload["chosen_ref"] = chosen_ref
            if chosen_ref is None and choice.element is not None:
                payload["chosen"] = _target_view(choice.element)
        return payload

    def _resolve(self, args: dict, elements: list[Element]) -> tuple[Element | None, str, str]:
        ref = _opt_str(args, "ref")
        query = _opt_str(args, "query")
        if ref is not None:
            element = self.refs.get(ref)
            if element is None:
                return None, "none", (f"unknown ref {ref!r}; call observe first "
                                      f"(known: {', '.join(sorted(self.refs)[:6]) or 'none'})")
            return element, "ref", f"ref {ref}"
        if query:
            choice = ElementPolicy().choose(query, elements)
            if choice.element is None:
                return None, "none", f"no element matches {query!r}: {choice.detail}"
            return choice.element, choice.by, choice.detail
        return None, "none", ""

    def tool_act(self, args: dict) -> dict:
        action = _req_str(args, "action")
        if action not in ACTIONS:
            raise ProtocolError(-32602, f"Unknown action: {action}")
        text = args.get("text", "")
        if not isinstance(text, str):
            raise ProtocolError(-32602, "argument 'text' must be a string")
        verify = args.get("verify", True)
        if not isinstance(verify, bool):
            raise ProtocolError(-32602, "argument 'verify' must be a boolean")
        app = _opt_str(args, "app")
        started = time.perf_counter()
        with self.backend.screen():
            receipts: dict[str, Any] = {}
            with self.backend.foreground():
                if app:
                    receipts["activate"] = self.backend.activate(app)
                before = list(self.backend.observe(app=app) or [])
                element: Element | None = None
                by, detail = "direct", ""
                wants_target = (action in TARGET_VERBS or args.get("ref") is not None
                                or args.get("query") is not None)
                if wants_target:
                    element, by, detail = self._resolve(args, before)
                    if element is None and action == "click" and "x" in args and "y" in args:
                        x, y = int(args["x"]), int(args["y"])
                        element = Element("point", f"{x},{y}", x, y, 0, 0, "code")
                        by, detail = "point", f"point {x},{y}"
                    if element is None:
                        return {"ok": False, "action": action, "mode": self.backend.mode,
                                "error": detail or "a target is required: ref, query or x/y"}
                if action == "type" and element is not None:
                    receipts["focus"] = self.backend.act("focus", element, "")
                receipts["act"] = self.backend.act(action, element, text)
                after = list(self.backend.observe(app=app) or [])
            changed = tree_digest(before) != tree_digest(after)
            verdict = {"ok": True, "reason": "verification not requested", "confidence": 0.0}
            if verify:
                if action == "type":
                    verdict = self._verify_type(element, text, before, after)
                elif action in ("click", "press", "focus") and element is not None:
                    v = tree_verify(before, after, SimpleNamespace(element=element))
                    verdict = {"ok": bool(v.changed), "reason": v.reason,
                               "confidence": v.confidence}
                else:
                    verdict = {"ok": changed,
                               "reason": ("tree re-read: changed after the action" if changed
                                          else "tree re-read unchanged after the action"),
                               "confidence": 0.5 if changed else 0.8}
        self.refs = {f"e{i}": el for i, el in enumerate(after[:400])}
        ok = bool(verdict["ok"]) if verify else True
        return {
            "ok": ok,
            "action": action,
            "mode": self.backend.mode,
            "target": _target_view(element),
            "by": by,
            "detail": detail,
            "receipt": receipts,
            "verified": verdict,
            "tree_changed": changed,
            "count_after": len(after),
            "ms": round((time.perf_counter() - started) * 1000, 1),
        }

    def _verify_type(self, element: Element | None, text: str,
                     before: list[Element], after: list[Element]) -> dict:
        check: dict | None = None
        if element is not None:
            fresh = self._match_in(element, after)
            check = None
            try:
                check = self.backend.verify_typed(fresh or element, text)
            except Exception as exc:  # noqa: BLE001 - read-back can be unsupported
                check = {"ok": False, "why": f"{type(exc).__name__}: {exc}"}
            if check and check.get("ok"):
                return {"ok": True, "reason": f"read-back contains {text!r}",
                        "confidence": 0.95, "read_back": str(check.get("seen", ""))[:200]}
        for el in after:
            value = (el.meta or {}).get("value")
            if isinstance(value, str) and text and text in value:
                return {"ok": True, "reason": "tree text contains the typed text",
                        "confidence": 0.8, "read_back": value[:200]}
        why = check.get("why", "") if isinstance(check, dict) else ""
        return {"ok": False,
                "reason": f"typed text {text!r} not found in the re-read tree"
                          + (f" ({why})" if why else ""),
                "confidence": 0.7}

    @staticmethod
    def _match_in(element: Element, elements: list[Element]) -> Element | None:
        for el in elements:
            if el.role == element.role and el.label == element.label:
                return el
        return None

    def tool_task(self, args: dict) -> dict:
        instruction = _req_str(args, "instruction")
        max_replans = _int(args, "max_replans", 2, lo=0, hi=8)
        started = time.perf_counter()
        with self.backend.screen():
            with self.backend.foreground():
                result = self.backend.task(instruction, max_replans)
        self.task_count += 1
        self.refs = {}
        payload = result.as_dict()
        payload["ok"] = payload.get("status") == "done"
        payload["mode"] = self.backend.mode
        payload["ms"] = round((time.perf_counter() - started) * 1000, 1)
        return payload

    def tool_listen(self, args: dict) -> dict:
        since = args.get("since")
        if since is not None and (isinstance(since, bool) or not isinstance(since, int)):
            raise ProtocolError(-32602, "argument 'since' must be an integer")
        limit = _int(args, "limit", 20, lo=1, hi=200)
        path = self.transcripts
        if not path.exists():
            return {
                "ok": True,
                "available": False,
                "path": str(path),
                "count": 0,
                "entries": [],
                "reason": ("no audio transcript store yet; lane B writes one JSON object "
                           "per line {\"ts\": epoch, \"text\": str, \"speaker\": str?, "
                           "\"final\": bool?} and `listen` reads it"),
            }
        entries: list[dict] = []
        seq = 0
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(item, dict):
                    continue
                seq += 1
                item = dict(item)
                item["seq"] = seq
                entries.append(item)
        if since is not None:
            entries = [e for e in entries if e["seq"] > since]
        entries = entries[-limit:]
        return {"ok": True, "available": True, "path": str(path),
                "count": len(entries), "last_seq": seq, "entries": entries}


def serve(server: SkydiveMcp, inp=None, out=None) -> int:
    inp = inp if inp is not None else sys.stdin
    out = out if out is not None else sys.stdout
    for raw in inp:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            response: dict | None = {
                "jsonrpc": "2.0", "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"}}
        else:
            response = server.handle(message)
        if response is not None:
            out.write(json.dumps(response, ensure_ascii=False) + "\n")
            out.flush()
    return 0


def build_backend(args: argparse.Namespace) -> Any:
    if args.live:
        bindings = parse_window_bindings(args.window)
        return LiveBackend(min_idle=args.min_idle, budget=args.budget,
                           lock_path=args.lock, lock_timeout=args.lock_timeout,
                           bindings=bindings, flows=args.flows)
    return DemoBackend()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m harness.skyfall_mcp",
        description="Local MCP server (stdio JSON-RPC) exposing Skydive's observe/act/task.")
    parser.add_argument("--live", action="store_true",
                        help="drive the real Mac (takes the shared screen lock)")
    parser.add_argument("--demo", action="store_true",
                        help="the synthetic Finder/TextEdit screen (the default)")
    parser.add_argument("--min-idle", type=int, default=0,
                        help="live: HID idle seconds required before foreground input")
    parser.add_argument("--budget", type=float, default=60.0,
                        help="live: seconds one foreground session may hold")
    parser.add_argument("--lock", default=str(SCREEN_LOCK),
                        help="live: path of the shared screen lock file")
    parser.add_argument("--lock-timeout", type=float, default=120.0,
                        help="live: seconds a call waits for the screen lock")
    parser.add_argument("--window", action="append", default=[], metavar="APP=TITLE",
                        help="live: bind APP's reads to the window titled TITLE (repeatable)")
    parser.add_argument("--flows", default=DEFAULT_FLOWS,
                        help="flow library path for task (default none)")
    parser.add_argument("--transcripts", default=None,
                        help="path of the listen transcripts JSONL")
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.version:
        print(f"{SERVER_NAME} {SERVER_VERSION}")
        return 0
    backend = build_backend(args)
    transcripts = args.transcripts or os.environ.get("SKYDIVE_TRANSCRIPTS") or None
    server = SkydiveMcp(backend, transcripts=transcripts)
    return serve(server)


if __name__ == "__main__":
    sys.exit(main())
