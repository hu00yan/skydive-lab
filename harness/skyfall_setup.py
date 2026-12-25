"""Repeatable starting state for the Skyfall live eval.

`prepare(spec, driver)` creates the disk state, clears the flow library, resets
the Finder window and the TextEdit scratch document, and verifies the result;
`verify(spec, driver)` is the read-only check the runner also runs before the
first task. A pass that cannot reproduce the starting state stops before
measuring anything.
"""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any


class SetupError(RuntimeError):
    """The starting state could not be recreated or verified."""


def _folder(spec: dict) -> Path:
    return Path(str(spec["folder"])).expanduser()


def ensure_files(spec: dict) -> dict:
    """Create the scratch folder contents; remove the previous pass's leavings."""
    folder = _folder(spec)
    folder.mkdir(parents=True, exist_ok=True)
    for name in spec.get("directories", []):
        (folder / name).mkdir(parents=True, exist_ok=True)
    for name, content in (spec.get("files") or {}).items():
        target = folder / name
        if type(content) is dict and "lines" in content:
            content = "\n".join(str(x) for x in content["lines"]) + "\n"
        target.write_text(str(content), encoding="utf-8")
    for name in spec.get("empty_files", []):
        (folder / name).write_text("", encoding="utf-8")
    removed: list[str] = []
    for name in spec.get("remove_stale", []):
        target = folder / name
        if target.is_dir():
            shutil.rmtree(target)
            removed.append(name)
        elif target.exists():
            target.unlink()
            removed.append(name)
    for pattern in spec.get("remove_globs", []):
        for target in folder.glob(pattern):
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            removed.append(target.name)
    return {"folder": str(folder), "removed": removed}


def verify_files(spec: dict) -> list[str]:
    problems: list[str] = []
    folder = _folder(spec)
    if not folder.is_dir():
        return [f"scratch folder missing: {folder}"]
    for name in spec.get("directories", []):
        if not (folder / name).is_dir():
            problems.append(f"scratch directory missing: {name}")
    for name, content in (spec.get("files") or {}).items():
        target = folder / name
        if not target.is_file():
            problems.append(f"scratch file missing: {name}")
        else:
            if type(content) is dict and "lines" in content:
                content = "\n".join(str(x) for x in content["lines"]) + "\n"
            if target.read_text(encoding="utf-8") != str(content):
                problems.append(f"scratch file changed: {name}")
    for name in spec.get("empty_files", []):
        target = folder / name
        if not target.is_file():
            problems.append(f"scratch file missing: {name}")
        elif target.stat().st_size != 0:
            problems.append(f"scratch file not empty: {name} "
                            f"({target.stat().st_size} bytes)")
    for name in spec.get("remove_stale", []):
        if (folder / name).exists():
            problems.append(f"stale leftover present: {name}")
    for pattern in spec.get("remove_globs", []):
        left = [p.name for p in folder.glob(pattern)]
        if left:
            problems.append(f"stale leftovers present: {left}")
    return problems


def clear_flows(db_path: str | Path | None = None,
                backup_dir: str | Path | None = None) -> dict:
    """Empty the flow library so a fresh pass records and replays cleanly."""
    if db_path is None:
        from .skyfall_memory import default_db_path
        db_path = default_db_path()
    path = Path(db_path).expanduser()
    if not path.exists():
        return {"removed": 0, "backup": None, "db": str(path)}
    backup_dir = Path(backup_dir) if backup_dir else Path.home() / ".capy/work/skyfall-eval"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = backup_dir / f"memory.sqlite3.{datetime.now():%Y%m%d-%H%M%S}.bak"
    shutil.copy2(path, backup)
    removed = 0
    con = sqlite3.connect(path)
    try:
        try:
            removed = con.execute("DELETE FROM flows").rowcount
        except sqlite3.OperationalError:
            removed = 0
        con.commit()
    finally:
        con.close()
    return {"removed": removed, "backup": str(backup), "db": str(path)}


def _windows(driver, app: str) -> list[dict]:
    """The app's AXWindows, front to back, with title and subrole."""
    ax = driver.ax
    pid = ax.pid_named(app)
    if pid is None:
        return []
    element = ax.app(pid)
    raw = ax.attr(element, "AXWindows")
    out: list[dict] = []
    for handle in raw if isinstance(raw, list) else []:
        subrole = ax.attr(handle, "AXSubrole")
        role = ax.attr(handle, "AXRole")
        title = str(ax.attr(handle, "AXTitle") or "")
        standard = (subrole == "AXStandardWindow" or
                    (subrole in (None, "") and role in (None, "AXWindow")))
        out.append({"handle": handle, "title": title, "subrole": subrole,
                    "role": role, "standard": standard})
    return out


