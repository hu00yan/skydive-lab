"""Client for the Simular `box` MCP endpoint, used as the external CUA baseline.

Simular's cloud desktop speaks MCP over streamable HTTP: one `initialize` mints a
session id, every later call carries it. Responses come back either as plain
JSON or as a single server-sent event, so `parse_body` handles both.

The endpoint is reached through a relay that intermittently drops the TLS
handshake (`SSL_ERROR_SYSCALL`) before any request is sent, so transport errors
are retried; a JSON-RPC error is not, because retrying it would hide a real
failure behind a passing second attempt.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .elements import Element

ENDPOINT = "https://relay.simular.cloud/mcp"
PROTOCOL = "2025-06-18"


def parse_body(raw: str) -> dict:
    """A JSON-RPC payload from either a plain body or an SSE stream."""
    text = raw.strip()
    if not text.startswith("{"):
        payloads = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
        if not payloads:
            raise ValueError(f"no JSON-RPC payload in {len(raw)} bytes")
        text = payloads[-1]
    return json.loads(text)


def token_from_opencode_db(path: str | Path | None = None, label: str = "box") -> str:
    """Read the OAuth access token opencode stored for `box`.

    The database is opened in place and copied with its WAL, because without the
    write-ahead log SQLite returns the pre-refresh credential and every call
    comes back 401.
    """
    base = Path(path or os.path.expanduser("~/.local/share/opencode/opencode.db"))
    con = sqlite3.connect(f"file:{base}?mode=ro", uri=True)
    try:
        row = con.execute(
            "select value from credential where label=? order by time_updated desc limit 1",
            (label,)).fetchone()
    finally:
        con.close()
    if not row:
        raise LookupError(f"no credential labelled {label!r} in {base}")
    return json.loads(row[0]).get("access", "")


class SimularClient:
    """One MCP session against a box. Calls are tools/call, nothing else."""

    def __init__(self, url: str = ENDPOINT, token: str | None = None, box: str = "main",
                 retries: int = 4, timeout: int = 240):
        self.url = url
        self.token = token if token is not None else os.environ.get("SIMULAR_MCP_TOKEN", "")
        self.box = box
        self.retries = retries
        self.timeout = timeout
        self.session: str | None = None
        self._id = 0

    @property
    def ready(self) -> bool:
        return bool(self.token)

    def _post(self, payload: dict) -> tuple[dict, str | None]:
        headers = {"Authorization": f"Bearer {self.token}",
                   "content-type": "application/json",
                   "accept": "application/json, text/event-stream",
                   "mcp-protocol-version": PROTOCOL}
        if self.session:
            headers["mcp-session-id"] = self.session
        body = json.dumps(payload).encode()
        last: Exception | None = None
        for attempt in range(self.retries):
            req = urllib.request.Request(self.url, data=body, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return parse_body(r.read().decode("utf-8", "replace")), r.headers.get("mcp-session-id")
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:400]
                if e.code in (429, 500, 502, 503, 504) and attempt + 1 < self.retries:
                    last = e
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise RuntimeError(f"HTTP {e.code} from {self.url}: {detail}") from e
            except (urllib.error.URLError, OSError) as e:
                last = e
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"transport failed after {self.retries} attempts: {last}")

    def rpc(self, method: str, params: dict | None = None) -> dict:
        if not self.ready:
            raise RuntimeError("no token: run `opencode mcp auth box`, then read "
                               "token_from_opencode_db() or set SIMULAR_MCP_TOKEN")
        self._id += 1
        reply, sid = self._post({"jsonrpc": "2.0", "id": self._id, "method": method,
                                 "params": params or {}})
        if sid:
            self.session = sid
        if "error" in reply:
            raise RuntimeError(f"{method}: {reply['error']}")
        return reply["result"]

    def initialize(self) -> dict:
        result = self.rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                        "clientInfo": {"name": "skydive-lab", "version": "0.1"}})
        return result

    def tools(self) -> list[dict]:
        return self.rpc("tools/list").get("tools", [])

    def call(self, name: str, **arguments) -> dict:
        """Call one box tool; the box defaults to this client's box, None drops it."""
        args = {k: v for k, v in {"box": self.box, **arguments}.items() if v is not None}
        result = self.rpc("tools/call", {"name": name, "arguments": args})
        if result.get("isError"):
            raise RuntimeError(f"{name}: {result.get('content')}")
        payload = result.get("structuredContent")
        if payload is not None:
            return payload
        out: dict = {}
        for part in result.get("content") or []:
            if part.get("type") == "text":
                try:
                    return json.loads(part["text"])
                except json.JSONDecodeError:
                    out["text"] = part["text"]
            elif part.get("type") in ("image", "resource"):
                data = part.get("data") or ""
                out["image_sha"] = hashlib.sha256(data.encode()).hexdigest()[:16]
                out["image_mime"] = part.get("mimeType") or part.get("type")
        return out

    def state(self) -> dict:
        """One observation: windows, accessibility elements and their centers.

        The text half is the report `parse_observation` reads; the image half is
        a 1024x640 screenshot, about 874 input tokens.
        """
        return self.call("computer_state")


