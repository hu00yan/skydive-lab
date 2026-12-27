"""Live measurement: virtual display head vs background AX on the real Mac.

Phases (each selectable, all refuse to start unless the console has been idle
for --min-idle seconds, default 300, or --allow-active is given):

  vd    create/hold/release CGVirtualDisplay heads, capture them with
        ScreenCaptureKit, count how many exist at once
  app   put one TextEdit scratch document on the virtual head: AX tree,
        AXValue write, window-scoped capture, and input aimed at the process
  bg    background-only path on the main display: Finder view switch by
        AXPress, TextEdit AXValue write, Notes search by AXValue — with the
        pointer position and frontmost app recorded before and after every step

Run it under the cooperative screen lease:
  capyres acquire screen --holder <code> --ttl 300 &&
  flock -w 600 ~/.capy/locks/screen.lock python3 -m experiments.vdisplay_probe --phases vd,app,bg
"""

from __future__ import annotations

import argparse
import ctypes
import json
import subprocess
import sys
import time
from pathlib import Path

from harness import vdisplay
from harness.driver_macos import (CtypesAX, CtypesEvents, CtypesIdle, MacDriver, _cfstr, _libs,
                                  CGPoint, flatten)
from harness.skyfall_shot import png_size, rgba_pixels

WORK = Path.home() / ".capy" / "work" / "vdisplay-probe"
SCRATCH = WORK / "scratch-vd.txt"
SKYFALL = Path.home() / "Documents" / "skyfall-eval"
OUT_JSON = Path("results/vdisplay-probe.json")


def now_ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000.0, 1)


def front_name(ax: CtypesAX) -> str | None:
    pid = ax.front_pid()
    if pid is None:
        return None
    title = ax.attr(ax.app(pid), "AXTitle")
    return str(title) if title is not None else None


def layer0_windows(ax: CtypesAX) -> list[dict]:
    return [{"owner": w["owner"], "title": w["title"], "id": w["id"]}
            for w in ax.window_list() if w["layer"] == 0]


def mean_luma(path: Path) -> float:
    w, h, px = rgba_pixels(path)
    step = 4 * max(1, (w * h) // 4000)
    vals = px[::step]
    return round(sum(vals) / max(1, len(vals)), 1)


def set_ax_position(win, x: float, y: float) -> int:
    asx = _libs()["asx"]
    asx.AXValueCreate.restype = ctypes.c_void_p
    asx.AXValueCreate.argtypes = [ctypes.c_int32, ctypes.c_void_p]
    asx.AXUIElementSetAttributeValue.restype = ctypes.c_int32
    asx.AXUIElementSetAttributeValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    pt = CGPoint(x, y)
    val = asx.AXValueCreate(1, ctypes.byref(pt))
    return asx.AXUIElementSetAttributeValue(win, _cfstr("AXPosition"), val)


def post_key_to_pid(pid: int, keycode: int, down: bool) -> None:
    cg = _libs()["cg"]
    cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
    cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
    cg.CGEventPostToPid.restype = None
    cg.CGEventPostToPid.argtypes = [ctypes.c_int32, ctypes.c_void_p]
    ev = cg.CGEventCreateKeyboardEvent(None, keycode, down)
    cg.CGEventPostToPid(pid, ev)


def post_click_to_pid(pid: int, x: float, y: float) -> None:
    cg = _libs()["cg"]
    cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
    cg.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, CGPoint, ctypes.c_uint32]
    cg.CGEventPostToPid.restype = None
    cg.CGEventPostToPid.argtypes = [ctypes.c_int32, ctypes.c_void_p]
    for kind in (1, 2):  # leftMouseDown, leftMouseUp
        ev = cg.CGEventCreateMouseEvent(None, kind, CGPoint(x, y), 0)
        cg.CGEventPostToPid(pid, ev)


def ax_windows(ax: CtypesAX, pid: int) -> list:
    app = ax.app(pid)
    wins = ax.attr(app, "AXWindows")
    return list(wins) if isinstance(wins, list) else []


def window_titled(ax: CtypesAX, pid: int, needle: str):
    for w in ax_windows(ax, pid):
        title = ax.attr(w, "AXTitle") or ""
        if needle.lower() in str(title).lower():
            return w
    return None