def _close_standard_windows(driver, app: str, *, wait=time.sleep) -> None:
    ax = driver.ax
    for _ in range(20):
        wins = [w for w in _windows(driver, app) if w["standard"]]
        if not wins:
            return
        button = ax.attr(wins[0]["handle"], "AXCloseButton")
        if button is None:
            raise SetupError(f"{app} window {wins[0]['title']!r} has no close button")
        ax.perform(button, "AXPress")
        wait(0.25)


def _close_app_panels(driver, app: str, *, wait=time.sleep) -> None:
    """Close AXWindow panels (a stray View Options) if the app left one open."""
    ax = driver.ax
    for _ in range(5):
        panels = [w for w in _windows(driver, app)
                  if not w["standard"] and w["role"] == "AXWindow"]
        if not panels:
            return
        button = ax.attr(panels[0]["handle"], "AXCloseButton")
        if button is None:
            return
        ax.perform(button, "AXPress")
        wait(0.2)


def _dismiss_unsaved_prompt(driver, app: str, *, wait=time.sleep) -> None:
    """A modified document prompts on close; choose the discard button."""
    names = {"don't save", "dont save", "delete", "discard", "不保存", "不存储",
             "删除", "丢弃"}
    for _ in range(3):
        try:
            elements = driver.elements(app=app)
        except Exception:  # noqa: BLE001 - no tree to inspect means no prompt seen
            return
        hit = next((e for e in elements
                    if (e.role or "").lower() == "button"
                    and (e.label or "").strip().lower() in names), None)
        if hit is None:
            return
        handle = (hit.meta or {}).get("handle")
        if handle is None:
            return
        driver.ax.perform(handle, "AXPress")
        wait(0.25)


def _raise_window(driver, app: str, title: str) -> None:
    wanted = title.strip().lower()
    for win in _windows(driver, app):
        if win["standard"] and wanted in win["title"].lower():
            driver.ax.perform(win["handle"], "AXRaise")
            return
    raise SetupError(f"{app} window titled {title!r} is not open")


def _set_finder_view(driver, title: str, view: str) -> None:
    elements = driver.elements(app="Finder", window=title)
    radio = next((e for e in elements
                  if (e.role or "").lower() == "radio"
                  and view.strip().lower() in (e.label or "").lower()), None)
    if radio is None:
        raise SetupError(f"Finder view control {view!r} not found in {title!r}")
    value = (radio.meta or {}).get("value")
    if value in (1, 1.0, True):
        return
    handle = (radio.meta or {}).get("handle")
    if handle is None:
        raise SetupError(f"Finder view control {view!r} carries no handle")
    driver.ax.perform(handle, "AXPress")
    time.sleep(0.4)


def reset_finder(spec: dict, driver, *, run=subprocess.run, wait=time.sleep,
                 timeout: float = 8.0) -> dict:
    fw = spec["finder_window"]
    title = str(fw["title"])
    folder = Path(str(fw.get("path") or spec["folder"])).expanduser()
    _close_standard_windows(driver, "Finder", wait=wait)
    _close_app_panels(driver, "Finder", wait=wait)
    run(["open", "-a", "Finder", str(folder)], check=False, timeout=20, capture_output=True)
    deadline = time.time() + timeout
    while time.time() < deadline:
        wins = [w for w in _windows(driver, "Finder") if w["standard"]]
        if any(title.lower() in w["title"].lower() for w in wins):
            break
        wait(0.2)
    else:
        raise SetupError(f"Finder did not open a window titled {title!r} for {folder}")
    _set_finder_view(driver, title, str(fw.get("view", "icon view")))
    _raise_window(driver, "Finder", title)
    return {"window": title, "view": fw.get("view", "icon view"), "folder": str(folder)}


def reset_textedit(spec: dict, driver, *, run=subprocess.run, wait=time.sleep,
                   timeout: float = 8.0) -> dict:
    doc = Path(str(spec["textedit_document"])).expanduser()
    _close_standard_windows(driver, "TextEdit", wait=wait)
    _dismiss_unsaved_prompt(driver, "TextEdit", wait=wait)
    _close_standard_windows(driver, "TextEdit", wait=wait)
    run(["open", "-a", "TextEdit", str(doc)], check=False, timeout=20, capture_output=True)
    deadline = time.time() + timeout
    while time.time() < deadline:
        wins = [w for w in _windows(driver, "TextEdit") if w["standard"]]
        if any(doc.name.lower() in w["title"].lower() for w in wins):
            break
        wait(0.2)
    else:
        raise SetupError(f"TextEdit did not open a window for {doc}")
    return {"document": str(doc)}


