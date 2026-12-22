"""Observation: the accessibility tree, OCR, and screenshots.

All three are deterministic or near-deterministic. The model is never the
source of a coordinate; it only chooses among what these produce.

The tree comes from a `driver` (see `harness/driver.py`), which is the only
part that knows about a platform's permission model. When the tree is denied
this falls back to OCR and says so in `notes` -- an empty list on its own is
indistinguishable from a blank screen, and that ambiguity is what made the
AppleScript path report "no elements" on a machine that was in fact readable.
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from .elements import Element

AX_SCRIPT = """
tell application "System Events"
  set frontApp to first application process whose frontmost is true
  set out to ""
  repeat with w in windows of frontApp
    set out to out & "WINDOW " & (name of w) & linefeed
    try
      repeat with e in (every UI element of w whose role is not missing value)
        set out to out & "ELEM " & (role of e as text) & tab & (description of e as text) & tab & ¬
          (position of e as text) & tab & (size of e as text) & linefeed
      end repeat
    end try
  end repeat
  return out
end tell
"""


def ax_elements(timeout: float = 8.0) -> list[Element]:
    """Legacy AppleScript path: frontmost window's direct children only.

    Kept because it is the cheapest thing to run when it works, but note that
    `osascript` carries its own TCC identity: on a machine where the hosting
    app holds Accessibility, this still fails with -25211. `MacDriver` is the
    path that reads the same tree as the trusted process.
    """
    try:
        out = subprocess.run(["osascript", "-e", AX_SCRIPT], capture_output=True,
                             text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []
    elements: list[Element] = []
    for line in out.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 4 or not parts[0].startswith("ELEM "):
            continue
        role = parts[0][5:].strip()
        label = parts[1].strip()
        try:
            x, y = [int(v) for v in parts[2].strip("{} ").split(",")]
            w, h = [int(v) for v in parts[3].strip("{} ").split(",")]
        except ValueError:
            continue
        if not label:
            continue
        elements.append(Element(role or "ax", label, x, y, w, h, "ax"))
    return elements


def ocr_elements(image: Path, min_conf: float = 60.0, scale: float = 1.0) -> list[Element]:
    """Text with boxes via tesseract TSV (offline, no permissions).

    `scale` converts screenshot pixels back to screen points so OCR boxes and
    accessibility boxes live in the same coordinate space (`Capabilities.scale`).
    """
    try:
        out = subprocess.run(["tesseract", str(image), "stdout", "--psm", "11", "tsv"],
                             capture_output=True, text=True, timeout=60)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    ratio = scale if scale and scale > 0 else 1.0
    elements: list[Element] = []
    for line in out.stdout.splitlines()[1:]:
        f = line.split("\t")
        if len(f) < 12 or not f[11].strip():
            continue
        try:
            conf = float(f[10])
            x, y, w, h = (int(f[6]), int(f[7]), int(f[8]), int(f[9]))
        except ValueError:
            continue
        if conf < min_conf or w <= 0 or h <= 0:
            continue
        elements.append(Element("text", f[11].strip(), int(x / ratio), int(y / ratio),
                                max(int(w / ratio), 1), max(int(h / ratio), 1), "ocr", conf / 100))
    return elements


def screenshot(path: Path | None = None) -> Path:
    """ScreenCaptureKit through the CLI; needs Screen Recording permission."""
    target = path or Path(tempfile.mkstemp(suffix=".png")[1])
    subprocess.run(["screencapture", "-x", "-t", "png", str(target)],
                   check=True, timeout=20)
    return target


def observe(image: Path | None = None, *, driver=None, app: str | None = None,
            notes: list[str] | None = None) -> tuple[list[Element], Path]:
    """Prefer the driver's tree (structured), fall back to OCR on a fresh frame.

    `app` names the application to read when it is not the frontmost one, which
    is how a background window gets observed without raising it.
    """
    from .driver import platform_driver

    d = driver if driver is not None else platform_driver()
    caps = d.capabilities()
    elements: list[Element] = []
    if caps.tree:
        try:
            elements = d.elements(app=app) if app else d.elements()
        except TypeError:
            elements = d.elements()
        except Exception as exc:  # noqa: BLE001 - the note is the deliverable
            _note(notes, f"tree unavailable: {type(exc).__name__}: {exc}")
    else:
        _note(notes, caps.reason or "driver reported no accessibility tree")
    shot = image or (d.capture() if caps.capture else screenshot())
    if len(elements) < 3:
        ocr = ocr_elements(shot, scale=caps.scale)
        if not ocr:
            _note(notes, "no OCR text either (tesseract missing, or the frame is blank)")
        elements = elements + ocr
    return elements, shot


def _note(notes: list[str] | None, message: str) -> None:
    if notes is not None:
        notes.append(message)
