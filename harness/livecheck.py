"""Live, gated verification of the verbs the unit tests cannot prove.

    python3 -m harness.livecheck idle      # what the foreground gate sees now
    python3 -m harness.livecheck typing    # one new TextEdit document
    python3 -m harness.livecheck focus     # AXFocused on a throwaway window

Everything here runs inside `MacDriver.foreground()`, so it refuses unless the
machine has been idle for `min_idle` seconds, and it hands the front back to
whoever had it when it is done. The target app is launched with `open -g`
(no foreground change) and gets a document in a fresh temporary directory, so
nothing anyone owns is touched and nothing is saved.

Each step prints one JSON line: the receipt from the driver, then the read-back
that decides whether the step is verified. The exit code is 0 only when every
step verified.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .driver import ForegroundBusy, Unsupported
from .driver_macos import MacDriver
from .target import resolve

DISCARD = ("don't save", "do not save", "discard", "不存储", "不保存", "删除")


def line(step: str, **payload) -> None:
    print(json.dumps({"step": step, **payload}, ensure_ascii=False), flush=True)


def launch(app: str, document: Path) -> None:
    """`open -g`: the app comes up without taking the foreground."""
    subprocess.run(["open", "-g", "-a", app, str(document)], check=False, timeout=20)
    time.sleep(1.5)


def find_editor(driver: MacDriver, app: str):
    for depth in (6, 10):
        hit = resolve("editable area", driver.elements(app=app, depth=depth, limit=800))
        if hit.ok:
            return hit.element
        time.sleep(0.5)
    return None


def dismiss(driver: MacDriver, app: str) -> dict:
    """Close the document and throw the changes away, through AX only."""
    driver.key("cmd+w")
    time.sleep(0.8)
    for _ in range(6):
        buttons = [e for e in driver.elements(app=app) if e.role == "button"]
        target = next((b for b in buttons
                       if any(word in b.label.lower() for word in DISCARD)), None)
        if target is not None:
            return {"dismissed": driver.press(target)}
        time.sleep(0.4)
    return {"dismissed": None, "buttons": [b.label for b in buttons]}


def windows_left(driver: MacDriver, app: str) -> list[str]:
    pid = driver.ax.pid_named(app)
    if pid is None:
        return []
    titles = []
    for win in driver.ax.window_list():
        if win["pid"] == pid and win["layer"] == 0:
            titles.append(win.get("title") or "")
    return titles


def preflight(driver: MacDriver) -> bool:
    """Ask the gate before launching anything, so a closed gate touches nothing.

    Same three conditions `_guard_foreground` enforces, asked read-only: this
    is a courtesy to whoever runs the command, not the authority -- the session
    start below is still the thing that decides.
    """
    idle = driver.idle_seconds()
    locked = driver.screen_locked()
    if locked:
        line("refused", gate="locked", idle=idle, needed=driver.min_idle,
             reason="the screen is locked: keystrokes would land in the login window; "
                    "nothing was launched and nothing was sent")
        return False
    if idle is None:
        line("refused", gate="unreadable-idle", idle=None, needed=driver.min_idle,
             reason="could not read input idle time; refusing foreground input blind: "
                    "nothing was launched and nothing was sent")
        return False
    if idle < driver.min_idle:
        line("refused", gate="busy", idle=idle, needed=driver.min_idle,
             reason=f"machine is in use: {idle}s idle < {driver.min_idle}s required; "
                    "nothing was launched and nothing was sent")
        return False
    line("gate", gate="open", idle=idle, needed=driver.min_idle, screen_locked=False,
         frontmost=driver.frontmost())
    return True


def run_typing(app: str, text: str, budget: float, min_idle: int = 120) -> int:
    driver = MacDriver(allow_foreground=True, min_idle=min_idle)
    if not preflight(driver):
        return 3

    workdir = Path(tempfile.mkdtemp(prefix="skydive-livecheck-"))
    document = workdir / "skydive-typing.txt"
    document.write_text("")
    was_running = MacDriver().ax.pid_named(app) is not None
    launch(app, document)
    line("launch", app=app, document=str(document), was_running=was_running)
    verified = {"focus": False, "typing": False, "closed": False}
    try:
        with driver.foreground(budget=budget) as session:
            line("session", **session)
            line("activate", **driver.activate(app))
            editor = find_editor(driver, app)
            if editor is None:
                line("editor", found=False)
                line("close", **dismiss(driver, app))
                return 2
            line("editor", found=True, element=str(editor),
                 handle=bool(editor.meta.get("handle")))

            focus_receipt = driver.act("focus", editor)
            focus_check = driver.verify_focus(editor)
            line("focus", receipt=focus_receipt, verified=focus_check["ok"],
                 why=focus_check["why"])
            verified["focus"] = focus_check["ok"]

            type_receipt = driver.act("type", None, text)
            back = driver.verify_typed(editor, text)
            line("type", receipt=type_receipt, verified=back["ok"],
                 expected=back["expected"], seen=back["seen"])
            verified["typing"] = back["ok"]

            line("close", **dismiss(driver, app))
            left = windows_left(driver, app)
            verified["closed"] = not left
            line("windows", titles=left, closed=not left)
    except (ForegroundBusy, Unsupported) as exc:
        line("refused", error=f"{type(exc).__name__}: {exc}")
        return 3
    finally:
        line("restored", seconds=round(driver.last_foreground_seconds, 2))
        if not was_running and MacDriver().ax.pid_named(app) is not None:
            # It was not running before this check, so it is ours to close.
            subprocess.run(["killall", app], check=False, capture_output=True)

    line("verdict", **verified)
    return 0 if all(verified.values()) else 1


def run_focus(app: str, budget: float, min_idle: int = 120) -> int:
    """Focus a text area and prove it, on a document that is thrown away."""
    return run_typing(app, "", budget, min_idle)


def run_idle() -> int:
    driver = MacDriver()
    idle = driver.idle_seconds()
    locked = driver.screen_locked()
    open_now = idle is not None and idle >= driver.min_idle and not locked
    line("idle", seconds=idle, needed=driver.min_idle, screen_locked=locked,
         gate="open" if open_now else "closed", frontmost=driver.frontmost())
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("verb", choices=["idle", "typing", "focus"])
    ap.add_argument("--app", default="TextEdit")
    ap.add_argument("--text", default="skydive-lab")
    ap.add_argument("--budget", type=float, default=25.0)
    ap.add_argument("--min-idle", type=int, default=120,
                    help="idle seconds required before starting (default 120)")
    args = ap.parse_args()
    if sys.platform != "darwin":
        print(json.dumps({"refused": f"this host is {sys.platform}, not darwin"}))
        return 3
    if args.verb == "idle":
        return run_idle()
    if args.verb == "typing":
        return run_typing(args.app, args.text, args.budget, args.min_idle)
    return run_focus(args.app, args.budget, args.min_idle)


if __name__ == "__main__":
    sys.exit(main())