def verify(spec: dict, driver) -> list[str]:
    """Read-only checks that the starting state is the one the tasks assume."""
    problems = verify_files(spec)
    fw = spec.get("finder_window")
    if fw:
        title = str(fw["title"])
        view = str(fw.get("view", "icon view"))
        wins = _windows(driver, "Finder")
        standard = [w for w in wins if w["standard"]]
        matching = [w for w in standard if title.lower() in w["title"].lower()]
        if len(matching) != 1:
            problems.append(
                f"Finder must have exactly one window titled {title!r}; has "
                f"{[w['title'] for w in standard]}")
        others = [w["title"] for w in standard if w not in matching]
        if others:
            problems.append(f"extra Finder windows open: {others}")
        panels = [w["title"] for w in wins if not w["standard"] and w["role"] == "AXWindow"]
        if panels:
            problems.append(f"Finder panels open: {panels}")
        if standard and matching and standard[0] is not matching[0]:
            problems.append(
                f"Finder front window is {standard[0]['title']!r}, not {title!r}")
        try:
            elements = driver.elements(app="Finder", window=title)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"Finder window {title!r} cannot be read: {exc}")
        else:
            radio = next((e for e in elements
                          if (e.role or "").lower() == "radio"
                          and view.lower() in (e.label or "").lower()), None)
            if radio is None:
                problems.append(f"Finder view control {view!r} missing")
            elif (radio.meta or {}).get("value") not in (1, 1.0, True):
                problems.append(
                    f"Finder window is not in {view!r} "
                    f"(value {(radio.meta or {}).get('value')!r})")
    problems += verify_document(spec, driver)
    return problems


def verify_document(spec: dict, driver) -> list[str]:
    """The scratch TextEdit document: one window, its editor empty."""
    problems: list[str] = []
    doc = spec.get("textedit_document")
    if not doc:
        return problems
    name = Path(str(doc)).expanduser().name
    standard = [w for w in _windows(driver, "TextEdit") if w["standard"]]
    matching = [w for w in standard if name.lower() in w["title"].lower()]
    if len(matching) != 1:
        problems.append(
            f"TextEdit must have exactly one window for {name!r}; has "
            f"{[w['title'] for w in standard]}")
    others = [w["title"] for w in standard if w not in matching]
    if others:
        problems.append(f"extra TextEdit documents open: {others}")
    try:
        elements = driver.elements(app="TextEdit")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"TextEdit document cannot be read: {exc}")
    else:
        editors = [e for e in elements if (e.role or "").lower() == "editor"]
        if len(editors) == 1:
            value = (editors[0].meta or {}).get("value")
            if isinstance(value, str) and value.strip():
                problems.append(f"TextEdit document is not empty: {value[:40]!r}")
    return problems


def restore_document(spec: dict, driver, *, run=subprocess.run,
                     wait=time.sleep) -> dict[str, Any]:
    """Empty the scratch document between tasks and touch no other file.

    Tasks share one plain-text document for the whole pass; between tasks the
    previous task's text would otherwise still be in it (and would replace
    the editor's synthetic label with the document text). Files the previous
    task produced stay put (E7's rename leaves gamma.txt for E8), so this
    never re-applies the setup's stale-file list.
    """
    doc = spec.get("textedit_document")
    if not doc:
        return {"emptied": None, "textedit": None}
    target = Path(str(doc)).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("", encoding="utf-8")
    try:
        textedit = reset_textedit(spec, driver, run=run, wait=wait)
    except SetupError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SetupError(f"document reset failed: {type(exc).__name__}: {exc}") from exc
    problems = verify_document(spec, driver)
    if problems:
        raise SetupError("; ".join(problems))
    return {"emptied": str(target), "textedit": textedit}


def prepare(spec: dict, driver, *, clear_library: bool | None = None,
            run=subprocess.run, wait=time.sleep,
            backup_dir: str | Path | None = None) -> dict[str, Any]:
    """Create and verify the starting state; raise SetupError on any gap."""
    files = ensure_files(spec)
    flows = None
    want_clear = spec.get("clear_flows", True) if clear_library is None else clear_library
    if want_clear:
        flows = clear_flows(spec.get("memory_db"), backup_dir=backup_dir)
    try:
        finder = (reset_finder(spec, driver, run=run, wait=wait)
                  if spec.get("finder_window") else None)
        textedit = (reset_textedit(spec, driver, run=run, wait=wait)
                    if spec.get("textedit_document") else None)
    except SetupError:
        raise
    except Exception as exc:  # noqa: BLE001 - any reset failure is a setup failure
        raise SetupError(f"recreate failed: {type(exc).__name__}: {exc}") from exc
    problems = verify(spec, driver)
    if problems:
        raise SetupError("; ".join(problems))
    return {"files": files, "flows": flows, "finder": finder, "textedit": textedit}
