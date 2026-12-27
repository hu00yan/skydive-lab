"""Repeatable starting state for the Skyfall live eval.

`prepare(spec, driver)` creates the disk state, clears the flow library, resets
the Finder window and the TextEdit scratch document, and verifies the result;
`verify(spec, driver)` is the read-only check the runner also runs before the
first task. A pass that cannot reproduce the starting state stops before
measuring anything.
"""

from __future__ import annotations

import base64
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.request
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
        target.parent.mkdir(parents=True, exist_ok=True)
        if type(content) is dict and "lines" in content:
            content = "\n".join(str(x) for x in content["lines"]) + "\n"
        target.write_text(str(content), encoding="utf-8")
    for name, encoded in (spec.get("binary_files") or {}).items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(base64.b64decode(encoded))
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
    for name, encoded in (spec.get("binary_files") or {}).items():
        target = folder / name
        if not target.is_file():
            problems.append(f"scratch file missing: {name}")
        elif target.read_bytes() != base64.b64decode(encoded):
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


def _set_finder_view(driver, title: str, view: str, *,
                     wait=time.sleep, timeout: float = 4.0) -> None:
    """Press the view radio until it reads selected; never assume it took.

    The press is asynchronous: a 0.4 s sleep was not always enough (T27 saw
    the icon-view tree and clicked an icon). Read the radio's AXValue back
    and press again until it is 1, up to `timeout`.
    """
    want = view.strip().lower()
    deadline = time.time() + timeout
    while True:
        elements = driver.elements(app="Finder", window=title)
        radio = next((e for e in elements
                      if (e.role or "").lower() == "radio"
                      and want in (e.label or "").lower()), None)
        if radio is None:
            raise SetupError(f"Finder view control {view!r} not found in {title!r}")
        value = (radio.meta or {}).get("value")
        if value in (1, 1.0, True):
            return
        if time.time() >= deadline:
            raise SetupError(f"Finder stayed out of {view!r} view in {title!r} "
                             f"(radio value {value!r})")
        handle = (radio.meta or {}).get("handle")
        if handle is None:
            raise SetupError(f"Finder view control {view!r} carries no handle")
        driver.ax.perform(handle, "AXPress")
        wait(0.25)


def _open_finder_folder(driver, folder: Path, title: str, view: str, *,
                        run=subprocess.run, wait=time.sleep, timeout: float = 8.0) -> None:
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
    _set_finder_view(driver, title, view, wait=wait)
    _raise_window(driver, "Finder", title)


def reset_finder(spec: dict, driver, *, run=subprocess.run, wait=time.sleep,
                 timeout: float = 8.0) -> dict:
    fw = spec["finder_window"]
    title = str(fw["title"])
    folder = Path(str(fw.get("path") or spec["folder"])).expanduser()
    view = str(fw.get("view", "icon view"))
    _open_finder_folder(driver, folder, title, view, run=run, wait=wait, timeout=timeout)
    return {"window": title, "view": view, "folder": str(folder)}


def _revert_textedit_alert(driver, wait) -> bool:
    """Press Revert on TextEdit's "could not be autosaved" alert, if it is up.

    The file on disk is the fixture; the in-memory text is the leftover. Revert
    reloads the (empty) file and clears the alert.
    """
    try:
        elements = driver.elements(app="TextEdit")
    except Exception:  # noqa: BLE001
        return False
    button = next((e for e in elements
                   if (e.role or "").lower() == "button"
                   and "revert" in (e.label or "").lower()), None)
    if button is None:
        return False
    try:
        driver.press(button)
        wait(0.4)
    except Exception:  # noqa: BLE001
        return False
    return True


def reset_textedit(spec: dict, driver, *, run=subprocess.run, wait=time.sleep,
                   timeout: float = 8.0) -> dict:
    doc = Path(str(spec["textedit_document"])).expanduser()
    _revert_textedit_alert(driver, wait)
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
    _revert_textedit_alert(driver, wait)
    cleared = _empty_textedit_editor(driver, wait)
    if not cleared:
        raise SetupError(f"TextEdit document {doc.name!r} still shows leftover text "
                         f"after the reset")
    return {"document": str(doc), "cleared": True}