def find_text_area(ax: CtypesAX, root, depth: int = 8):
    queue = [(root, 0)]
    while queue:
        node, level = queue.pop(0)
        if level > depth:
            continue
        if ax.attr(node, "AXRole") == "AXTextArea":
            return node
        for kid in ax.children(node):
            queue.append((kid, level + 1))
    return None


def find_by(ax: CtypesAX, roots, *, role: str | None = None, title: str | None = None,
            desc: str | None = None, subrole: str | None = None, limit: int = 3000):
    out, seen, queue = [], 0, list(roots)
    while queue and seen < limit:
        node = queue.pop(0)
        seen += 1
        ok = True
        if role is not None and ax.attr(node, "AXRole") != role:
            ok = False
        if ok and subrole is not None and ax.attr(node, "AXSubrole") != subrole:
            ok = False
        if ok and title is not None:
            t = ax.attr(node, "AXTitle") or ""
            if title.lower() not in str(t).lower():
                ok = False
        if ok and desc is not None:
            d = ax.attr(node, "AXDescription") or ""
            if desc.lower() not in str(d).lower():
                ok = False
        if ok:
            out.append(node)
        queue.extend(ax.children(node))
    return out


def close_window(ax: CtypesAX, win) -> bool:
    btn = ax.attr(win, "AXCloseButton")
    if btn is not None and ax.perform(btn, "AXPress") == 0:
        return True
    return False


def open_background(path: Path, app: str | None = None) -> None:
    cmd = ["open", "-g"]
    if app:
        cmd += ["-a", app]
    cmd.append(str(path))
    subprocess.run(cmd, check=False, timeout=15, capture_output=True)


# ---------------------------------------------------------------------------

def phase_vd(ax: CtypesAX, ev: CtypesEvents, out_dir: Path) -> dict:
    res: dict = {"cursor_before": ev.pointer(), "front_before": front_name(ax)}
    res["displays_before"] = vdisplay.list_displays()
    res["windows_before"] = layer0_windows(ax)

    with vdisplay.VirtualDisplay(1440, 900, hidpi=True, seconds=90) as info:
        res["created"] = info.as_dict()
        res["displays_after"] = vdisplay.list_displays()
        sck = vdisplay.sck_list()
        res["sck_displays"] = sck.get("displays", [])
        t0 = time.perf_counter()
        shot = out_dir / "vd-display.png"
        try:
            cap = vdisplay.sck_capture_display(info.display_id, shot)
            cap["ms"] = now_ms(t0)
            cap["png"] = list(png_size(shot))
            cap["bytes"] = shot.stat().st_size
            cap["mean_luma"] = mean_luma(shot)
        except Exception as exc:  # noqa: BLE001
            cap = {"error": f"{type(exc).__name__}: {exc}"}
        res["sck_capture_display"] = cap
        # screencapture -D <index>
        sc = out_dir / "vd-screencapture-d2.png"
        t0 = time.perf_counter()
        proc = subprocess.run(["screencapture", "-x", "-D", "2", str(sc)],
                              capture_output=True, text=True, timeout=20)
        sc_res = {"rc": proc.returncode, "ms": now_ms(t0),
                  "stderr": proc.stderr.strip()[:200]}
        if sc.exists() and sc.stat().st_size > 0:
            sc_res["png"] = list(png_size(sc))
            sc_res["bytes"] = sc.stat().st_size
            sc_res["mean_luma"] = mean_luma(sc)
        res["screencapture_D2"] = sc_res
        res["windows_during"] = layer0_windows(ax)
        res["cursor_during"] = ev.pointer()
        res["front_during"] = front_name(ax)
        # second head at the same time
        try:
            with vdisplay.VirtualDisplay(1440, 900, hidpi=True, name="Skydive-VD2",
                                         seconds=10) as info2:
                res["second_head"] = info2.as_dict()
                res["displays_two"] = [d["id"] for d in vdisplay.list_displays()]
        except Exception as exc:  # noqa: BLE001
            res["second_head"] = {"error": f"{type(exc).__name__}: {exc}"}

    res["displays_released"] = vdisplay.list_displays()
    res["cursor_after"] = ev.pointer()
    res["front_after"] = front_name(ax)
    return res


