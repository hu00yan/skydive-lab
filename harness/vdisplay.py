"""Virtual displays and ScreenCaptureKit shots, as measured tools.

Two host capabilities live here, both built on demand from the small native
sources next to this file (clang for `vdisplay.m`, swiftc for
`sck_probe.swift`, cached under ~/.capy/work/vdisplay):

* `VirtualDisplay` creates a headless CGVirtualDisplay head (macOS 13+, the
  private class BetterDisplay and friends use), holds it for a bounded time,
  and tears it down when the `with` block exits. `list_displays()` shows what
  the window server sees right now.
* `sck_list()` / `sck_capture_display()` / `sck_capture_window()` talk to
  ScreenCaptureKit directly, so a shot can be scoped to one display or one
  window by id without touching the pointer or the frontmost app.

Nothing here posts input events; the routing rule in `choose_mode` is a pure
function over observed facts, unit-tested against a fake host.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
BIN_DIR = Path(os.environ.get("SKYDIVE_VDISPLAY_DIR",
                              Path.home() / ".capy" / "work" / "vdisplay"))

VDISPLAY_SRC = HERE / "vdisplay.m"
SCK_SRC = HERE / "sck_probe.swift"


def _binary(name: str, build: list[str], src: Path) -> Path:
    """Compile `src` to BIN_DIR/name when missing or older than the source."""
    out = BIN_DIR / name
    try:
        fresh = out.exists() and out.stat().st_mtime >= src.stat().st_mtime
    except OSError:
        fresh = False
    if fresh:
        return out
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    subprocess.run(build, check=True, capture_output=True, timeout=120)
    return out


def vdisplay_bin() -> Path:
    out = BIN_DIR / "vdisplay"
    return _binary("vdisplay",
                   ["clang", "-fobjc-arc", "-framework", "Foundation", "-framework",
                    "AppKit", "-framework", "CoreGraphics", str(VDISPLAY_SRC), "-o", str(out)],
                   VDISPLAY_SRC)


def sck_bin() -> Path:
    out = BIN_DIR / "sck_probe"
    return _binary("sck_probe",
                   ["swiftc", "-O", "-framework", "ScreenCaptureKit", "-framework",
                    "CoreGraphics", "-framework", "ImageIO", str(SCK_SRC), "-o", str(out)],
                   SCK_SRC)


def _run_json(binary: Path, args: list[str], timeout: float = 30.0) -> dict:
    proc = subprocess.run([str(binary), *args], capture_output=True, text=True, timeout=timeout)
    line = next((ln for ln in proc.stdout.splitlines() if ln.strip().startswith("{")), "")
    if not line:
        raise RuntimeError(f"{binary.name} {args} produced no JSON (rc={proc.returncode}): "
                           f"{proc.stderr.strip()[:200]}")
    out = json.loads(line)
    out.setdefault("rc", proc.returncode)
    return out


def list_displays() -> list[dict]:
    """Online displays via CGGetOnlineDisplayList, with NSScreen names/scales."""
    data = _run_json(vdisplay_bin(), ["list"])
    return list(data.get("displays") or [])


def sck_list() -> dict:
    """ScreenCaptureKit's view: shareable displays and windows."""
    return _run_json(sck_bin(), ["list"], timeout=30)


def sck_capture_display(display_id: int, out: Path) -> dict:
    return _run_json(sck_bin(), ["display", str(int(display_id)), str(out)], timeout=40)


def sck_capture_window(window_id: int, out: Path) -> dict:
    return _run_json(sck_bin(), ["window", str(int(window_id)), str(out)], timeout=40)


@dataclass
class VDisplayInfo:
    display_id: int
    apply_rc: int
    width: int
    height: int
    hidpi: bool
    name: str
    applied: bool = False
    creation_ms: float = 0.0
    online_count: int | None = None
    online: bool = False
    events: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"display_id": self.display_id, "apply_rc": self.apply_rc,
                "applied": self.applied,
                "width": self.width, "height": self.height, "hidpi": self.hidpi,
                "name": self.name, "creation_ms": round(self.creation_ms, 1),
                "online_count": self.online_count, "online": self.online}