def _empty_textedit_editor(driver, wait) -> bool:
    """Empty the open TextEdit editor when a leftover buffer survived the reopen.

    A window closed with unsaved text can come back with the old buffer even
    though the file on disk is empty; selecting all and deleting is what makes
    the document really empty for the pass.
    """
    try:
        elements = driver.elements(app="TextEdit")
    except Exception:  # noqa: BLE001
        return True
    editors = [e for e in elements if (e.role or "").lower() == "editor"]
    if not editors:
        return True
    if not str((editors[0].meta or {}).get("value") or "").strip():
        return True
    editor = editors[0]
    try:
        driver.click(editor.cx, editor.cy)
        wait(0.2)
        driver.key("cmd+a")
        wait(0.1)
        driver.key("delete")
        wait(0.3)
        after = driver.elements(app="TextEdit")
    except Exception:  # noqa: BLE001
        return False
    now = [e for e in after if (e.role or "").lower() == "editor"]
    return not now or not str((now[0].meta or {}).get("value") or "").strip()


NOTES_NEW_LABELS = ("new note", "新建备忘录", "新建笔记")


def _standard_windows(driver, app: str) -> list[dict]:
    return [w for w in _windows(driver, app) if w["standard"]]


def _wait_for_window(driver, app: str, title: str, *, timeout: float = 8.0,
                     wait=time.sleep) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        wins = _standard_windows(driver, app)
        if any(title.lower() in w["title"].lower() for w in wins):
            return True
        wait(0.2)
    return False


def reset_preview(spec: dict, driver, *, run=subprocess.run, wait=time.sleep,
                  timeout: float = 8.0) -> dict:
    pw = spec["preview_window"]
    path = Path(str(pw["path"])).expanduser()
    title = str(pw["title"])
    existing = any(title.lower() in w["title"].lower()
                   for w in _standard_windows(driver, "Preview"))
    if not existing:
        run(["open", "-a", "Preview", str(path)], check=False, timeout=20,
            capture_output=True)
        if not _wait_for_window(driver, "Preview", title, timeout=timeout, wait=wait):
            raise SetupError(f"Preview did not open a window titled {title!r} for {path}")
    _raise_window(driver, "Preview", title)
    return {"window": title, "path": str(path), "created": not existing}


def _safari_on_page(driver, title: str, path: Path) -> bool:
    """Whether the Safari window really shows `path` — the title cannot tell.

    Every fixture page in the lab is titled the same ('Skyfall Safari Lab'),
    so a window left on notify.html or details.html looks exactly like the
    index. The smart search field carries the loaded URL: compare its file
    name with the expected page.
    """
    want = path.name.lower()
    try:
        elements = driver.elements(app="Safari", window=title)
    except Exception:  # noqa: BLE001 - an unreadable window is not proof of state
        return False
    for element in elements:
        label = (element.label or "").strip().lower()
        if element.role == "field" and ("search" in label or "address" in label
                                        or label == "url"):
            value = str((element.meta or {}).get("value") or "").strip().lower()
            name = value.rsplit("/", 1)[-1].split("?", 1)[0]
            return name == want
    return False


def reset_safari(spec: dict, driver, *, run=subprocess.run, wait=time.sleep,
                 timeout: float = 8.0) -> dict:
    sw = spec["safari_window"]
    path = Path(str(sw["path"])).expanduser()
    title = str(sw["title"])
    existing = any(title.lower() in w["title"].lower()
                   for w in _standard_windows(driver, "Safari"))
    if existing and not _safari_on_page(driver, title, path):
        existing = False
    if not existing or spec.get("safari_reset") == "reopen":
        for _ in range(10):
            wins = [w for w in _standard_windows(driver, "Safari")
                    if title.lower() in w["title"].lower()]
            if not wins:
                break
            button = driver.ax.attr(wins[0]["handle"], "AXCloseButton")
            if button is None:
                break
            driver.ax.perform(button, "AXPress")
            wait(0.4)
        existing = False
    if not existing:
        run(["open", "-a", "Safari", str(path)], check=False, timeout=20,
            capture_output=True)
        if not _wait_for_window(driver, "Safari", title, timeout=timeout, wait=wait):
            raise SetupError(f"Safari did not open a window titled {title!r} for {path}")
    _raise_window(driver, "Safari", title)
    return {"window": title, "path": str(path), "created": not existing}