def phase_app(ax: CtypesAX, ev: CtypesEvents, out_dir: Path) -> dict:
    res: dict = {}
    WORK.mkdir(parents=True, exist_ok=True)
    diverged = False
    proc = None
    vd = vdisplay.VirtualDisplay(1440, 900, hidpi=True, seconds=120)
    view = {"display_id": None}
    # own stdout reader runs in the context manager; create first to get the frame
    # (the display is needed to decide where the window goes).
    vd.__enter__()
    try:
        info = vd.info
        res["created"] = info.as_dict()
        displays = vdisplay.list_displays()
        mine = next((d for d in displays if d["id"] == info.display_id), None)
        res["vd_display"] = mine
        if mine is None:
            res["error"] = "virtual display did not appear in CGGetOnlineDisplayList"
            return res
        vx = float(mine.get("bounds_x", 0))
        vy = float(mine.get("bounds_y", 0))
        res["vd_origin"] = [vx, vy]

        if not SCRATCH.exists():
            SCRATCH.write_text("")
        res["cursor_before"] = ev.pointer()
        res["front_before"] = front_name(ax)
        open_background(SCRATCH, app="TextEdit")
        deadline = time.time() + 5.0
        while time.time() < deadline and window_titled(ax, ax.pid_named("TextEdit") or 0,
                                                       "scratch-vd") is None:
            time.sleep(0.2)
        pid = ax.pid_named("TextEdit")
        win = window_titled(ax, pid, "scratch-vd") if pid else None
        res["textedit_pid"] = pid
        res["window_found"] = win is not None
        if win is None:
            res["windows_textedit"] = [ax.attr(w, "AXTitle") for w in ax_windows(ax, pid)]
            return res
        pos_before = ax.attr(win, "AXPosition")
        res["position_before"] = list(pos_before[1:]) if isinstance(pos_before, tuple) else pos_before
        err = set_ax_position(win, vx + 80, vy + 80)
        res["set_position_err"] = err
        time.sleep(0.6)
        pos_after = ax.attr(win, "AXPosition")
        res["position_after"] = list(pos_after[1:]) if isinstance(pos_after, tuple) else pos_after
        # CG window list view of the same window
        cgwin = next((w for w in ax.window_list()
                      if w["pid"] == pid and w["title"] and "scratch-vd" in w["title"]), None)
        res["cg_window"] = cgwin
        res["cursor_after_move"] = ev.pointer()
        res["front_after_move"] = front_name(ax)

        editor = find_text_area(ax, win)
        res["text_area_found"] = editor is not None
        if editor is None:
            return res
        res["ax_value_before"] = ax.attr(editor, "AXValue")
        driver = MacDriver(ax=ax, allow_foreground=False, settle=0.1)
        from harness.elements import Element
        el = Element("editor", "editable area", 0, 0, 10, 10, "ax",
                     meta={"handle": editor, "actions": []})
        text_area_pos = ax.attr(editor, "AXPosition")
        text_area_size = ax.attr(editor, "AXSize")
        res["text_area_pos"] = list(text_area_pos) if isinstance(text_area_pos, tuple) else text_area_pos
        res["text_area_size"] = list(text_area_size) if isinstance(text_area_size, tuple) else text_area_size

        wid = cgwin["id"] if cgwin else None
        shot_a = out_dir / "app-before.png"
        shot_b = out_dir / "app-after.png"
        caps = {}
        if wid:
            t0 = time.perf_counter()
            try:
                caps["before"] = vdisplay.sck_capture_window(wid, shot_a)
                caps["before"]["ms"] = now_ms(t0)
                caps["before"]["mean_luma"] = mean_luma(shot_a)
            except Exception as exc:  # noqa: BLE001
                caps["before"] = {"error": str(exc)}
        t0 = time.perf_counter()
        r = driver.set_value(el, "vd 后台文字 42")
        res["axvalue_set"] = {"receipt": r, "ms": now_ms(t0), "readback": ax.attr(editor, "AXValue")}
        time.sleep(0.4)
        res["axvalue_readback_after"] = ax.attr(editor, "AXValue")
        if wid:
            t0 = time.perf_counter()
            try:
                caps["after"] = vdisplay.sck_capture_window(wid, shot_b)
                caps["after"]["ms"] = now_ms(t0)
                caps["after"]["mean_luma"] = mean_luma(shot_b)
                caps["diff_px_luma"] = round(abs(caps["after"]["mean_luma"] -
                                                 caps["before"]["mean_luma"]), 2)
            except Exception as exc:  # noqa: BLE001
                caps["after"] = {"error": str(exc)}
        res["window_captures"] = caps

        # input aimed at the process while it is NOT frontmost
        res["cursor_before_input"] = ev.pointer()
        res["front_before_input"] = front_name(ax)
        before_text = ax.attr(editor, "AXValue") or ""
        t0 = time.perf_counter()
        post_key_to_pid(pid, 0, True)
        post_key_to_pid(pid, 0, False)
        time.sleep(0.4)
        after_key = ax.attr(editor, "AXValue")
        res["post_key_to_pid"] = {"before": before_text, "after": after_key,
                                  "changed": (after_key or "") != before_text,
                                  "ms": now_ms(t0), "cursor": ev.pointer(),
                                  "front": front_name(ax)}
        if isinstance(text_area_pos, tuple) and isinstance(text_area_size, tuple):
            cx = text_area_pos[1] + text_area_size[1] / 2.0
            cy = text_area_pos[2] + text_area_size[2] / 2.0
            before_click = ax.attr(editor, "AXValue")
            focused_before = ax.focused_element()
            post_click_to_pid(pid, cx, cy)
            time.sleep(0.4)
            focused_after = ax.focused_element()
            res["post_click_to_pid"] = {
                "at": [cx, cy], "cursor": ev.pointer(), "front": front_name(ax),
                "focused_changed": not ax.equal(focused_before, focused_after)
                if focused_before is not None and focused_after is not None else None,
                "value_changed": (ax.attr(editor, "AXValue") or "") != (before_click or ""),
            }
        return res
    finally:
        try:
            pid = ax.pid_named("TextEdit")
            win = window_titled(ax, pid, "scratch-vd") if pid else None
            if win is not None:
                editor = find_text_area(ax, win)
                if editor is not None:
                    ax.set_value(editor, "")
                    time.sleep(0.2)
                res["closed"] = close_window(ax, win)
                time.sleep(0.3)
            res["window_after_cleanup"] = (window_titled(ax, pid, "scratch-vd") is not None
                                           if pid else None)
        except Exception as exc:  # noqa: BLE001
            res["cleanup_error"] = f"{type(exc).__name__}: {exc}"
        vd.__exit__(None, None, None)
        res["cursor_end"] = ev.pointer()
        res["front_end"] = front_name(ax)