class VirtualDisplayError(RuntimeError):
    pass


class VirtualDisplay:
    """A held CGVirtualDisplay for the duration of one `with` block."""

    def __init__(self, width: int = 1440, height: int = 900, *, hidpi: bool = True,
                 refresh: float = 60.0, name: str = "Skydive-VD", seconds: float = 60.0,
                 want_online: bool = True, popen: Any = None):
        self.args = ["hold", "--width", str(width), "--height", str(height),
                     "--refresh", str(refresh), "--hidpi", "1" if hidpi else "0",
                     "--name", name, "--seconds", str(seconds)]
        self.seconds = seconds
        self.want_online = want_online
        self._popen = popen or (lambda args: subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        self.info: VDisplayInfo | None = None
        self._proc = None
        self._reader: threading.Thread | None = None

    def __enter__(self) -> VDisplayInfo:
        started = time.perf_counter()
        self._proc = self._popen([str(vdisplay_bin()), *self.args])
        try:
            line = self._proc.stdout.readline()
            self.info = self._parse_created(line, (time.perf_counter() - started) * 1000.0)
            if self.want_online and self.info.applied:
                self._wait_online()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self.info

    def _parse_created(self, line: str, ms: float) -> VDisplayInfo:
        if not line or not line.strip().startswith("{"):
            raise VirtualDisplayError(f"vdisplay hold printed no created line: {line!r}")
        event = json.loads(line)
        if event.get("event") != "created":
            raise VirtualDisplayError(f"vdisplay hold failed: {event}")
        return VDisplayInfo(display_id=int(event["display_id"]), apply_rc=int(event["apply_rc"]),
                            applied=bool(event.get("applied", event.get("apply_rc"))),
                            width=int(event["width"]), height=int(event["height"]),
                            hidpi=bool(event.get("hidpi")), name=str(event.get("name") or ""),
                            creation_ms=ms, events=[event])

    def _wait_online(self, timeout: float = 5.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = self._proc.stdout.readline()
            if not line:
                break
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            self.info.events.append(event)
            if event.get("event") == "online":
                self.info.online = True
                self.info.online_count = int(event.get("online_count") or 0)
                return

    def __exit__(self, exc_type, exc, tb) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
        finally:
            for stream in (proc.stdout, proc.stderr):
                try:
                    stream.close()
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Routing: which mode should one unit of work run in?

MODES = ("background", "virtual_display", "exclusive")


@dataclass(frozen=True)
class Need:
    """What a task asks of the host, in the harness's own vocabulary."""

    ax_actions: bool = False       # every target resolves to an AXPress/AXValue element
    pointer: bool = False          # needs a coordinate click no AX element answers
    key_combos: bool = False       # needs a synthetic key chord (cmd+j, cmd+a, ...)
    virtual_display_ok: bool = True  # may run on an off-screen display head


@dataclass(frozen=True)
class Host:
    """Measured host facts, never guesses."""

    ax_trusted: bool = True
    window_capture: bool = True     # ScreenCaptureKit / screencapture -l answers
    vdisplay_ok: bool = True        # CGVirtualDisplay was created and captured
    exclusive_allowed: bool = True  # foreground gate open now (idle/lock/lease)


def choose_mode(need: Need, host: Host) -> tuple[str, str]:
    """The cheapest mode that can finish `need` on `host`, plus the reason.

    Order: background AX (no pointer, no foreground change) -> virtual display
    (real pointer/keys, but on its own display head, so his screen keeps its
    cursor and front app) -> exclusive screen (foreground gate, the old path).
    """
    if not host.ax_trusted:
        return "exclusive", "no accessibility trust: nothing can be observed or driven"
    if need.ax_actions and not need.pointer and not need.key_combos:
        return "background", "AX actions cover every step; pointer and foreground untouched"
    if host.vdisplay_ok and need.virtual_display_ok:
        return "virtual_display", "needs pointer or key events; a virtual head takes them"
    if host.exclusive_allowed:
        return "exclusive", "no virtual head and the foreground gate is open"
    return "background", ("no virtual head and the foreground gate is closed: only AX "
                          "actions are safe now")