LAB_SERVER_PID = Path.home() / ".capy/work/skyfall-eval/labserver.pid"


def stop_lab_server() -> dict:
    """Stop the local HTTP origin that the permission-card task asks from."""
    path = LAB_SERVER_PID
    if not path.exists():
        return {"stopped": None}
    try:
        pid = int(path.read_text().strip())
    except Exception:  # noqa: BLE001 - a malformed pid file is not a process
        path.unlink(missing_ok=True)
        return {"stopped": None}
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    path.unlink(missing_ok=True)
    return {"stopped": pid}


def start_lab_server(spec: dict, *, wait=time.sleep) -> dict:
    """Serve the Safari lab over a fresh loopback origin for the permission card."""
    cfg = spec.get("lab_server") or {}
    if not cfg:
        return {}
    stop_lab_server()
    port = int(cfg.get("port") or 8791)
    directory = Path(str(cfg.get("directory") or (_folder(spec) / "safari-lab"))).expanduser()
    proc = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
         "--directory", str(directory)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    LAB_SERVER_PID.parent.mkdir(parents=True, exist_ok=True)
    LAB_SERVER_PID.write_text(str(proc.pid))
    url = f"http://127.0.0.1:{port}/notify.html"
    deadline = time.time() + 8.0
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as response:
                if response.status == 200:
                    return {"port": port, "pid": proc.pid, "url": url}
        except Exception:  # noqa: BLE001 - not listening yet
            wait(0.2)
    stop_lab_server()
    raise SetupError(f"lab server on port {port} did not answer {url}")


def reset_finder_eval(spec: dict, driver, *, run=subprocess.run, wait=time.sleep,
                      timeout: float = 8.0) -> dict:
    """Rebuild all eval fixtures and put Finder back on the icon-view scratch window."""
    ensure_files(spec)
    return reset_finder(spec, driver, run=run, wait=wait, timeout=timeout)


def reset_finder_list(spec: dict, driver, *, run=subprocess.run, wait=time.sleep,
                      timeout: float = 8.0) -> dict:
    """Rebuild all eval fixtures and open the scratch folder in list view."""
    fw = spec["finder_window"]
    title = str(fw["title"])
    folder = Path(str(fw.get("path") or spec["folder"])).expanduser()
    ensure_files(spec)
    _open_finder_folder(driver, folder, title, "list view", run=run, wait=wait,
                        timeout=timeout)
    return {"window": title, "view": "list view", "folder": str(folder)}


def _set_finder_bounds(title: str, bounds: list[int], *, run=subprocess.run,
                       wait=time.sleep) -> None:
    x1, y1, x2, y2 = [int(v) for v in bounds]
    script = ('tell application "Finder" to set bounds of window "' + str(title)
              + f'" to {{{x1}, {y1}, {x2}, {y2}}}')
    run(["osascript", "-e", script], check=False, timeout=20, capture_output=True)
    wait(0.4)


def reset_scroll_lab(spec: dict, driver, *, run=subprocess.run, wait=time.sleep,
                     timeout: float = 8.0) -> dict:
    """Rebuild the 41-file scroll lab and open it in a resized list-view window."""
    sl = spec["scroll_lab"]
    title = str(sl.get("title") or sl.get("directory") or "scroll-lab")
    folder = _folder(spec) / str(sl.get("directory") or "scroll-lab")
    ensure_files(spec)
    _close_standard_windows(driver, "Finder", wait=wait)
    _close_app_panels(driver, "Finder", wait=wait)
    run(["open", "-a", "Finder", str(folder)], check=False, timeout=20,
        capture_output=True)
    deadline = time.time() + timeout
    while time.time() < deadline:
        wins = [w for w in _windows(driver, "Finder") if w["standard"]]
        if any(title.lower() in w["title"].lower() for w in wins):
            break
        wait(0.2)
    else:
        raise SetupError(f"Finder did not open a window titled {title!r} for {folder}")
    _set_finder_bounds(title, sl.get("wide_bounds") or [150, 150, 1100, 660],
                       run=run, wait=wait)
    _set_finder_view(driver, title, str(sl.get("view") or "list view"), wait=wait)
    _raise_window(driver, "Finder", title)
    _set_finder_bounds(title, sl["bounds"], run=run, wait=wait)
    return {"window": title, "view": str(sl.get("view") or "list view"),
            "bounds": sl["bounds"], "folder": str(folder)}