def phase_bg(ax: CtypesAX, ev: CtypesEvents, out_dir: Path) -> dict:
    res: dict = {"cursor_before": ev.pointer(), "front_before": front_name(ax)}
    driver = MacDriver(ax=ax, allow_foreground=False, settle=0.15)

    # --- Finder: open a background window on the skyfall folder, switch view by AXPress
    f = {"cursor_before": ev.pointer(), "front_before": front_name(ax)}
    finder_windows_before = {w["id"] for w in ax.window_list() if w["owner"] == "Finder"}
    f["windows_before"] = len(finder_windows_before)
    open_background(SKYFALL)
    pid = ax.pid_named("Finder")
    deadline = time.time() + 6.0
    win = None
    while time.time() < deadline:
        pid = ax.pid_named("Finder")
        win = window_titled(ax, pid, "skyfall-eval") if pid else None
        if win is not None:
            break
        time.sleep(0.25)
    f["pid"] = pid
    f["window_found"] = win is not None
    if win is not None:
        f["title"] = ax.attr(win, "AXTitle")
        # is the list outline already there?
        def has_outline():
            return bool(find_by(ax, [win], role="AXOutline"))
        f["outline_before"] = has_outline()
        btn = (find_by(ax, [win], role="AXButton", title="as List")
               or find_by(ax, [win], role="AXButton", desc="list view")
               or find_by(ax, [win], role="AXButton", desc="as list"))
        f["button_found"] = [str(ax.attr(b, "AXTitle") or ax.attr(b, "AXDescription")) for b in btn][:3]
        t0 = time.perf_counter()
        if btn:
            f["press_rc"] = ax.perform(btn[0], "AXPress")
            time.sleep(0.5)
            f["outline_after"] = has_outline()
            # list rows: names visible in the outline
            rows = find_by(ax, [win], role="AXRow")[:12]
            f["rows"] = [str(ax.attr(r, "AXTitle") or ax.attr(r, "AXValue") or "")[:40] for r in rows]
            f["press_ms"] = now_ms(t0)
        f["cursor_after"] = ev.pointer()
        f["front_after"] = front_name(ax)
        # the real view controls are AXRadioButtons described icon/list/column view
        def view_radios():
            out = {}
            for r in find_by(ax, [win], role="AXRadioButton"):
                out[str(ax.attr(r, "AXDescription") or "")] = ax.attr(r, "AXValue")
            return out
        f["radios_before"] = view_radios()
        for label in ("icon view", "list view"):
            r = next((x for x in find_by(ax, [win], role="AXRadioButton")
                      if str(ax.attr(x, "AXDescription") or "").lower() == label), None)
            if r is None:
                continue
            t0 = time.perf_counter()
            rc = ax.perform(r, "AXPress")
            time.sleep(0.5)
            key = label.split()[0]
            f[f"{key}_press_rc"] = rc
            f[f"{key}_ms"] = now_ms(t0)
            f[f"radios_after_{key}"] = view_radios()
            f[f"outline_after_{key}"] = has_outline()
            f[f"cursor_after_{key}"] = ev.pointer()
            f[f"front_after_{key}"] = front_name(ax)
        # close the window we opened (only if it was not there before)
        f["closed"] = close_window(ax, win)
        time.sleep(0.4)
        f["window_gone"] = window_titled(ax, pid, "skyfall-eval") is None if pid else None
    res["finder"] = f

    # --- TextEdit: write text by AXValue on the main display, no pointer/keys
    t = {"cursor_before": ev.pointer(), "front_before": front_name(ax)}
    if not SCRATCH.exists():
        WORK.mkdir(parents=True, exist_ok=True)
        SCRATCH.write_text("")
    open_background(SCRATCH, app="TextEdit")
    pid = None
    win = None
    deadline = time.time() + 5.0
    while time.time() < deadline:
        pid = ax.pid_named("TextEdit")
        win = window_titled(ax, pid, "scratch-vd") if pid else None
        if win is not None:
            break
        time.sleep(0.2)
    t["window_found"] = win is not None
    if win is not None:
        editor = find_text_area(ax, win)
        t["editor_found"] = editor is not None
        if editor is not None:
            t0 = time.perf_counter()
            err = ax.set_value(editor, "bg 后台输入 42")
            t["set_err"] = err
            time.sleep(0.3)
            t["readback"] = ax.attr(editor, "AXValue")
            t["ms"] = now_ms(t0)
            cgwin = next((w for w in ax.window_list()
                          if w["pid"] == pid and w["title"] and "scratch-vd" in w["title"]), None)
            if cgwin:
                shot = out_dir / "bg-window.png"
                try:
                    t0c = time.perf_counter()
                    cap = vdisplay.sck_capture_window(cgwin["id"], shot)
                    t["window_capture"] = {"px": cap.get("pixel_w"), "py": cap.get("pixel_h"),
                                          "ms": now_ms(t0c), "bytes": shot.stat().st_size,
                                          "mean_luma": mean_luma(shot)}
                except Exception as exc:  # noqa: BLE001
                    t["window_capture"] = {"error": str(exc)}
                shot2 = out_dir / "bg-window-sc.png"
                t0c = time.perf_counter()
                proc = subprocess.run(["screencapture", "-x", "-l", str(cgwin["id"]), str(shot2)],
                                      capture_output=True, text=True, timeout=20)
                sc = {"rc": proc.returncode, "ms": now_ms(t0c),
                      "stderr": proc.stderr.strip()[:200]}
                if shot2.exists() and shot2.stat().st_size > 0:
                    sc["png"] = list(png_size(shot2))
                    sc["bytes"] = shot2.stat().st_size
                    sc["mean_luma"] = mean_luma(shot2)
                t["window_capture_screencapture"] = sc
        t["cursor_after"] = ev.pointer()
        t["front_after"] = front_name(ax)
        ax.set_value(editor, "") if win is not None and editor is not None else None
        time.sleep(0.2)
        t["closed"] = close_window(ax, win)
        time.sleep(0.3)
        t["window_gone"] = window_titled(ax, pid, "scratch-vd") is None if pid else None
        t["front_end"] = front_name(ax)
    res["textedit"] = t

    # --- Notes: open in background, search via AXValue in the search field
    n = {"cursor_before": ev.pointer(), "front_before": front_name(ax)}
    subprocess.run(["open", "-g", "-a", "Notes"], check=False, timeout=15, capture_output=True)
    pid = None
    win = None
    deadline = time.time() + 6.0
    while time.time() < deadline:
        pid = ax.pid_named("Notes")
        if pid:
            wins = ax_windows(ax, pid)
            win = next((w for w in wins if ax.attr(w, "AXSubrole") == "AXStandardWindow"), None)
            if win is not None:
                break
        time.sleep(0.25)
    n["pid"] = pid
    n["window_found"] = win is not None
    if win is not None:
        n["title"] = ax.attr(win, "AXTitle")
        fields = find_by(ax, [win], role="AXTextField")
        n["fields"] = [{"title": ax.attr(f, "AXDescription") or ax.attr(f, "AXTitle"),
                        "value": ax.attr(f, "AXValue")} for f in fields][:6]
        search = (find_by(ax, [win], role="AXTextField", desc="search")
                  or find_by(ax, [win], role="AXTextField", title="search")
                  or fields[:1])
        n["search_field_found"] = bool(search)
        if search:
            t0 = time.perf_counter()
            err = ax.set_value(search[0], "zz-skyfall-miss-999")
            time.sleep(0.8)
            n["set_err"] = err
            n["miss_readback"] = ax.attr(search[0], "AXValue")
            n["title_miss"] = ax.attr(win, "AXTitle")
            ax.set_value(search[0], "skyfall")
            time.sleep(0.8)
            n["ms"] = now_ms(t0)
            n["readback"] = ax.attr(search[0], "AXValue")
            n["title_hit"] = ax.attr(win, "AXTitle")
            n["title_changed"] = n.get("title_miss") != n.get("title_hit")
            hits = find_by(ax, [win], title="skyfall") + find_by(ax, [win], title="skyfall-eval")
            n["hits"] = len(hits)
            rows = find_by(ax, [win], role="AXRow")[:8]
            n["rows"] = [str(ax.attr(r, "AXTitle") or ax.attr(r, "AXDescription") or "")[:50]
                         for r in rows]
            ax.set_value(search[0], "")
            time.sleep(0.5)
            n["cleared"] = ax.attr(search[0], "AXValue")
        n["cursor_after"] = ev.pointer()
        n["front_after"] = front_name(ax)
        n["closed"] = close_window(ax, win)
        time.sleep(0.4)
        n["windows_left"] = len(ax_windows(ax, pid)) if pid else None
        n["front_end"] = front_name(ax)
    res["notes"] = n

    res["cursor_end"] = ev.pointer()
    res["front_end"] = front_name(ax)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phases", default="vd,app,bg")
    ap.add_argument("--min-idle", type=int, default=300)
    ap.add_argument("--allow-active", action="store_true")
    ap.add_argument("--out", default=str(OUT_JSON))
    args = ap.parse_args(argv)

    idle = CtypesIdle().idle_seconds()
    if not args.allow_active and (idle is None or idle < args.min_idle):
        print(json.dumps({"gate": "closed", "idle_s": idle, "need": args.min_idle}))
        return 3

    ax, ev = CtypesAX(), CtypesEvents()
    if not ax.trusted():
        print(json.dumps({"gate": "no_ax_trust"}))
        return 3

    out_path = Path(args.out)
    existing = {}
    if out_path.exists():
        try:
            existing = json.loads(out_path.read_text())
        except json.JSONDecodeError:
            existing = {}
    out_dir = WORK / "shots"
    out_dir.mkdir(parents=True, exist_ok=True)
    result = {"idle_at_start": idle, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
              "phases": {}}
    for phase in [p.strip() for p in args.phases.split(",") if p.strip()]:
        fn = {"vd": phase_vd, "app": phase_app, "bg": phase_bg}[phase]
        try:
            result["phases"][phase] = fn(ax, ev, out_dir)
        except Exception as exc:  # noqa: BLE001
            result["phases"][phase] = {"error": f"{type(exc).__name__}: {exc}"}
        out_path.parent.mkdir(parents=True, exist_ok=True)
        merged = {**existing, **result}
        out_path.write_text(json.dumps(merged, indent=1, default=str))
    print(json.dumps(result, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
