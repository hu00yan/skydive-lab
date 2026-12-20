"""Observation backends: accessibility tree, OCR, and screenshots.

All three are deterministic or near-deterministic. The model is never the
source of a coordinate; it only chooses among what these produce.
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
    """Frontmost window's direct children. Needs Accessibility permission."""
    try:
        out = subprocess.run(["osascript", "-e", AX_SCRIPT], capture_output=True,
                             text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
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


def ocr_elements(image: Path, min_conf: float = 60.0) -> list[Element]:
    """Text with boxes via tesseract TSV (offline, no permissions)."""
    out = subprocess.run(["tesseract", str(image), "stdout", "--psm", "11", "tsv"],
                         capture_output=True, text=True)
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
        elements.append(Element("text", f[11].strip(), x, y, w, h, "ocr", conf / 100))
    return elements


def screenshot(path: Path | None = None) -> Path:
    """ScreenCaptureKit through the CLI; needs Screen Recording permission."""
    target = path or Path(tempfile.mkstemp(suffix=".png")[1])
    subprocess.run(["screencapture", "-x", "-t", "png", str(target)],
                   check=True, timeout=10)
    return target


def observe(image: Path | None = None) -> tuple[list[Element], Path]:
    """Prefer AX (structured), fall back to OCR on a fresh screenshot."""
    elements = ax_elements()
    shot = image or screenshot()
    if len(elements) < 3:
        elements = elements + ocr_elements(shot)
    return elements, shot