def _note_hits(elements: list, title: str) -> list:
    low = (title or "").lower()
    return [e for e in elements if low and low in (e.label or "").lower()]


def reset_notes(spec: dict, driver, *, run=subprocess.run, wait=time.sleep,
                timeout: float = 8.0) -> dict:
    """Open Notes and leave the one shared scratch note carrying only the fixture body.

    A note that already exists is rewritten to `body` (not just found): earlier
    passes type lines into it, and the accumulated text makes the note's title
    ambiguous for the label matcher (E12/T29 both failed on two matches).
    """
    ns = spec.get("notes_scratch") or {}
    title = str(ns.get("title") or "").strip()
    body = str(ns.get("body") or "").strip()
    existing_window = bool(_standard_windows(driver, "Notes"))
    if not existing_window:
        run(["open", "-a", "Notes"], check=False, timeout=20, capture_output=True)
        deadline = time.time() + timeout
        while time.time() < deadline and not _standard_windows(driver, "Notes"):
            wait(0.2)
        if not _standard_windows(driver, "Notes"):
            raise SetupError("Notes did not open a window")
    report = {"window_created": not existing_window, "scratch": title,
              "scratch_created": False, "scratch_reset": False}
    if not title:
        return report
    try:
        elements = driver.elements(app="Notes")
    except Exception as exc:  # noqa: BLE001
        raise SetupError(f"Notes cannot be read: {type(exc).__name__}: {exc}") from exc
    hits = _note_hits(elements, title)
    if hits:
        text = f"{title}\n{body}" if body else title
        try:
            note = hits[0]
            driver.click(note.cx, note.cy)
            wait(0.3)
            refreshed = driver.elements(app="Notes")
            editor = next((e for e in refreshed
                           if (e.role or "").lower() in ("editor", "textarea", "text area")),
                          None)
            if editor is not None:
                driver.click(editor.cx, editor.cy)
                wait(0.2)
            driver.key("cmd+a")
            wait(0.1)
            driver.type_text(text)
            wait(0.6)
        except Exception as exc:  # noqa: BLE001
            report["scratch_reset_error"] = f"{type(exc).__name__}: {exc}"
            return report
        report["scratch_reset"] = True
        return report
    button = next((e for e in elements
                   if (e.role or "").lower() == "button"
                   and any(lbl in (e.label or "").lower()
                           for lbl in NOTES_NEW_LABELS)), None)
    if button is None or (button.meta or {}).get("handle") is None:
        raise SetupError(f"Notes has no scratch note {title!r} and no New Note button")
    driver.press(button)
    wait(0.5)
    driver.type_text(f"{title}\n{body}" if body else title)
    wait(0.8)
    try:
        elements = driver.elements(app="Notes")
    except Exception as exc:  # noqa: BLE001
        raise SetupError(f"Notes cannot be read after creating the note: {exc}") from exc
    if not _note_hits(elements, title):
        raise SetupError(f"Notes scratch note {title!r} did not appear after typing")
    report["scratch_created"] = True
    return report


def reset_settings(spec: dict, driver, *, run=subprocess.run, wait=time.sleep,
                   timeout: float = 8.0) -> dict:
    sp = spec["settings_pane"]
    url = str(sp.get("url") or "").strip()
    existing_window = bool(_standard_windows(driver, "System Settings"))
    if url:
        run(["open", url], check=False, timeout=20, capture_output=True)
    elif not existing_window:
        run(["open", "-a", "System Settings"], check=False, timeout=20,
            capture_output=True)
    deadline = time.time() + timeout
    while time.time() < deadline and not _standard_windows(driver, "System Settings"):
        wait(0.2)
    wins = _standard_windows(driver, "System Settings")
    if not wins:
        raise SetupError("System Settings did not open a window")
    return {"window": wins[0]["title"], "created": not existing_window, "url": url}


