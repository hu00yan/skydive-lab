"""Cross-session memory for the Skydive agent: summaries, pins, and flows.

The loop (`skyfall_loop`) is stateless between runs. A second run of the same
task should not re-learn that the "Save" button lives in TextEdit's sheet at
role `button` label `Save`, nor re-discover that exporting a PDF means
Format -> Save as PDF. This module keeps that knowledge in one local sqlite
file with three collections:

    summaries   one row per session: 3-5 lines on what was attempted, the
                outcome, and any user preference expressed
    pins        app/window -> element identity (role + label + path + rect)
                stamped with the last time the node was seen
    flows       a successful multi-step sequence, stored as a named state
                machine with preconditions

Every collection is capped and evicts its least recent entry, so a long-lived
agent cannot grow the store without bound. `memory_prefix` turns the most
relevant entries into a short block of prompt text: it is budgeted in tokens
(estimated conservatively) and never returns more than that budget.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Sequence

APP_DIR_NAME = "skydive"
DB_FILE_NAME = "memory.sqlite3"
ENV_DB = "SKYDIVE_MEMORY_DB"

MAX_SUMMARY_LINES = 5
DEFAULT_MAX_SUMMARIES = 200
DEFAULT_MAX_PINS = 500
DEFAULT_MAX_FLOWS = 100
DEFAULT_PREFIX_TOKENS = 320

_TOKEN_RE = re.compile(
    r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]"      # CJK: one token per character
    r"|[A-Za-z0-9_]+"                                   # words, numbers, identifiers
    r"|[^\sA-Za-z0-9_\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]"  # punctuation
)


def estimate_tokens(text: str) -> int:
    """Conservative token estimate: CJK characters and punctuation count singly."""
    return len(_TOKEN_RE.findall(text))


def default_db_path() -> Path:
    override = os.environ.get(ENV_DB)
    if override:
        return Path(override).expanduser()
    if os.uname().sysname == "Darwin":
        return Path.home() / "Library" / "Application Support" / APP_DIR_NAME / DB_FILE_NAME
    return Path.home() / ".local" / "share" / APP_DIR_NAME / DB_FILE_NAME


# ------------------------------------------------------------------ records


@dataclass(frozen=True)
class Summary:
    session_id: str
    lines: tuple[str, ...]
    created_at: float
    updated_at: float

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@dataclass(frozen=True)
class Pin:
    app: str
    window: str
    role: str
    label: str
    path: tuple[int, ...]
    rect: tuple[int, int, int, int]
    first_seen: float
    last_seen: float


@dataclass(frozen=True)
class Transition:
    src: str
    dst: str
    action: str = ""
    expect: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Flow:
    name: str
    app: str
    description: str
    preconditions: tuple[str, ...]
    states: tuple[str, ...]
    transitions: tuple[Transition, ...]
    uses: int
    created_at: float
    updated_at: float


# -------------------------------------------------------------------- helpers


def _clean_lines(lines: str | Sequence[str]) -> tuple[str, ...]:
    if isinstance(lines, str):
        raw: Iterable[Any] = lines.splitlines()
    else:
        raw = lines
    out: list[str] = []
    for item in raw:
        text = str(item).strip()
        if text:
            out.append(text)
    return tuple(out)


def _check_summary(lines: str | Sequence[str]) -> tuple[str, ...]:
    out = _clean_lines(lines)
    if not out:
        raise ValueError("a session summary needs at least one non-empty line")
    if len(out) > MAX_SUMMARY_LINES:
        raise ValueError(f"a session summary has at most {MAX_SUMMARY_LINES} lines, got {len(out)}")
    return out


def _check_flow(states: Sequence[Any], transitions: Sequence[Any]) -> tuple[tuple[str, ...], tuple[Transition, ...]]:
    state_names: list[str] = []
    for st in states:
        name = st.get("name") if isinstance(st, dict) else st
        if not isinstance(name, str) or not name.strip():
            raise ValueError("every flow state needs a non-empty name")
        if name in state_names:
            raise ValueError(f"duplicate flow state: {name!r}")
        state_names.append(name.strip())
    if not state_names:
        raise ValueError("a flow needs at least one state")
    parsed: list[Transition] = []
    for tr in transitions:
        if not isinstance(tr, dict):
            raise ValueError("every transition must be a mapping with from/to")
        src = tr.get("from")
        dst = tr.get("to")
        if src not in state_names:
            raise ValueError(f"transition from unknown state: {src!r}")
        if dst not in state_names:
            raise ValueError(f"transition to unknown state: {dst!r}")
        expect = tr.get("expect") or ()
        if isinstance(expect, str):
            expect = (expect,)
        parsed.append(Transition(src=src, dst=dst, action=str(tr.get("action", "")),
                                 expect=tuple(str(e) for e in expect)))
    if len(state_names) > 1 and not parsed:
        raise ValueError("a multi-state flow needs at least one transition")
    return tuple(state_names), tuple(parsed)


def _like(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


# -------------------------------------------------------------------- store


class Memory:
    """One sqlite file holding summaries, pins, and flows."""

    def __init__(
        self,
        path: str | os.PathLike | None = None,
        *,
        max_summaries: int = DEFAULT_MAX_SUMMARIES,
        max_pins: int = DEFAULT_MAX_PINS,
        max_flows: int = DEFAULT_MAX_FLOWS,
    ):
        self.path = Path(path) if path is not None else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_summaries = max(1, int(max_summaries))
        self.max_pins = max(1, int(max_pins))
        self.max_flows = max(1, int(max_flows))
        self._con = sqlite3.connect(str(self.path), timeout=10.0)
        self._con.row_factory = sqlite3.Row
        self._migrate()

    def _migrate(self) -> None:
        with self._con:
            self._con.executescript(
                """
                CREATE TABLE IF NOT EXISTS summaries (
                    session_id TEXT PRIMARY KEY,
                    lines TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pins (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    app TEXT NOT NULL,
                    window TEXT NOT NULL,
                    role TEXT NOT NULL,
                    label TEXT NOT NULL,
                    path TEXT NOT NULL,
                    rect TEXT NOT NULL,
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    UNIQUE(app, window, role, label, path)
                );
                CREATE INDEX IF NOT EXISTS pins_lookup ON pins(app, window, last_seen);
                CREATE TABLE IF NOT EXISTS flows (
                    name TEXT PRIMARY KEY,
                    app TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    preconditions TEXT NOT NULL,
                    states TEXT NOT NULL,
                    transitions TEXT NOT NULL,
                    uses INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )

    def close(self) -> None:
        self._con.close()

    def __enter__(self) -> "Memory":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ------------------------------------------------------------ summaries

    def remember_summary(self, session_id: str, lines: str | Sequence[str], *, ts: float | None = None) -> Summary:
        session_id = str(session_id).strip()
        if not session_id:
            raise ValueError("session_id is required")
        cleaned = _check_summary(lines)
        now = time.time() if ts is None else float(ts)
        with self._con:
            row = self._con.execute(
                "SELECT created_at FROM summaries WHERE session_id=?", (session_id,)
            ).fetchone()
            created = float(row["created_at"]) if row else now
            self._con.execute(
                """
                INSERT INTO summaries(session_id, lines, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET lines=excluded.lines, updated_at=excluded.updated_at
                """,
                (session_id, json.dumps(list(cleaned), ensure_ascii=False), created, now),
            )
            self._evict("summaries", "session_id", "updated_at", self.max_summaries)
        return Summary(session_id, cleaned, created, now)

    def recall_summary(self, session_id: str | None = None, *, query: str | None = None,
                       limit: int = 5) -> list[Summary]:
        sql = "SELECT session_id, lines, created_at, updated_at FROM summaries"
        clauses: list[str] = []
        args: list[Any] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            args.append(session_id)
        if query:
            clauses.append("lines LIKE ? ESCAPE '\\'")
            args.append(_like(query))
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY updated_at DESC, rowid DESC LIMIT ?"
        args.append(max(1, int(limit)))
        rows = self._con.execute(sql, args).fetchall()
        return [
            Summary(r["session_id"], tuple(json.loads(r["lines"])), float(r["created_at"]), float(r["updated_at"]))
            for r in rows
        ]

    # ----------------------------------------------------------------- pins

    def remember_pin(self, app: str, window: str, *, role: str, label: str = "",
                     path: Sequence[int] | str = (), rect: Sequence[int] = (0, 0, 0, 0),
                     ts: float | None = None) -> Pin:
        app = str(app).strip()
        window = str(window).strip()
        role = str(role).strip()
        if not app or not window or not role:
            raise ValueError("pin needs app, window, and role")
        if isinstance(path, str):
            path = json.loads(path) if path.strip().startswith("[") else tuple(int(x) for x in path.split(".") if x)
        path_t = tuple(int(p) for p in path)
        rect_t = tuple(int(v) for v in rect)
        if len(rect_t) != 4:
            raise ValueError("rect must be (x, y, w, h)")
        now = time.time() if ts is None else float(ts)
        key = (app, window, role, str(label), json.dumps(list(path_t)))
        with self._con:
            row = self._con.execute(
                "SELECT first_seen FROM pins WHERE app=? AND window=? AND role=? AND label=? AND path=?", key
            ).fetchone()
            first = float(row["first_seen"]) if row else now
            self._con.execute(
                """
                INSERT INTO pins(app, window, role, label, path, rect, first_seen, last_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(app, window, role, label, path) DO UPDATE SET
                    rect=excluded.rect, last_seen=excluded.last_seen
                """,
                (app, window, role, str(label), json.dumps(list(path_t)),
                 json.dumps(list(rect_t)), first, now),
            )
            self._evict("pins", "id", "last_seen", self.max_pins)
        return Pin(app, window, role, str(label), path_t, tuple(rect_t), first, now)  # type: ignore[arg-type]

    def lookup_pin(self, app: str, window: str, *, role: str | None = None,
                   label: str | None = None, touch: bool = True,
                   ts: float | None = None) -> Pin | None:
        sql = "SELECT * FROM pins WHERE app=? AND window=?"
        args: list[Any] = [str(app).strip(), str(window).strip()]
        if role is not None:
            sql += " AND role=?"
            args.append(str(role).strip())
        if label is not None:
            sql += " AND label=?"
            args.append(str(label))
        sql += " ORDER BY last_seen DESC, rowid DESC LIMIT 1"
        row = self._con.execute(sql, args).fetchone()
        if row is None:
            return None
        last = float(row["last_seen"])
        if touch:
            now = time.time() if ts is None else float(ts)
            if now > last:
                with self._con:
                    self._con.execute("UPDATE pins SET last_seen=? WHERE id=?", (now, row["id"]))
                last = now
        return Pin(
            row["app"], row["window"], row["role"], row["label"],
            tuple(json.loads(row["path"])), tuple(json.loads(row["rect"])),
            float(row["first_seen"]), last,
        )  # type: ignore[arg-type]

    def pins(self, app: str | None = None, *, window: str | None = None, limit: int = 50) -> list[Pin]:
        sql = "SELECT * FROM pins"
        clauses: list[str] = []
        args: list[Any] = []
        if app is not None:
            clauses.append("app = ?")
            args.append(str(app).strip())
        if window is not None:
            clauses.append("window = ?")
            args.append(str(window).strip())
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY last_seen DESC, rowid DESC LIMIT ?"
        args.append(max(1, int(limit)))
        return [
            Pin(r["app"], r["window"], r["role"], r["label"], tuple(json.loads(r["path"])),
                tuple(json.loads(r["rect"])), float(r["first_seen"]), float(r["last_seen"]))
            for r in self._con.execute(sql, args).fetchall()
        ]  # type: ignore[misc]

    # ---------------------------------------------------------------- flows

    def save_flow(self, name: str, *, app: str, states: Sequence[Any], transitions: Sequence[Any] = (),
                  preconditions: Sequence[str] | str = (), description: str = "",
                  ts: float | None = None) -> Flow:
        name = str(name).strip()
        app = str(app).strip()
        if not name or not app:
            raise ValueError("flow needs a name and an app")
        state_names, parsed = _check_flow(states, transitions)
        if isinstance(preconditions, str):
            preconditions = [preconditions]
        pre = tuple(str(p).strip() for p in preconditions if str(p).strip())
        now = time.time() if ts is None else float(ts)
        with self._con:
            row = self._con.execute("SELECT created_at FROM flows WHERE name=?", (name,)).fetchone()
            created = float(row["created_at"]) if row else now
            self._con.execute(
                """
                INSERT INTO flows(name, app, description, preconditions, states, transitions, uses, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    app=excluded.app, description=excluded.description,
                    preconditions=excluded.preconditions, states=excluded.states,
                    transitions=excluded.transitions, updated_at=excluded.updated_at
                """,
                (name, app, str(description),
                 json.dumps(list(pre), ensure_ascii=False),
                 json.dumps(list(state_names), ensure_ascii=False),
                 json.dumps([{"from": t.src, "to": t.dst, "action": t.action, "expect": list(t.expect)}
                             for t in parsed], ensure_ascii=False),
                 created, now),
            )
            self._evict("flows", "name", "updated_at", self.max_flows, order_extra="uses ASC, ")
        return Flow(name, app, str(description), pre, state_names, parsed, 0, created, now)

    def recall_flow(self, name: str | None = None, *, app: str | None = None, limit: int = 10,
                    touch: bool = True, ts: float | None = None) -> list[Flow]:
        sql = "SELECT * FROM flows"
        clauses: list[str] = []
        args: list[Any] = []
        if name is not None:
            clauses.append("name = ?")
            args.append(str(name).strip())
        if app is not None:
            clauses.append("app = ?")
            args.append(str(app).strip())
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        if name is not None:
            sql += " LIMIT 1"
        else:
            sql += " ORDER BY uses DESC, updated_at DESC LIMIT ?"
            args.append(max(1, int(limit)))
        rows = self._con.execute(sql, args).fetchall()
        flows = [self._flow_row(r) for r in rows]
        if touch and flows:
            now = time.time() if ts is None else float(ts)
            bumped: list[Flow] = []
            with self._con:
                for f in flows:
                    stamp = max(now, f.updated_at)
                    self._con.execute(
                        "UPDATE flows SET uses=uses+1, updated_at=? WHERE name=?", (stamp, f.name)
                    )
                    bumped.append(replace(f, uses=f.uses + 1, updated_at=stamp))
            flows = bumped
        return flows

    @staticmethod
    def _flow_row(r: sqlite3.Row) -> Flow:
        trs = tuple(
            Transition(t["from"], t["to"], str(t.get("action", "")), tuple(t.get("expect") or ()))
            for t in json.loads(r["transitions"])
        )
        return Flow(
            r["name"], r["app"], r["description"], tuple(json.loads(r["preconditions"])),
            tuple(json.loads(r["states"])), trs, int(r["uses"]),
            float(r["created_at"]), float(r["updated_at"]),
        )

    # -------------------------------------------------------------- eviction

    def _evict(self, table: str, key: str, recency: str, cap: int, order_extra: str = "") -> int:
        total = self._con.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
        excess = int(total) - int(cap)
        if excess <= 0:
            return 0
        cur = self._con.execute(
            f"DELETE FROM {table} WHERE {key} IN "
            f"(SELECT {key} FROM {table} ORDER BY {order_extra}{recency} ASC, rowid ASC LIMIT ?)",
            (excess,),
        )
        return cur.rowcount

    def counts(self) -> dict[str, int]:
        return {
            table: int(self._con.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"])
            for table in ("summaries", "pins", "flows")
        }

    # ---------------------------------------------------------- prompt block

    def memory_prefix(self, app: str | None = None, *, max_tokens: int = DEFAULT_PREFIX_TOKENS,
                      sessions: int = 3, pins: int = 8, flows: int = 5) -> str:
        if max_tokens <= 0:
            return ""
        candidates: list[tuple[str, str]] = []
        header = "# Skydive memory" + (f" (app: {app})" if app else "")
        candidates.append((header, header))

        summary_lines: list[str] = []
        for s in self.recall_summary(limit=sessions):
            joined = " / ".join(s.lines)
            summary_lines.append(f"- [{s.session_id}] {_clip(joined, 180)}")
        if summary_lines:
            candidates.append(("## Recent sessions", "## Recent sessions"))
            candidates.extend(("", line) for line in summary_lines[:sessions])

        pin_lines = [
            f"- {p.app}/{p.window} {p.role} {_clip(p.label, 48)!r} at {p.rect[0]},{p.rect[1]} {p.rect[2]}x{p.rect[3]}"
            for p in self.pins(app, limit=pins)
        ]
        if pin_lines:
            candidates.append(("## Pins", "## Pins"))
            candidates.extend(("", line) for line in pin_lines)

        flow_lines = []
        for f in self.recall_flow(app=app, limit=flows, touch=False):
            pre = "; ".join(f.preconditions) if f.preconditions else "none"
            chain = " > ".join(f.states)
            flow_lines.append(f"- {f.name!r} ({f.app}): pre {_clip(pre, 80)}; {_clip(chain, 120)}")
        if flow_lines:
            candidates.append(("## Flows", "## Flows"))
            candidates.extend(("", line) for line in flow_lines)

        return _pack(candidates, max_tokens)


def _clip(text: str, width: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


def _pack(candidates: list[tuple[str, str]], max_tokens: int) -> str:
    out: list[str] = []
    used = 0
    for _, line in candidates:
        sep = 1 if out else 0
        cost = estimate_tokens(line) + sep
        if used + cost <= max_tokens:
            out.append(line)
            used += cost
            continue
        room = max_tokens - used - sep
        if room < 8:
            break
        cut = line
        while cut and estimate_tokens(cut) + sep > max_tokens - used:
            cut = cut[:-1]
        cut = cut.rstrip()
        if cut:
            out.append(cut)
            used += estimate_tokens(cut) + sep
        break
    return "\n".join(out)


# ------------------------------------------------------------- module facade

_default: Memory | None = None


def default_memory() -> Memory:
    global _default
    path = default_db_path()
    if _default is None or _default.path != path:
        _default = Memory(path)
    return _default


def remember_summary(session_id: str, lines: str | Sequence[str], *, ts: float | None = None,
                     memory: Memory | None = None) -> Summary:
    return (memory or default_memory()).remember_summary(session_id, lines, ts=ts)


def recall_summary(session_id: str | None = None, *, query: str | None = None, limit: int = 5,
                   memory: Memory | None = None) -> list[Summary]:
    return (memory or default_memory()).recall_summary(session_id, query=query, limit=limit)


def remember_pin(app: str, window: str, *, role: str, label: str = "", path: Sequence[int] | str = (),
                 rect: Sequence[int] = (0, 0, 0, 0), ts: float | None = None,
                 memory: Memory | None = None) -> Pin:
    return (memory or default_memory()).remember_pin(
        app, window, role=role, label=label, path=path, rect=rect, ts=ts
    )


def lookup_pin(app: str, window: str, *, role: str | None = None, label: str | None = None,
               touch: bool = True, ts: float | None = None, memory: Memory | None = None) -> Pin | None:
    return (memory or default_memory()).lookup_pin(
        app, window, role=role, label=label, touch=touch, ts=ts
    )


def save_flow(name: str, *, app: str, states: Sequence[Any], transitions: Sequence[Any] = (),
              preconditions: Sequence[str] | str = (), description: str = "",
              ts: float | None = None, memory: Memory | None = None) -> Flow:
    return (memory or default_memory()).save_flow(
        name, app=app, states=states, transitions=transitions,
        preconditions=preconditions, description=description, ts=ts,
    )


def recall_flow(name: str | None = None, *, app: str | None = None, limit: int = 10,
                touch: bool = True, ts: float | None = None, memory: Memory | None = None) -> list[Flow]:
    return (memory or default_memory()).recall_flow(name, app=app, limit=limit, touch=touch, ts=ts)


def memory_prefix(app: str | None = None, *, max_tokens: int = DEFAULT_PREFIX_TOKENS,
                  memory: Memory | None = None) -> str:
    return (memory or default_memory()).memory_prefix(app, max_tokens=max_tokens)
