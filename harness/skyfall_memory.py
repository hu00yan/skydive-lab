"""Cross-session memory for the Skydive agent: tasks, prefs, summaries, pins, flows.

The loop (`skyfall_loop`) is stateless between runs. A second run of the same
task should not re-learn that the "Save" button lives in TextEdit's sheet at
role `button` label `Save`, nor re-discover that exporting a PDF means
Format -> Save as PDF. This module keeps that knowledge in one local sqlite
file with six collections:

    prefs       scope (global / app) -> key -> value, the user's standing
                preferences; always injected whole into the prompt block
    task_state  one row per session: goal, rules, plan revision, committed
                step, next hint and status, written on every verified step
                and on a replan/barge-in so a later step or a resumed run
                knows where the job stood
    task_items  named notes attached to a task session (bounded per session)
    summaries   one row per session: 3-5 lines on what was attempted, the
                outcome, and any user preference expressed
    pins        app/window -> element identity (role + label + path + rect)
                stamped with the last time the node was seen and verified;
                two consecutive misses tombstone a pin, and a TTL bounds reuse
    flows       a successful multi-step sequence, stored as a named state
                machine with preconditions

Every write bumps a single store revision (`revision()`), and every writer
may pass `base_revision` so a concurrent writer cannot silently clobber a
row it did not see (a stale base raises `RevisionConflict`).

Every collection is capped and evicts its least recent entry, so a long-lived
agent cannot grow the store without bound. `memory_prefix` turns the most
relevant entries into a short block of prompt text: it is budgeted in tokens
(estimated conservatively), ranked against an optional query, and never
clips a line mid-way or returns more than that budget.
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
DEFAULT_MAX_PREFS = 100
DEFAULT_MAX_TASKS = 50
MAX_TASK_ITEMS = 64
MAX_PREF_VALUE_CHARS = 160
PIN_TTL_S = 7 * 24 * 3600.0
PIN_TOMBSTONE_FAILS = 2
DEFAULT_PREFIX_TOKENS = 320

_TOKEN_RE = re.compile(
    r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]"      # CJK: one token per character
    r"|[A-Za-z0-9_]+"                                   # words, numbers, identifiers
    r"|[^\sA-Za-z0-9_\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]"  # punctuation
)
_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")


class RevisionConflict(RuntimeError):
    """A write carried a `base_revision` that is no longer the store's revision."""


def estimate_tokens(text: str) -> int:
    """Conservative token estimate: CJK characters and punctuation count singly."""
    return len(_TOKEN_RE.findall(text))


def _query_tokens(text: str) -> set[str]:
    low = str(text or "").lower()
    return set(_WORD_RE.findall(low)) | set(_CJK_RE.findall(low))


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
    verified_at: float = 0.0
    fails: int = 0

    @property
    def fresh_at(self) -> float:
        return self.verified_at if self.verified_at > 0 else self.last_seen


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
    fails: int = 0

    @property
    def fresh_at(self) -> float:
        return self.updated_at


@dataclass(frozen=True)
class Pref:
    scope: str
    key: str
    value: str
    source_session: str
    updated_at: float


@dataclass(frozen=True)
class TaskState:
    session_id: str
    goal: str
    rules: tuple[str, ...]
    plan_rev: int
    committed_step: int
    next_hint: str
    status: str
    created_at: float
    updated_at: float


@dataclass(frozen=True)
class TaskItem:
    id: str
    session_id: str
    kind: str
    body: str
    status: str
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


