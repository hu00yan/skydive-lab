"""Actions, with a dry-run that reports instead of touching the mouse.

Live actions go through a `Driver` when one is supplied (`MacDriver` posts
CoreGraphics events, `press` uses the accessibility action), and fall back to
the AppleScript path otherwise -- which, being `osascript`, needs Accessibility
granted to `osascript` itself and usually does not have it.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

from .elements import Element


@dataclass
class Action:
    kind: str            # click | press | type | key | scroll | open
    target: Element | None = None
    text: str = ""
    dry_run: bool = True


def click(x: int, y: int, *, button: str = "left", dry_run: bool = True) -> Action:
    return Action("click", Element("point", f"{x},{y}", x, y, 0, 0, "code"), dry_run=dry_run)


def perform(action: Action, driver=None) -> dict:
    if action.dry_run:
        return {"did": "dry-run", "kind": action.kind, "target": str(action.target),
                "text": action.text}
    if driver is not None:
        return driver.act(action.kind, action.target, action.text)
    if action.kind == "click" and action.target is not None:
        script = (f'tell application "System Events" to click at '
                  f'{{{action.target.cx}, {action.target.cy}}}')
        subprocess.run(["osascript", "-e", script], check=True, timeout=10)
    elif action.kind == "type":
        script = ('tell application "System Events" to keystroke "'
                  + action.text.replace('"', '\\"') + '"')
        subprocess.run(["osascript", "-e", script], check=True, timeout=10)
    elif action.kind == "key":
        script = 'tell application "System Events" to key code ' + action.text
        subprocess.run(["osascript", "-e", script], check=True, timeout=10)
    else:
        raise ValueError(f"unsupported action {action.kind}")
    return {"did": "executed", "kind": action.kind, "target": str(action.target)}