def reset_batch(spec: dict, driver, *, run=subprocess.run, wait=time.sleep,
                timeout: float = 8.0) -> dict:
    """Rebuild the multi-file batch folder and open a window on it."""
    br = spec["batch_reset"]
    folder = _folder(spec) / str(br["directory"])
    folder.mkdir(parents=True, exist_ok=True)
    for child in folder.iterdir():
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    for name, content in (br.get("files") or {}).items():
        (folder / name).write_text(str(content), encoding="utf-8")
    title = str(br.get("title") or folder.name)
    view = str(br.get("view", "icon view"))
    _open_finder_folder(driver, folder, title, view, run=run, wait=wait, timeout=timeout)
    return {"window": title, "view": view, "folder": str(folder),
            "files": sorted((br.get("files") or {}).keys())}


def verify_extra_apps(spec: dict, driver) -> list[str]:
    problems: list[str] = []
    pw = spec.get("preview_window")
    if pw:
        title = str(pw["title"])
        if not any(title.lower() in w["title"].lower()
                   for w in _standard_windows(driver, "Preview")):
            problems.append(f"Preview window {title!r} is not open")
    sw = spec.get("safari_window")
    if sw:
        title = str(sw["title"])
        if not any(title.lower() in w["title"].lower()
                   for w in _standard_windows(driver, "Safari")):
            problems.append(f"Safari window {title!r} is not open")
    ns = spec.get("notes_scratch")
    if ns:
        if not _standard_windows(driver, "Notes"):
            problems.append("Notes has no open window")
        else:
            title = str(ns.get("title") or "")
            try:
                elements = driver.elements(app="Notes")
            except Exception as exc:  # noqa: BLE001
                problems.append(f"Notes cannot be read: {exc}")
            else:
                if title and not _note_hits(elements, title):
                    problems.append(f"Notes scratch note {title!r} is missing")
    if spec.get("settings_pane") and not _standard_windows(driver, "System Settings"):
        problems.append("System Settings has no open window")
    return problems


def cleanup_extra_windows(spec: dict, driver, apps: dict | None = None,
                          *, wait=time.sleep) -> dict:
    """Close only the windows this pass owns; deny touching anyone else's."""
    closed: list[str] = []
    apps = apps or {}
    targets = [("Preview", "preview_window"), ("Safari", "safari_window")]
    if (apps.get("notes") or {}).get("window_created"):
        targets.append(("Notes", None))
    if (apps.get("settings") or {}).get("created"):
        targets.append(("System Settings", None))
    for app, key in targets:
        for _ in range(3):
            wins = _standard_windows(driver, app)
            if key:
                title = str(spec[key]["title"]).lower()
                wins = [w for w in wins if title in w["title"].lower()]
            if not wins:
                break
            button = driver.ax.attr(wins[0]["handle"], "AXCloseButton")
            if button is None:
                break
            driver.ax.perform(button, "AXPress")
            wait(0.3)
            closed.append(f"{app}:{wins[0]['title']}")
    return {"closed": closed}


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
    problems += verify_extra_apps(spec, driver)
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
        server = start_lab_server(spec) if spec.get("lab_server") else None
        finder = (reset_finder(spec, driver, run=run, wait=wait)
                  if spec.get("finder_window") else None)
        textedit = (reset_textedit(spec, driver, run=run, wait=wait)
                    if spec.get("textedit_document") else None)
        apps = {}
        if spec.get("preview_window"):
            apps["preview"] = reset_preview(spec, driver, run=run, wait=wait)
        if spec.get("safari_window"):
            apps["safari"] = reset_safari(spec, driver, run=run, wait=wait)
        if spec.get("notes_scratch"):
            apps["notes"] = reset_notes(spec, driver, run=run, wait=wait)
        if spec.get("settings_pane"):
            apps["settings"] = reset_settings(spec, driver, run=run, wait=wait)
    except SetupError:
        raise
    except Exception as exc:  # noqa: BLE001 - any reset failure is a setup failure
        raise SetupError(f"recreate failed: {type(exc).__name__}: {exc}") from exc
    problems = verify(spec, driver)
    if problems:
        raise SetupError("; ".join(problems))
    return {"files": files, "flows": flows, "finder": finder, "textedit": textedit,
            "apps": apps, "server": server if spec.get("lab_server") else None}