def _clip(text: str, width: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


# -------------------------------------------------------------------- store


class Memory:
    """One sqlite file holding prefs, task working memory, summaries, pins and flows."""

    def __init__(
        self,
        path: str | os.PathLike | None = None,
        *,
        max_summaries: int = DEFAULT_MAX_SUMMARIES,
        max_pins: int = DEFAULT_MAX_PINS,
        max_flows: int = DEFAULT_MAX_FLOWS,
        max_prefs: int = DEFAULT_MAX_PREFS,
        max_tasks: int = DEFAULT_MAX_TASKS,
    ):
        self.path = Path(path) if path is not None else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_summaries = max(1, int(max_summaries))
        self.max_pins = max(1, int(max_pins))
        self.max_flows = max(1, int(max_flows))
        self.max_prefs = max(1, int(max_prefs))
        self.max_tasks = max(1, int(max_tasks))
        self._con = sqlite3.connect(str(self.path), timeout=10.0)
        self._con.row_factory = sqlite3.Row
        self._migrate()

    def _migrate(self) -> None:
        with self._con:
            self._con.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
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
                    verified_at REAL NOT NULL DEFAULT 0,
                    fails INTEGER NOT NULL DEFAULT 0,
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
                    updated_at REAL NOT NULL,
                    fails INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS prefs (
                    scope TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    source_session TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (scope, key)
                );
                CREATE TABLE IF NOT EXISTS task_state (
                    session_id TEXT PRIMARY KEY,
                    goal TEXT NOT NULL DEFAULT '',
                    rules TEXT NOT NULL DEFAULT '[]',
                    plan_rev INTEGER NOT NULL DEFAULT 0,
                    committed_step INTEGER NOT NULL DEFAULT 0,
                    next_hint TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS task_items (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'note',
                    body TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS task_items_session ON task_items(session_id, updated_at);
                """
            )
            self._ensure_column("pins", "verified_at", "REAL NOT NULL DEFAULT 0")
            self._ensure_column("pins", "fails", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column("flows", "fails", "INTEGER NOT NULL DEFAULT 0")

    def _ensure_column(self, table: str, column: str, decl: str) -> None:
        cols = {row["name"] for row in self._con.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            self._con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    def close(self) -> None:
        self._con.close()

    def __enter__(self) -> "Memory":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ---------------------------------------------------------------- revision

    def revision(self) -> int:
        row = self._con.execute("SELECT value FROM meta WHERE key='rev'").fetchone()
        return int(row["value"]) if row else 0

    def _bump_rev(self) -> int:
        rev = self.revision() + 1
        with self._con:
            self._con.execute(
                "INSERT INTO meta(key, value) VALUES ('rev', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(rev),),
            )
        return rev

    def _require_revision(self, base_revision: int | None) -> None:
        if base_revision is None:
            return
        current = self.revision()
        if int(base_revision) != current:
            raise RevisionConflict(
                f"base_revision {base_revision} is stale; the store is at revision {current}"
            )

    # ------------------------------------------------------------ summaries

    def remember_summary(self, session_id: str, lines: str | Sequence[str], *, ts: float | None = None,
                         base_revision: int | None = None) -> Summary:
        session_id = str(session_id).strip()
        if not session_id:
            raise ValueError("session_id is required")
        cleaned = _check_summary(lines)
        now = time.time() if ts is None else float(ts)
        self._require_revision(base_revision)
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
        self._bump_rev()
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

    def search_summaries(self, query: str, *, limit: int = 3) -> list[Summary]:
        qt = _query_tokens(query)
        if not qt:
            return self.recall_summary(limit=limit)
        pool = self.recall_summary(limit=max(50, limit * 10))
        scored = []
        for i, s in enumerate(pool):
            score = len(qt & _query_tokens(" ".join(s.lines)))
            scored.append((score, -i, s))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [s for score, _, s in scored[:limit]]

    # ----------------------------------------------------------------- pins

    def remember_pin(self, app: str, window: str, *, role: str, label: str = "",
                     path: Sequence[int] | str = (), rect: Sequence[int] = (0, 0, 0, 0),
                     ts: float | None = None, base_revision: int | None = None) -> Pin:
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
        self._require_revision(base_revision)
        key = (app, window, role, str(label), json.dumps(list(path_t)))
        with self._con:
            row = self._con.execute(
                "SELECT first_seen FROM pins WHERE app=? AND window=? AND role=? AND label=? AND path=?", key
            ).fetchone()
            first = float(row["first_seen"]) if row else now
            self._con.execute(
                """
                INSERT INTO pins(app, window, role, label, path, rect, first_seen, last_seen, verified_at, fails)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                ON CONFLICT(app, window, role, label, path) DO UPDATE SET
                    rect=excluded.rect, last_seen=excluded.last_seen,
                    verified_at=excluded.verified_at, fails=0
                """,
                (app, window, role, str(label), json.dumps(list(path_t)),
                 json.dumps(list(rect_t)), first, now, now),
            )
            self._evict("pins", "id", "last_seen", self.max_pins)
        self._bump_rev()
        return Pin(app, window, role, str(label), path_t, tuple(rect_t), first, now, now, 0)  # type: ignore[arg-type]

    def record_pin_miss(self, app: str, window: str, *, role: str, label: str = "",
                        path: Sequence[int] | str = (), ts: float | None = None) -> int:
        """Count a failed reuse of a pin; at PIN_TOMBSTONE_FAILS it stops being returned."""
        if isinstance(path, str):
            path = json.loads(path) if path.strip().startswith("[") else tuple(int(x) for x in path.split(".") if x)
        path_t = tuple(int(p) for p in path)
        now = time.time() if ts is None else float(ts)
        with self._con:
            row = self._con.execute(
                "SELECT id, fails FROM pins WHERE app=? AND window=? AND role=? AND label=? AND path=?",
                (str(app).strip(), str(window).strip(), str(role).strip(), str(label), json.dumps(list(path_t))),
            ).fetchone()
            if row is None:
                return 0
            fails = int(row["fails"]) + 1
            self._con.execute("UPDATE pins SET fails=?, last_seen=last_seen WHERE id=?", (fails, row["id"]))
        self._bump_rev()
        return fails

    def lookup_pin(self, app: str, window: str, *, role: str | None = None,
                   label: str | None = None, touch: bool = True,
                   ts: float | None = None, max_age: float | None = None,
                   now: float | None = None, include_failed: bool = False) -> Pin | None:
        sql = "SELECT * FROM pins WHERE app=? AND window=?"
        args: list[Any] = [str(app).strip(), str(window).strip()]
        if role is not None:
            sql += " AND role=?"
            args.append(str(role).strip())
        if label is not None:
            sql += " AND label=?"
            args.append(str(label))
        if not include_failed:
            sql += " AND fails < ?"
            args.append(PIN_TOMBSTONE_FAILS)
        if max_age is not None:
            sql += " AND (? - (CASE WHEN verified_at > 0 THEN verified_at ELSE last_seen END)) <= ?"
            stamp = time.time() if now is None else float(now)
            args.extend([stamp, float(max_age)])
        sql += " ORDER BY last_seen DESC, rowid DESC LIMIT 1"
        row = self._con.execute(sql, args).fetchone()
        if row is None:
            return None
        last = float(row["last_seen"])
        if touch:
            now_ts = time.time() if ts is None else float(ts)
            if now_ts > last:
                with self._con:
                    self._con.execute("UPDATE pins SET last_seen=? WHERE id=?", (now_ts, row["id"]))
                last = now_ts
        return Pin(
            row["app"], row["window"], row["role"], row["label"],
            tuple(json.loads(row["path"])), tuple(json.loads(row["rect"])),
            float(row["first_seen"]), last,
            float(row["verified_at"]), int(row["fails"]),
        )  # type: ignore[arg-type]

    def pins(self, app: str | None = None, *, window: str | None = None, limit: int = 50,
             max_age: float | None = None, now: float | None = None,
             include_failed: bool = False) -> list[Pin]:
        sql = "SELECT * FROM pins"
        clauses: list[str] = []
        args: list[Any] = []
        if app is not None:
            clauses.append("app = ?")
            args.append(str(app).strip())
        if window is not None:
            clauses.append("window = ?")
            args.append(str(window).strip())
        if not include_failed:
            clauses.append("fails < ?")
            args.append(PIN_TOMBSTONE_FAILS)
        if max_age is not None:
            clauses.append("(? - (CASE WHEN verified_at > 0 THEN verified_at ELSE last_seen END)) <= ?")
            stamp = time.time() if now is None else float(now)
            args.extend([stamp, float(max_age)])
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY last_seen DESC, rowid DESC LIMIT ?"
        args.append(max(1, int(limit)))
        return [
            Pin(r["app"], r["window"], r["role"], r["label"], tuple(json.loads(r["path"])),
                tuple(json.loads(r["rect"])), float(r["first_seen"]), float(r["last_seen"]),
                float(r["verified_at"]), int(r["fails"]))
            for r in self._con.execute(sql, args).fetchall()
        ]  # type: ignore[misc]

    def search_pins(self, app: str | None = None, query: str = "", *, window: str | None = None,
                    limit: int = 8, max_age: float | None = None, now: float | None = None) -> list[Pin]:
        pool = self.pins(app, window=window, limit=max(50, limit * 10), max_age=max_age, now=now)
        qt = _query_tokens(query)
        if not qt:
            return pool[:limit]
        scored = []
        for i, p in enumerate(pool):
            score = len(qt & _query_tokens(f"{p.window} {p.role} {p.label}"))
            scored.append((score, -i, p))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [p for _, _, p in scored[:limit]]

    # ---------------------------------------------------------------- flows

    def save_flow(self, name: str, *, app: str, states: Sequence[Any], transitions: Sequence[Any] = (),
                  preconditions: Sequence[str] | str = (), description: str = "",
                  ts: float | None = None, base_revision: int | None = None) -> Flow:
        name = str(name).strip()
        app = str(app).strip()
        if not name or not app:
            raise ValueError("flow needs a name and an app")
        state_names, parsed = _check_flow(states, transitions)
        if isinstance(preconditions, str):
            preconditions = [preconditions]
        pre = tuple(str(p).strip() for p in preconditions if str(p).strip())
        now = time.time() if ts is None else float(ts)
        self._require_revision(base_revision)
        with self._con:
            row = self._con.execute("SELECT created_at FROM flows WHERE name=?", (name,)).fetchone()
            created = float(row["created_at"]) if row else now
            self._con.execute(
                """
                INSERT INTO flows(name, app, description, preconditions, states, transitions, uses,
                                  created_at, updated_at, fails)
                VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, 0)
                ON CONFLICT(name) DO UPDATE SET
                    app=excluded.app, description=excluded.description,
                    preconditions=excluded.preconditions, states=excluded.states,
                    transitions=excluded.transitions, updated_at=excluded.updated_at, fails=0
                """,
                (name, app, str(description),
                 json.dumps(list(pre), ensure_ascii=False),
                 json.dumps(list(state_names), ensure_ascii=False),
                 json.dumps([{"from": t.src, "to": t.dst, "action": t.action, "expect": list(t.expect)}
                             for t in parsed], ensure_ascii=False),
                 created, now),
            )
            self._evict("flows", "name", "updated_at", self.max_flows, order_extra="uses ASC, ")
        self._bump_rev()
        return Flow(name, app, str(description), pre, state_names, parsed, 0, created, now, 0)

    def record_flow_miss(self, name: str, ts: float | None = None) -> int:
        with self._con:
            row = self._con.execute("SELECT fails FROM flows WHERE name=?", (str(name).strip(),)).fetchone()
            if row is None:
                return 0
            fails = int(row["fails"]) + 1
            self._con.execute("UPDATE flows SET fails=? WHERE name=?", (fails, str(name).strip()))
        self._bump_rev()
        return fails

    def recall_flow(self, name: str | None = None, *, app: str | None = None, limit: int = 10,
                    touch: bool = True, ts: float | None = None, query: str | None = None,
                    max_age: float | None = None, now: float | None = None,
                    include_failed: bool = False) -> list[Flow]:
        sql = "SELECT * FROM flows"
        clauses: list[str] = []
        args: list[Any] = []
        if name is not None:
            clauses.append("name = ?")
            args.append(str(name).strip())
        if app is not None:
            clauses.append("app = ?")
            args.append(str(app).strip())
        if not include_failed:
            clauses.append("fails < ?")
            args.append(PIN_TOMBSTONE_FAILS)
        if max_age is not None:
            clauses.append("(? - updated_at) <= ?")
            stamp = time.time() if now is None else float(now)
            args.extend([stamp, float(max_age)])
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        if name is not None:
            sql += " LIMIT 1"
        elif query is None:
            sql += " ORDER BY uses DESC, updated_at DESC LIMIT ?"
            args.append(max(1, int(limit)))
        else:
            sql += " ORDER BY uses DESC, updated_at DESC LIMIT ?"
            args.append(max(50, int(limit) * 10))
        rows = self._con.execute(sql, args).fetchall()
        flows = [self._flow_row(r) for r in rows]
        if query is not None and name is None:
            qt = _query_tokens(query)
            if qt:
                scored = []
                for i, f in enumerate(flows):
                    hay = _query_tokens(f"{f.name} {f.description} {' '.join(f.states)} {' '.join(f.preconditions)}")
                    scored.append((len(qt & hay), f.uses, -i, f))
                scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
                flows = [f for _, _, _, f in scored[: max(1, int(limit))]]
            else:
                flows = flows[: max(1, int(limit))]
        if touch and flows:
            now_ts = time.time() if ts is None else float(ts)
            bumped: list[Flow] = []
            with self._con:
                for f in flows:
                    stamp = max(now_ts, f.updated_at)
                    self._con.execute(
                        "UPDATE flows SET uses=uses+1, updated_at=? WHERE name=?", (stamp, f.name)
                    )
                    bumped.append(replace(f, uses=f.uses + 1, updated_at=stamp))
                self._evict("flows", "name", "updated_at", self.max_flows, order_extra="uses ASC, ")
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
            float(r["created_at"]), float(r["updated_at"]), int(r["fails"]),
        )

    # ---------------------------------------------------------------- prefs

    def set_pref(self, key: str, value: str, *, scope: str = "global", source_session: str = "",
                 ts: float | None = None, base_revision: int | None = None) -> Pref:
        key = str(key).strip()
        scope = str(scope).strip() or "global"
        value = " ".join(str(value).split())
        if not key or not value:
            raise ValueError("a preference needs a key and a value")
        if len(value) > MAX_PREF_VALUE_CHARS:
            value = value[: MAX_PREF_VALUE_CHARS - 1].rstrip() + "…"
        now = time.time() if ts is None else float(ts)
        self._require_revision(base_revision)
        with self._con:
            self._con.execute(
                """
                INSERT INTO prefs(scope, key, value, source_session, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(scope, key) DO UPDATE SET
                    value=excluded.value, source_session=excluded.source_session,
                    updated_at=excluded.updated_at
                """,
                (scope, key, value, str(source_session), now),
            )
            self._evict("prefs", "rowid", "updated_at", self.max_prefs)
        self._bump_rev()
        return Pref(scope, key, value, str(source_session), now)

    def recall_prefs(self, scope: str | None = None, *, app: str | None = None, limit: int = 8,
                     now: float | None = None, max_age: float | None = None) -> list[Pref]:
        scopes: list[str] = []
        if scope is not None:
            scopes = [str(scope).strip()]
        elif app is not None:
            scopes = ["global", str(app).strip()]
        sql = "SELECT * FROM prefs"
        clauses: list[str] = []
        args: list[Any] = []
        if scopes:
            clauses.append("scope IN (%s)" % ",".join("?" for _ in scopes))
            args.extend(scopes)
        if max_age is not None:
            clauses.append("(? - updated_at) <= ?")
            args.extend([time.time() if now is None else float(now), float(max_age)])
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY CASE WHEN scope='global' THEN 0 ELSE 1 END, updated_at DESC, rowid DESC LIMIT ?"
        args.append(max(1, int(limit)))
        return [
            Pref(r["scope"], r["key"], r["value"], r["source_session"], float(r["updated_at"]))
            for r in self._con.execute(sql, args).fetchall()
        ]

    def forget_pref(self, key: str, scope: str = "global") -> bool:
        with self._con:
            cur = self._con.execute(
                "DELETE FROM prefs WHERE scope=? AND key=?", (str(scope).strip(), str(key).strip())
            )
        if cur.rowcount:
            self._bump_rev()
        return bool(cur.rowcount)

    # ------------------------------------------------------------ task state

    def save_task(self, session_id: str, *, goal: str | None = None, rules: Sequence[str] | str | None = None,
                  plan_rev: int | None = None, committed_step: int | None = None,
                  next_hint: str | None = None, status: str | None = None,
                  ts: float | None = None, base_revision: int | None = None) -> TaskState:
        session_id = str(session_id).strip()
        if not session_id:
            raise ValueError("session_id is required")
        now = time.time() if ts is None else float(ts)
        self._require_revision(base_revision)
        with self._con:
            row = self._con.execute(
                "SELECT * FROM task_state WHERE session_id=?", (session_id,)
            ).fetchone()
            created = float(row["created_at"]) if row else now
            cur = self._task_row(row) if row else TaskState(
                session_id, "", (), 0, 0, "", "active", now, now)
            if rules is None:
                new_rules = cur.rules
            elif isinstance(rules, str):
                new_rules = tuple(p.strip() for p in rules.splitlines() if p.strip())
            else:
                new_rules = tuple(str(p).strip() for p in rules if str(p).strip())
            state = TaskState(
                session_id=session_id,
                goal=cur.goal if goal is None else str(goal),
                rules=new_rules,
                plan_rev=cur.plan_rev if plan_rev is None else max(int(plan_rev), 0),
                committed_step=cur.committed_step if committed_step is None
                else max(int(committed_step), cur.committed_step),
                next_hint=cur.next_hint if next_hint is None else str(next_hint),
                status=cur.status if status is None else (str(status).strip() or "active"),
                created_at=created,
                updated_at=now,
            )
            self._con.execute(
                """
                INSERT INTO task_state(session_id, goal, rules, plan_rev, committed_step,
                                       next_hint, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    goal=excluded.goal, rules=excluded.rules, plan_rev=excluded.plan_rev,
                    committed_step=excluded.committed_step, next_hint=excluded.next_hint,
                    status=excluded.status, updated_at=excluded.updated_at
                """,
                (state.session_id, state.goal, json.dumps(list(state.rules), ensure_ascii=False),
                 state.plan_rev, state.committed_step, state.next_hint, state.status,
                 state.created_at, state.updated_at),
            )
            self._evict("task_state", "session_id", "updated_at", self.max_tasks)
        self._bump_rev()
        return state

    def commit_step(self, session_id: str, step: int, *, plan_rev: int | None = None,
                    next_hint: str | None = None, ts: float | None = None) -> TaskState:
        return self.save_task(session_id, committed_step=step, plan_rev=plan_rev,
                              next_hint=next_hint, ts=ts)

    def recall_task(self, session_id: str) -> TaskState | None:
        row = self._con.execute(
            "SELECT * FROM task_state WHERE session_id=?", (str(session_id).strip(),)
        ).fetchone()
        return self._task_row(row) if row else None

    def tasks(self, limit: int = 20) -> list[TaskState]:
        rows = self._con.execute(
            "SELECT * FROM task_state ORDER BY updated_at DESC, rowid DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
        return [self._task_row(r) for r in rows]

    @staticmethod
    def _task_row(r: sqlite3.Row) -> TaskState:
        return TaskState(
            r["session_id"], r["goal"], tuple(json.loads(r["rules"])), int(r["plan_rev"]),
            int(r["committed_step"]), r["next_hint"], r["status"],
            float(r["created_at"]), float(r["updated_at"]),
        )

    def add_task_item(self, session_id: str, item_id: str, kind: str, body: str,
                      status: str = "open", ts: float | None = None,
                      base_revision: int | None = None) -> TaskItem:
        session_id = str(session_id).strip()
        item_id = str(item_id).strip()
        body = str(body).strip()
        if not session_id or not item_id or not body:
            raise ValueError("a task item needs session_id, item_id and body")
        now = time.time() if ts is None else float(ts)
        self._require_revision(base_revision)
        with self._con:
            self._con.execute(
                """
                INSERT INTO task_items(id, session_id, kind, body, status, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    session_id=excluded.session_id, kind=excluded.kind, body=excluded.body,
                    status=excluded.status, updated_at=excluded.updated_at
                """,
                (item_id, session_id, str(kind).strip() or "note", body,
                 str(status).strip() or "open", now),
            )
            self._evict(
                "task_items", "id", "updated_at", MAX_TASK_ITEMS,
                where=f"session_id = '{session_id.replace(chr(39), chr(39) * 2)}'",
            )
        self._bump_rev()
        return TaskItem(item_id, session_id, str(kind).strip() or "note", body,
                        str(status).strip() or "open", now)

    def update_task_item(self, item_id: str, *, status: str | None = None, body: str | None = None,
                         ts: float | None = None) -> TaskItem | None:
        row = self._con.execute("SELECT * FROM task_items WHERE id=?", (str(item_id).strip(),)).fetchone()
        if row is None:
            return None
        now = time.time() if ts is None else float(ts)
        new_status = row["status"] if status is None else (str(status).strip() or row["status"])
        new_body = row["body"] if body is None else str(body).strip()
        with self._con:
            self._con.execute(
                "UPDATE task_items SET status=?, body=?, updated_at=? WHERE id=?",
                (new_status, new_body, now, row["id"]),
            )
        self._bump_rev()
        return TaskItem(row["id"], row["session_id"], row["kind"], new_body, new_status, now)

    def task_items(self, session_id: str, *, status: str | None = None, limit: int = 32) -> list[TaskItem]:
        sql = "SELECT * FROM task_items WHERE session_id=?"
        args: list[Any] = [str(session_id).strip()]
        if status is not None:
            sql += " AND status=?"
            args.append(str(status).strip())
        sql += " ORDER BY updated_at DESC, rowid DESC LIMIT ?"
        args.append(max(1, int(limit)))
        return [
            TaskItem(r["id"], r["session_id"], r["kind"], r["body"], r["status"], float(r["updated_at"]))
            for r in self._con.execute(sql, args).fetchall()
        ]

    def delete_task(self, session_id: str) -> None:
        session_id = str(session_id).strip()
        with self._con:
            self._con.execute("DELETE FROM task_items WHERE session_id=?", (session_id,))
            self._con.execute("DELETE FROM task_state WHERE session_id=?", (session_id,))
        self._bump_rev()

    # -------------------------------------------------------------- eviction

    def _evict(self, table: str, key: str, recency: str, cap: int, order_extra: str = "",
               where: str = "") -> int:
        clause = f" WHERE {where}" if where else ""
        total = self._con.execute(f"SELECT COUNT(*) AS n FROM {table}{clause}").fetchone()["n"]
        excess = int(total) - int(cap)
        if excess <= 0:
            return 0
        suffix = clause
        cur = self._con.execute(
            f"DELETE FROM {table} WHERE {key} IN "
            f"(SELECT {key} FROM {table}{suffix} ORDER BY {order_extra}{recency} ASC, rowid ASC LIMIT ?)",
            (excess,),
        )
        return cur.rowcount

    def counts(self) -> dict[str, int]:
        out = {}
        for table in ("summaries", "pins", "flows", "prefs", "task_state", "task_items"):
            out[table] = int(self._con.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"])
        return out

    # ---------------------------------------------------------- prompt block

    def memory_prefix(self, app: str | None = None, *, max_tokens: int = DEFAULT_PREFIX_TOKENS,
                      sessions: int = 3, pins: int = 8, flows: int = 5, query: str | None = None,
                      session_id: str | None = None) -> str:
        """Prompt block: header, prefs, task, sessions, pins, flows (in that priority).

        Lines are packed whole: a line is included only if it fits the budget,
        and lines are never clipped mid-line. The prefs section comes first so
        standing preferences survive a tight budget.
        """
        if max_tokens <= 0:
            return ""
        header = "# Skydive memory" + (f" (app: {app})" if app else "")
        sections: list[tuple[str, list[str]]] = []

        pref_rows = self.recall_prefs(app=app, limit=8)
        if pref_rows:
            sections.append((
                "## Prefs",
                [f"- [{p.scope}] {p.key}: {_clip(p.value, MAX_PREF_VALUE_CHARS)}" for p in pref_rows],
            ))

        if session_id is not None:
            state = self.recall_task(session_id)
            if state is not None:
                lines = [f"- goal: {_clip(state.goal or 'none', 160)}"]
                if state.rules:
                    lines.append(f"- rules: {_clip('; '.join(state.rules), 160)}")
                progress = (f"- plan rev {state.plan_rev}, committed step {state.committed_step}, "
                            f"status {state.status}")
                if state.next_hint:
                    progress += f", next: {_clip(state.next_hint, 120)}"
                lines.append(progress)
                for item in self.task_items(session_id, limit=8):
                    lines.append(f"- [{item.status}] {item.kind}: {_clip(item.body, 120)}")
                sections.append(("## Task", lines))

        summary_src = (self.search_summaries(query, limit=sessions) if query
                       else self.recall_summary(limit=sessions))
        summary_lines = [
            f"- [{s.session_id}] {_clip(' / '.join(s.lines), 180)}" for s in summary_src
        ]
        if summary_lines:
            sections.append(("## Recent sessions", summary_lines))

        pin_src = (self.search_pins(app, query, limit=pins) if query
                   else self.pins(app, limit=pins))
        pin_lines = [
            f"- {p.app}/{p.window} {p.role} {_clip(p.label, 48)!r} at {p.rect[0]},{p.rect[1]} {p.rect[2]}x{p.rect[3]}"
            for p in pin_src
        ]
        if pin_lines:
            sections.append(("## Pins", pin_lines))

        flow_src = self.recall_flow(app=app, limit=flows, touch=False, query=query)
        flow_lines = []
        for f in flow_src:
            pre = "; ".join(f.preconditions) if f.preconditions else "none"
            chain = " > ".join(f.states)
            flow_lines.append(f"- {f.name!r} ({f.app}): pre {_clip(pre, 80)}; {_clip(chain, 120)}")
        if flow_lines:
            sections.append(("## Flows", flow_lines))

        return _pack_sections(header, sections, max_tokens)


def _pack_sections(header: str, sections: list[tuple[str, list[str]]], max_tokens: int) -> str:
    """Whole-line, whole-budget packing. Never clips a line or exceeds the budget."""
    out: list[str] = []
    used = 0
    header_cost = estimate_tokens(header)
    if header_cost <= max_tokens:
        out.append(header)
        used = header_cost
    for name, lines in sections:
        if not lines:
            continue
        name_cost = estimate_tokens(name)
        taken: list[str] = []
        added = 0
        for line in lines:
            cost = estimate_tokens(line) + 1
            if used + name_cost + added + cost <= max_tokens:
                taken.append(line)
                added += cost
        if taken:
            out.append(name)
            out.extend(taken)
            used += name_cost + added
    return "\n".join(out)


def _pack(candidates: list[tuple[str, str]], max_tokens: int) -> str:
    """Whole-line packing over (key, line) pairs; kept for callers of the old helper."""
    out: list[str] = []
    used = 0
    for _, line in candidates:
        cost = estimate_tokens(line) + 1
        if used + cost <= max_tokens:
            out.append(line)
            used += cost
    return "\n".join(out)


# ------------------------------------------------------------- module facade

_default: Memory | None = None


def default_memory() -> Memory:
    global _default
    path = default_db_path()
    if _default is None or _default.path != path:
        _default = Memory(path)
    return _default


def revision(memory: Memory | None = None) -> int:
    return (memory or default_memory()).revision()


def remember_summary(session_id: str, lines: str | Sequence[str], *, ts: float | None = None,
                     base_revision: int | None = None, memory: Memory | None = None) -> Summary:
    return (memory or default_memory()).remember_summary(session_id, lines, ts=ts,
                                                         base_revision=base_revision)


def recall_summary(session_id: str | None = None, *, query: str | None = None, limit: int = 5,
                   memory: Memory | None = None) -> list[Summary]:
    return (memory or default_memory()).recall_summary(session_id, query=query, limit=limit)


def remember_pin(app: str, window: str, *, role: str, label: str = "", path: Sequence[int] | str = (),
                 rect: Sequence[int] = (0, 0, 0, 0), ts: float | None = None,
                 base_revision: int | None = None, memory: Memory | None = None) -> Pin:
    return (memory or default_memory()).remember_pin(
        app, window, role=role, label=label, path=path, rect=rect, ts=ts,
        base_revision=base_revision,
    )


def record_pin_miss(app: str, window: str, *, role: str, label: str = "",
                    path: Sequence[int] | str = (), ts: float | None = None,
                    memory: Memory | None = None) -> int:
    return (memory or default_memory()).record_pin_miss(app, window, role=role, label=label,
                                                        path=path, ts=ts)


def lookup_pin(app: str, window: str, *, role: str | None = None, label: str | None = None,
               touch: bool = True, ts: float | None = None, max_age: float | None = None,
               now: float | None = None, memory: Memory | None = None) -> Pin | None:
    return (memory or default_memory()).lookup_pin(
        app, window, role=role, label=label, touch=touch, ts=ts, max_age=max_age, now=now
    )


def save_flow(name: str, *, app: str, states: Sequence[Any], transitions: Sequence[Any] = (),
              preconditions: Sequence[str] | str = (), description: str = "",
              ts: float | None = None, base_revision: int | None = None,
              memory: Memory | None = None) -> Flow:
    return (memory or default_memory()).save_flow(
        name, app=app, states=states, transitions=transitions,
        preconditions=preconditions, description=description, ts=ts,
        base_revision=base_revision,
    )


def recall_flow(name: str | None = None, *, app: str | None = None, limit: int = 10,
                touch: bool = True, ts: float | None = None, query: str | None = None,
                max_age: float | None = None, now: float | None = None,
                memory: Memory | None = None) -> list[Flow]:
    return (memory or default_memory()).recall_flow(
        name, app=app, limit=limit, touch=touch, ts=ts, query=query,
        max_age=max_age, now=now,
    )


def set_pref(key: str, value: str, *, scope: str = "global", source_session: str = "",
             ts: float | None = None, base_revision: int | None = None,
             memory: Memory | None = None) -> Pref:
    return (memory or default_memory()).set_pref(
        key, value, scope=scope, source_session=source_session, ts=ts,
        base_revision=base_revision,
    )


def recall_prefs(scope: str | None = None, *, app: str | None = None, limit: int = 8,
                 memory: Memory | None = None) -> list[Pref]:
    return (memory or default_memory()).recall_prefs(scope, app=app, limit=limit)


def save_task(session_id: str, *, goal: str | None = None, rules: Sequence[str] | str | None = None,
              plan_rev: int | None = None, committed_step: int | None = None,
              next_hint: str | None = None, status: str | None = None, ts: float | None = None,
              base_revision: int | None = None, memory: Memory | None = None) -> TaskState:
    return (memory or default_memory()).save_task(
        session_id, goal=goal, rules=rules, plan_rev=plan_rev,
        committed_step=committed_step, next_hint=next_hint, status=status,
        ts=ts, base_revision=base_revision,
    )


def recall_task(session_id: str, memory: Memory | None = None) -> TaskState | None:
    return (memory or default_memory()).recall_task(session_id)


def add_task_item(session_id: str, item_id: str, kind: str, body: str, status: str = "open",
                  ts: float | None = None, memory: Memory | None = None) -> TaskItem:
    return (memory or default_memory()).add_task_item(
        session_id, item_id, kind, body, status=status, ts=ts,
    )


def task_items(session_id: str, *, status: str | None = None, limit: int = 32,
               memory: Memory | None = None) -> list[TaskItem]:
    return (memory or default_memory()).task_items(session_id, status=status, limit=limit)


def memory_prefix(app: str | None = None, *, max_tokens: int = DEFAULT_PREFIX_TOKENS,
                  query: str | None = None, session_id: str | None = None,
                  memory: Memory | None = None) -> str:
    return (memory or default_memory()).memory_prefix(
        app, max_tokens=max_tokens, query=query, session_id=session_id
    )
