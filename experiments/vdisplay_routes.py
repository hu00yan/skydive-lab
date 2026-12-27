"""Classify the 34 skyfall-live-eval tasks by the cheapest macOS route.

Reads results/skyfall-live-eval/tasks36.json, drops the repeat task (E2r),
and labels each task:

  bg_ax   every step is an `open -g`, an AXPress / menu-item press, an
          AXValue write, or a window close — no pointer, no key chords
  vd      needs synthetic pointer or key events, so it belongs on a virtual
          display head when one exists
  exclusive  same input need and no virtual head: the foreground lease path

The labels are a static audit of the recorded steps (step vocabulary and each
task's own `risk` note), not a live replay. Unverified items are marked with
the caveat that names the step to test.
"""

from __future__ import annotations

import json
from pathlib import Path

SRC = Path("results/skyfall-live-eval/tasks36.json")
OUT = Path("results/vdisplay-routes.json")

# Per-task audit. `why` names the step that decides the label.
AUDIT: dict[str, tuple[str, str]] = {
    "E1": ("bg_ax", "open -g + AXPress on the list-view toolbar button"),
    "E2": ("bg_ax", "two AXPress view buttons (column, icon)"),
    "E3": ("vd", "cmd+shift+n chord; new-folder sheet needs keys"),
    "E4": ("bg_ax", "View > Show View Options menu AXPress, checkbox AXPress, close"),
    "E5": ("bg_ax", "AXValue write into the TextEdit text area"),
    "E6": ("bg_ax", "AXValue write carries Chinese text"),
    "E7": ("vd", "inline rename: Return-initiated edit + Return commit"),
    "E8": ("vd", "file selection then cmd+delete chord"),
    "E9": ("bg_ax", "AXPress on the window's AXCloseButton"),
    "E10": ("bg_ax", "File > New Finder Window menu AXPress + tag AXPress"),
    "E11": ("bg_ax", "AXPress Search, AXValue write into the search field"),
    "E12": ("bg_ax", "note open + AXValue write (same shape as E11/TextEdit)"),
    "E13": ("bg_ax", "AXPress Markup toolbar toggle twice"),
    "E14": ("bg_ax", "View > Show/Hide Inspector menu AXPress twice"),
    "E15": ("bg_ax", "AXLink AXPress for page links (Safari web AX unverified)"),
    "E16": ("bg_ax", "AXPress Toggle panel twice"),
    "E17": ("bg_ax", "AXPress sidebar rows General / About"),
    "E18": ("bg_ax", "AXPress sidebar rows Displays / Appearance"),
    "E19": ("vd", "cmd+a then cmd+delete chords"),
    "E20": ("vd", "cmd+a then cmd+d chords (menu route untested)"),
    "T21": ("bg_ax", "Calculator AXPress buttons 7 Add 8 Equals"),
    "T22": ("bg_ax", "Calculator AXPress buttons AC 9 Multiply 6 Equals"),
    "T23": ("vd", "Solo Arcanum webview button: pointer click likely required"),
    "T24": ("bg_ax", "web link + Show alert AXPress + JS alert Close button"),
    "T25": ("vd", "cmd+l URL entry; later prompt buttons are AX-reachable"),
    "T26": ("vd", "cmd+shift+g Go to Folder sheet with typed path"),
    "T27": ("vd", "inline rename beta.txt (Return keys)"),
    "T28": ("vd", "inline rename alpha.txt with Chinese name (Return keys)"),
    "T29": ("bg_ax", "Notes note + AXValue write with Chinese text"),
    "T30": ("vd", "scroll -40 on the window (pointer/keyboard scroll)"),
    "T31": ("bg_ax", "AXPress sidebar rows Displays / Appearance / General / About"),
    "T32": ("bg_ax", "AXLink AXPress on image link (Safari web AX unverified)"),
    "T33": ("bg_ax", "AXLink AXPress Back to home (Safari web AX unverified)"),
    "T34": ("bg_ax", "AXValue write into the TextEdit text area"),
}

# Tests this report can cite as measured, and those still inferred.
MEASURED = {
    "E1": "folded into the Finder AXPress probe (toolbar view switch)",
    "E5": "folded into the TextEdit AXValue probe",
    "E11": "folded into the Notes search probe",
}


def unique_tasks(tasks: list[dict]) -> list[dict]:
    seen, out = set(), []
    for t in tasks:
        if t.get("repeat_of"):
            continue
        if t["id"] in seen:
            continue
        seen.add(t["id"])
        out.append(t)
    return out


def step_counts(tasks: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for t in tasks:
        for s in t.get("steps", []):
            counts[s.get("action", "?")] = counts.get(s.get("action", "?"), 0) + 1
    return counts


def classify() -> dict:
    import csv  # noqa: F401  (keeps the JSON shape stable when exported)
    data = json.loads(SRC.read_text())
    tasks = unique_tasks(data["tasks"])
    rows = []
    for t in tasks:
        mode, why = AUDIT.get(t["id"], ("exclusive", "not audited"))
        rows.append({"id": t["id"], "instruction": t.get("instruction", ""),
                     "steps": [s.get("action") for s in t.get("steps", [])],
                     "route": mode, "why": why,
                     "measured": MEASURED.get(t["id"])})
    summary: dict[str, int] = {}
    for r in rows:
        summary[r["route"]] = summary.get(r["route"], 0) + 1
    return {"n_unique": len(tasks), "summary": summary,
            "step_vocabulary": step_counts(tasks), "tasks": rows}


def main() -> int:
    res = classify()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(res, indent=1, ensure_ascii=False))
    print(json.dumps(res["summary"]))
    for r in res["tasks"]:
        print(f"{r['id']:4} {r['route']:6} {r['why']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
