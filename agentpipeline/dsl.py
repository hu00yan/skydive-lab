"""Line DSL: streaming parse + execute-while-decoding.

The point of a 4-word grammar instead of JSON tool calls is that the first
action can execute while the model is still writing the rest. A streaming
parser turns tokens into executable primitives with no trailing-brace wait.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

COMMANDS = {"click", "dclick", "drag", "scroll", "type", "key", "hover",
            "overlay", "inspect", "wait", "nack", "done", "think"}


@dataclass
class Command:
    seq: str
    verb: str
    args: list[str]
    at_ns: int
    raw: str


@dataclass
class StreamParser:
    """Incremental parser: feed arbitrary token chunks, get whole commands."""

    seq: str = ""
    _buf: str = ""
    _seen_begin: bool = False
    _closed: bool = False
    errors: list[str] = field(default_factory=list)

    def feed(self, chunk: str) -> list[Command]:
        self._buf += chunk
        out: list[Command] = []
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            cmd = self._parse_line(line.strip())
            if cmd is not None:
                out.append(cmd)
        return out

    def close(self) -> list[Command]:
        out: list[Command] = []
        if self._buf.strip():
            cmd = self._parse_line(self._buf.strip())
            if cmd is not None:
                out.append(cmd)
            self._buf = ""
        self._closed = True
        return out

    def _parse_line(self, line: str) -> Command | None:
        if not line:
            return None
        parts = line.split(" ", 1)
        head = parts[0]
        rest = parts[1] if len(parts) > 1 else ""
        if head == "begin":
            self.seq = rest.strip()
            self._seen_begin = True
            return None
        if head in ("ready", "cancelled"):
            self._closed = True
            return Command(self.seq, head, [], time.time_ns(), line)
        prefixed = False
        if head in ("act", "delta"):
            sub = rest.split(" ", 1)
            head = sub[0]
            rest = sub[1] if len(sub) > 1 else ""
            prefixed = True
        if head in COMMANDS:
            if not self._seen_begin:
                self.errors.append("command before begin")
            return Command(self.seq, head, _split_args(rest), time.time_ns(), line)
        self.errors.append(f"unknown verb {head!r}" if prefixed
                           else f"unknown line {line!r}")
        return None


def _split_args(s: str) -> list[str]:
    """Whitespace split, keeping quoted spans and (x, y) pairs intact."""
    out, buf, quote = [], "", None
    for ch in s:
        if quote:
            buf += ch
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf += ch
        elif ch.isspace():
            if buf:
                out.append(buf)
                buf = ""
        else:
            buf += ch
    if buf:
        out.append(buf)
    return [a.strip("\"'") for a in out]


@dataclass
class Interpreter:
    """Executes commands as they decode, with pacing and freshness guards."""

    min_click_gap_ms: int = 60
    stale_after_ms: int = 1200
    dry_run: bool = True
    _last_click_ns: int = 0
    _last_frame_ns: int = 0
    executed: list[tuple[int, str, str]] = field(default_factory=list)
    nacks: int = 0
    first_action_ns: int | None = None

    def new_frame(self) -> None:
        self._last_frame_ns = time.time_ns()

    def nack(self, reason: str = "user interrupt") -> None:
        self.nacks += 1
        self.executed.append((time.time_ns(), "nack", reason))

    def apply(self, cmd: Command) -> str:
        now = time.time_ns()
        if cmd.verb in ("ready", "done"):
            return "closed"
        if cmd.verb == "nack":
            self.nack()
            return "nack"
        if self._last_frame_ns and (now - self._last_frame_ns) / 1e6 > self.stale_after_ms:
            self.nack("stale_context")
            return "nack"
        if cmd.verb in ("click", "dclick", "drag"):
            gap_ms = (now - self._last_click_ns) / 1e6
            self._last_click_ns = now
            if self.first_action_ns is None:
                self.first_action_ns = now
            return "paced" if gap_ms >= self.min_click_gap_ms else "coalesced"
        if self.first_action_ns is None:
            self.first_action_ns = now
        self.executed.append((now, cmd.verb, " ".join(cmd.args)))
        return "ok"