ELEMENT_RE = re.compile(r'^\s*\[(\d+)\]\s+(.+?)\s+"([^"]*)"(.*?)(?:center=\((-?\d+),(-?\d+)\))?\s*$')
WINDOW_RE = re.compile(r'^-\s+pid=(\d+)\s+window_id=(\d+)\s+(\S+)\s+"([^"]*)"\s+at\s+\((\d+),(\d+)\)\s+(\d+)x(\d+)')


def parse_observation(text: str) -> tuple[list[Element], list[dict]]:
    """Turn a computer_state report into (elements, windows).

    Elements are addressed by `index` (that is what computer_act takes), and the
    box reports a center in screenshot pixels only for some of them, so those
    come back as a 1x1 square at that center and the rest carry meta["center"]
    False: enough for label-based resolution, not for containment tests.
    """
    elements: list[Element] = []
    windows: list[dict] = []
    for line in text.splitlines():
        w = WINDOW_RE.match(line)
        if w:
            windows.append({"pid": int(w.group(1)), "window_id": int(w.group(2)),
                            "app": w.group(3), "title": w.group(4),
                            "x": int(w.group(5)), "y": int(w.group(6)),
                            "w": int(w.group(7)), "h": int(w.group(8))})
            continue
        m = ELEMENT_RE.match(line)
        if not m:
            continue
        meta = {"index": int(m.group(1)), "center": m.group(5) is not None}
        if "disabled" in m.group(4):
            meta["disabled"] = True
        value = re.search(r'value="([^"]*)"', m.group(4))
        if value:
            meta["value"] = value.group(1)
        cx = int(m.group(5) or -1)
        cy = int(m.group(6) or -1)
        elements.append(Element(role=m.group(2), label=m.group(3), x=cx, y=cy,
                                w=0 if cx < 0 else 1, h=0 if cy < 0 else 1,
                                source="ax", meta=meta))
    return elements, windows


TOKEN_ENDPOINT = "https://mcp.box.simular.ai/oauth/token"
STORE = Path(os.path.expanduser("~/.cache/skydive-lab/simular-token.json"))


def _post_form(url: str, form: dict, retries: int = 4) -> dict:
    data = urllib.parse.urlencode(form).encode()
    last: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=data, headers={
            "content-type": "application/x-www-form-urlencoded", "accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"HTTP {e.code} from {url}: {e.read().decode()[:300]}") from e
        except (urllib.error.URLError, OSError) as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"token endpoint unreachable: {last}")


def refresh_token(refresh: str, client_id: str, endpoint: str = TOKEN_ENDPOINT) -> dict:
    """Exchange a refresh token. The server rotates it, so the reply must be stored."""
    return _post_form(endpoint, {"grant_type": "refresh_token",
                                 "refresh_token": refresh, "client_id": client_id})


def load_store(path: Path = STORE) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def save_store(store: dict, path: Path = STORE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store))
    path.chmod(0o600)


def get_token(path: Path = STORE, db: str | Path | None = None) -> str:
    """A live access token: refresh from the store, else bootstrap from opencode's db.

    opencode only writes that db at login, so its token expires an hour later and
    a refresh token is the only way to stay in without another browser round trip.
    """
    store = load_store(path)
    if store.get("access") and store.get("expires_at", 0) - 60 > time.time():
        return store["access"]
    if store.get("refresh") and store.get("client_id"):
        reply = refresh_token(store["refresh"], store["client_id"])
        access = reply.get("access_token", "")
        if not access:
            raise RuntimeError(f"refresh returned no access_token: {list(reply)}")
        save_store({"access": access,
                    "refresh": reply.get("refresh_token") or store["refresh"],
                    "expires_at": time.time() + int(reply.get("expires_in") or 3600),
                    "client_id": store["client_id"]}, path)
        return access
    con = sqlite3.connect(f"file:{Path(db or os.path.expanduser('~/.local/share/opencode/opencode.db'))}?mode=ro",
                          uri=True)
    try:
        row = con.execute("select value from credential where label='box' "
                          "order by time_updated desc limit 1").fetchone()
    finally:
        con.close()
    if not row:
        raise LookupError("no boot credential: run `opencode mcp auth box` once")
    v = json.loads(row[0])
    client_id = ((v.get("metadata") or {}).get("client") or {}).get("client_id", "")
    if not client_id:
        raise LookupError("stored credential has no client_id; run `opencode mcp auth box`")
    reply = refresh_token(v.get("refresh", ""), client_id)
    access = reply.get("access_token", "")
    save_store({"access": access,
                "refresh": reply.get("refresh_token") or v.get("refresh", ""),
                "expires_at": time.time() + int(reply.get("expires_in") or 3600),
                "client_id": client_id}, path)
    return access
