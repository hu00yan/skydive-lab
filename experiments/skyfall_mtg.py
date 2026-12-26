#!/usr/bin/env python3
"""Skyfall CUA on Solo Arcanum (MTG): one pre-registered live pass.

Runs under the litert venv (on-device Gemma 4 E2B):

    ~/.capy/work/skyfall-eval/venv-litert/bin/python \
        experiments/skyfall_mtg.py --live --out results/skyfall-mtg-live.json

Without --live it prints the pre-registration and exits (no screen access).
Protocol: results/skyfall-mtg-prereg.md. The screen lock is held for the whole
live part; exit 3 when the console is locked.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

APP = "Solo Arcanum"
DECK = "Vintage — Mono-White Initiative"
MODEL = Path.home() / ".capy/work/skyfall-eval/models/gemma-4-E2B-skyfall_coreai_4k.litertlm"
CACHE = Path.home() / ".capy/work/skyfall-eval/litert-cache"
INTENT = "在你的行动阶段：打出一张牌（先出地，再出神器），或者进入开战步骤"


# --------------------------------------------------------------------------- lock


def acquire_screen_lock(timeout: float = 600.0):
    path = Path.home() / ".capy/locks/screen.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    deadline = time.time() + timeout
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except BlockingIOError:
            if time.time() >= deadline:
                fh.close()
                raise TimeoutError("screen lock busy")
            time.sleep(0.5)


# --------------------------------------------------------------------------- state


@dataclass
class Step:
    i: int
    phase: str
    turn: int | None = None
    ours: bool | None = None
    step: str | None = None
    hand: list[str] = field(default_factory=list)
    stack: str = ""
    model: dict | None = None
    action: str = ""
    target: str = ""
    via: str = ""
    ok: bool | None = None
    ms: float = 0.0
    note: str = ""


@dataclass
class State:
    turn: int | None
    ours: bool
    step: str | None
    paused: bool
    mulligan: bool
    resolve_all: object | None
    resolve: object | None
    hand: list
    land_played: bool
    buttons: list
    labels: list
    n_elements: int
    n_labelled: int


def parse_state(els) -> State:
    labels = [e.label or "" for e in els]
    joined = " | ".join(labels)
    m = re.search(r"第\s*(\d+)\s*回合", joined)
    turn = int(m.group(1)) if m else None
    ours = any(l == "你的回合" for l in labels)
    paused = any("游戏已暂停" in l for l in labels)
    mulligan = any(l == "保留这副手牌" for l in labels)
    step = next((l.split("：", 1)[1].strip() for l in labels if l.startswith("当前步骤：")), None)
    resolve_all = next((e for e in els if e.role == "button"
                        and (e.label or "").startswith("全部结算")), None)
    resolve = next((e for e in els if e.role == "button" and (e.label or "") == "结算"), None)
    hand_group = next((e for e in els if (e.label or "") == "你的手牌"), None)
    hand = []
    if hand_group is not None:
        for e in els:
            if e is hand_group or " · " not in (e.label or "") or e.w > 300:
                continue
            if e.role not in ("button", "group"):
                continue
            if e.y >= hand_group.y - 2 and e.y + e.h / 2 <= hand_group.y + hand_group.h:
                hand.append(e)
    our_board = next((e for e in els if (e.label or "") == "你的战场"), None)
    land_played = False
    if our_board is not None:
        for e in els:
            if (e is not our_board and "地" in (e.label or "") and "新进场" in (e.label or "")
                    and our_board.y <= e.y + e.h / 2 <= our_board.y + our_board.h
                    and our_board.x <= e.x + e.w / 2 <= our_board.x + our_board.w):
                land_played = True
                break
    buttons = [e for e in els if e.role == "button" and (e.label or "").strip()]
    return State(turn=turn, ours=ours, step=step, paused=paused, mulligan=mulligan,
                 resolve_all=resolve_all, resolve=resolve, hand=hand,
                 land_played=land_played, buttons=buttons, labels=labels,
                 n_elements=len(els), n_labelled=sum(1 for l in labels if l.strip()))


def digest(st: State) -> dict:
    return {"turn": st.turn, "ours": st.ours, "step": st.step, "paused": st.paused,
            "mulligan": st.mulligan, "hand": [e.label for e in st.hand],
            "resolve": bool(st.resolve or st.resolve_all), "land_played": st.land_played}


# --------------------------------------------------------------------------- vision


def window_target(d, pid):
    from harness.skyfall_vision import cg_windows

    wins = [w for w in cg_windows(pid) if w["layer"] == 0 and w["bounds"][2] > 100]
    if not wins:
        raise RuntimeError("no on-screen Solo Arcanum window")
    w = max(wins, key=lambda x: x["bounds"][2] * x["bounds"][3])
    from harness.skyfall_vision import WindowTarget

    return WindowTarget(window_id=int(w["id"]), frame=tuple(w["bounds"]), scale=2.0)


def grab(d, pid, shots: Path, name: str):
    from harness.skyfall_vision import WindowGrabber

    target = window_target(d, pid)
    return WindowGrabber(out_dir=shots).grab(target, name=name)


def ocr(shot_path: Path, scale: float = 2.0) -> list[str]:
    try:
        out = subprocess.run(["tesseract", str(shot_path), "stdout", "-l", "chi_sim+eng",
                              "--psm", "11", "tsv"], capture_output=True, text=True, timeout=180)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    words: list[str] = []
    for line in out.stdout.splitlines()[1:]:
        f = line.split("\t")
        if len(f) < 12 or not f[11].strip():
            continue
        try:
            if float(f[10]) < 45:
                continue
        except ValueError:
            continue
        words.append(f[11].strip())
    return words


def ocr_hand_hit(words: list[str], hand_labels: list[str]) -> dict:
    """How many hand card names (first token of each label) OCR recovered."""
    names = [l.split(" · ")[0] for l in hand_labels]
    joined = " ".join(words).replace(" ", "")
    hits = {n: (n in joined) for n in names}
    return {"names": names, "ocr_words": len(words), "hits": hits,
            "recovered": sum(1 for v in hits.values() if v), "of": len(names)}


# --------------------------------------------------------------------------- driver helpers


def press_label(d, els, prefix: str):
    for e in els:
        if e.role in ("button", "checkbox") and (e.label or "").startswith(prefix):
            return e, d.press(e)
    return None, None


def click_element(d, e):
    return d.click(int(e.x + e.w / 2), int(e.y + e.h / 2))


def click_row(d, e):
    # left-of-centre point: the Capy microphone prompt sits over the centre of this display
    return d.click(int(e.x + 24), int(e.y + e.h / 2))


def wait_for(d, pred, timeout: float = 15.0, poll: float = 0.4):
    deadline = time.time() + timeout
    els = []
    while time.time() < deadline:
        try:
            els = d.elements(app=APP, depth=14, limit=800)
        except Exception:  # noqa: BLE001 - app still launching
            els = []
        if els and pred(els):
            return els
        time.sleep(poll)
    return els


def relist(d):
    return d.elements(app=APP, depth=14, limit=800)


# --------------------------------------------------------------------------- phases


def launch(d, trace: list):
    subprocess.run(["pkill", "-f", "Solo Arcanum.app/Contents/MacOS"], capture_output=True)
    deadline = time.time() + 10.0
    while time.time() < deadline and d.ax.pid_named(APP) is not None:
        time.sleep(0.3)
    time.sleep(0.8)
    subprocess.run(["open", "-a", APP], check=True)
    els = wait_for(d, lambda els: any(e.role == "button" and e.label == "人机对战" for e in els),
                   timeout=30.0)
    pid = d.ax.pid_named(APP)
    d.activate(APP)
    time.sleep(1.0)
    els = relist(d)
    st = parse_state(els)
    trace.append(Step(i=len(trace), phase="lobby", action="observe", target="lobby", via="ax",
                      ok=st.n_labelled > 0,
                      note=f"{st.n_elements} elements, {st.n_labelled} labelled; "
                           f"card-like labels={sum(1 for l in st.labels if ' · ' in l)}"))
    return pid, els


def navigate(d, els, trace: list):
    # P1: 人机对战
    e = next((x for x in els if x.role == "button" and x.label == "人机对战"), None)
    if e is None:
        raise RuntimeError("no 人机对战 button in lobby")
    res = d.press(e)
    els = wait_for(d, lambda els: any((x.label or "") == "选择模式" for x in els), 10.0)
    trace.append(Step(i=len(trace), phase="navigate", action="press", target="人机对战",
                      via="axpress", ok=any((x.label or "") == "选择模式" for x in els)))

    # P2: 最近玩过 row -> Vintage
    row = next((x for x in els if x.role == "text" and (x.label or "").startswith("1V1 · 本地")), None)
    if row is not None:
        click_row(d, row)
        els = wait_for(d, lambda els: any((x.label or "").startswith("特选 Vintage") for x in els), 8.0)
    ok = any((x.label or "").startswith("特选 Vintage") for x in els)
    trace.append(Step(i=len(trace), phase="navigate", action="click", target="最近玩过 row",
                      via="pointer", ok=ok,
                      note="" if ok else "heading is not 特选 Vintage"))
    if not ok:
        raise RuntimeError("did not land on 特选 Vintage")

    # P3: 我方套牌 popup -> deck
    popup = next((x for x in els if x.role == "popup" and x.label == "我方套牌"), None)
    if popup is None:
        raise RuntimeError("no 我方套牌 popup")
    click_element(d, popup)
    els = wait_for(d, lambda els: any(x.role == "menuitem" and x.label == DECK for x in els), 8.0)
    item = next((x for x in els if x.role == "menuitem" and x.label == DECK), None)
    if item is None:
        raise RuntimeError(f"deck {DECK!r} not in popup")
    click_element(d, item)
    els = wait_for(d, lambda els: sum(1 for x in els if (x.label or "") == DECK) >= 1, 8.0)
    picked = any((x.label or "") == DECK for x in els)
    trace.append(Step(i=len(trace), phase="navigate", action="click", target=DECK,
                      via="pointer", ok=picked))

    # P4: 开始对局
    start = next((x for x in els if x.role == "button" and x.label == "开始对局"), None)
    if start is None:
        raise RuntimeError("no 开始对局 button")
    d.press(start)
    els = wait_for(d, lambda els: any(e.role == "button" and (e.label or "") == "保留这副手牌"
                                      for e in els), 20.0)
    ok = any(e.role == "button" and (e.label or "") == "保留这副手牌" for e in els)
    trace.append(Step(i=len(trace), phase="navigate", action="press", target="开始对局",
                      via="axpress", ok=ok))
    if not ok:
        raise RuntimeError("mulligan screen did not appear after 开始对局")

    # P5: 保留这副手牌
    keep = next((x for x in els if x.role == "button" and x.label == "保留这副手牌"), None)
    d.press(keep)
    els = wait_for(d, lambda els: any(e.label == "当前步骤：行动" or e.label == "当前步骤：维持"
                                      or "你的回合" == e.label or "对手回合" == e.label
                                      for e in els), 20.0)
    st = parse_state(els)
    trace.append(Step(i=len(trace), phase="navigate", action="press", target="保留这副手牌",
                      via="axpress", ok=not st.mulligan, turn=st.turn, ours=st.ours,
                      step=st.step))
    return els


def plan(st: State, skip=()):
    """Deterministic legal-action planner: returns (action, element) or None."""
    if st.paused:
        b = next((x for x in st.buttons if (x.label or "").startswith("继续对战")), None)
        return ("resume", b) if b else None
    if st.mulligan:
        b = next((x for x in st.buttons if x.label == "保留这副手牌"), None)
        return ("keep_hand", b) if b else None
    conf = next((x for x in st.buttons
                 if re.match(r"^(确定|确认|好|完成|是)", x.label or "")), None)
    if conf is not None:
        return ("confirm", conf)
    if st.resolve_all is not None:
        return ("resolve_all", st.resolve_all)
    if st.resolve is not None:
        return ("resolve", st.resolve)
    if st.ours:
        if st.step == "行动":
            if "play_land" not in skip:
                land = next((h for h in st.hand
                             if "地" in (h.label or "").split(" · ", 1)[-1]), None)
                if land is not None and not st.land_played:
                    return ("play_land", land)
            if "cast_artifact" not in skip:
                art = next((h for h in st.hand if "玛珂" in (h.label or "")), None)
                if art is not None:
                    return ("cast_artifact", art)
            if "advance" not in skip:
                adv = next((b for b in st.buttons if (b.label or "") == "进入开战步骤"), None)
                if adv is not None:
                    return ("advance", adv)
            return None
        adv = next((b for b in st.buttons if (b.label or "").startswith("进入")), None)
        if adv is not None:
            return ("advance", adv)
        end = next((b for b in st.buttons if (b.label or "") in ("结束回合", "结束本回合")), None)
        if end is not None:
            return ("end_turn", end)
        return None
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "results" / "skyfall-mtg-live.json"))
    ap.add_argument("--shots", default=str(Path.home() / ".capy/work/skyfall-mtg/shots"))
    ap.add_argument("--max-steps", type=int, default=120)
    args = ap.parse_args(argv)

    if not args.live:
        print((ROOT / "results" / "skyfall-mtg-prereg.md").read_text()[:800])
        return 0

    from harness.driver_macos import MacDriver
    from harness.elements import Element
    from harness.skyfall import SkyfallModel
    from harness.skyfall_vision import GemmaGrounder

    lock = acquire_screen_lock()
    d = MacDriver(allow_foreground=True, min_idle=0)
    if d.screen_locked():
        print("screen locked; exit 3")
        return 3

    shots = Path(args.shots)
    shots.mkdir(parents=True, exist_ok=True)
    trace: list[Step] = []
    extras: dict = {"protocol": "results/skyfall-mtg-prereg.md", "vision": [], "ocr": [],
                    "ground": [], "decide": []}
    started = time.time()
    model = None
    grounder = None
    try:
        pid, els = launch(d, trace)
        els = navigate(d, els, trace)

        if MODEL.exists():
            model = SkyfallModel(str(MODEL), cache_dir=str(CACHE))
            grounder = GemmaGrounder(model_path=str(MODEL), cache_dir=str(CACHE), model=model)

        acted_turns: dict[int, list[str]] = {}
        done_turn3 = False
        skip: set[str] = set()
        skip_turn = None
        ground_used = {"advance": False, "resolve": False}
        ocr_done: set[int] = set()

        for i in range(args.max_steps):
            t0 = time.time()
            els = relist(d)
            st = parse_state(els)
            if st.turn is not None:
                acted_turns.setdefault(st.turn, [])
            if st.ours and st.step == "行动" and st.turn not in ocr_done and st.hand:
                ocr_done.add(st.turn)
                try:
                    shot = grab(d, pid, shots, f"turn{st.turn}-main")
                    words = ocr(shot.path)
                    hit = ocr_hand_hit(words, [e.label for e in st.hand])
                    hit["turn"] = st.turn
                    extras["ocr"].append(hit)
                except Exception as exc:  # noqa: BLE001
                    extras["ocr"].append({"turn": st.turn, "error": f"{type(exc).__name__}: {exc}"})

            if st.turn != skip_turn:
                skip.clear()
                skip_turn = st.turn
            choice = plan(st, skip)
            step = Step(i=len(trace), phase="play", turn=st.turn, ours=st.ours, step=st.step,
                        hand=[e.label for e in st.hand],
                        stack=("resolve_all" if st.resolve_all else
                               "resolve" if st.resolve else ""))

            # the on-device model's own pick at a main-phase decision
            if (model is not None and st.ours and st.step == "行动" and not st.paused
                    and not st.mulligan and choice is not None):
                cands = list(st.hand) + [b for b in st.buttons if (b.label or "").startswith("进入")]
                if cands:
                    dec = model.decide(INTENT, cands)
                    pick = cands[dec.index].label if dec.index is not None else None
                    rec = {"turn": st.turn, "intent": INTENT, "seen": [c.label for c in cands],
                           "pick": pick, "p": round(dec.p, 3), "margin": round(dec.margin or 0, 2),
                           "ms": round(dec.ms)}
                    extras["decide"].append(rec)
                    step.model = rec

            if choice is None:
                if (st.ours and st.turn is not None and st.turn >= 3
                        and any(a != "advance" for a in acted_turns.get(st.turn, []))):
                    done_turn3 = True
                    step.action = "stop"
                    step.note = "turn>=3 with a legal play"
                    trace.append(step)
                    break
                step.action = "wait"
                step.ms = round((time.time() - t0) * 1000)
                trace.append(step)
                time.sleep(0.8)
                continue

            name, elem = choice
            step.action = name
            step.target = (elem.label or "")[:60]
            if elem is None:
                step.ok = False
                step.note = "no element for action"
                trace.append(step)
                time.sleep(0.8)
                continue

            before = digest(st)
            used_vision = False
            # first advance / first resolve may be driven by the vision grounder
            if (grounder is not None and not ground_used.get(name, True)
                    and name in ("advance", "resolve")):
                try:
                    shot = grab(d, pid, shots, f"ground-{name}")
                    res = grounder.ground(shot, elem.label)
                    inside = (res.point is not None and elem.x <= res.point[0] <= elem.x + elem.w
                              and elem.y <= res.point[1] <= elem.y + elem.h)
                    extras["ground"].append({"action": name, "target": elem.label,
                                             "grid": list(res.grid) if res.grid else None,
                                             "point": list(res.point) if res.point else None,
                                             "box": [elem.x, elem.y, elem.w, elem.h],
                                             "inside": inside, "call_ms": round(res.call_ms)})
                    if res.point is not None:
                        d.click(res.point[0], res.point[1])
                        used_vision = True
                        step.via = "vision"
                except Exception as exc:  # noqa: BLE001
                    extras["ground"].append({"action": name, "error": f"{type(exc).__name__}: {exc}"})

            if not used_vision:
                click_element(d, elem)
                step.via = "pointer"

            time.sleep(0.9 if name != "resolve_all" else 1.2)
            after_els = relist(d)
            after = parse_state(after_els)
            changed = digest(after) != before
            if not changed and used_vision:
                # grounded point missed: fall back to the AX centre, recorded
                ground_used[name] = True
                click_element(d, elem)
                time.sleep(0.9)
                after = parse_state(relist(d))
                changed = digest(after) != before
                step.note = "vision point missed; fell back to AX centre"
            step.ok = changed
            if changed:
                skip.clear()
            else:
                skip.add(name)
            step.ms = round((time.time() - t0) * 1000)
            trace.append(step)
            if changed:
                acted_turns.setdefault(after.turn if after.turn is not None else -1, []).append(name)
            if (after.ours and after.turn is not None and after.turn >= 3
                    and any(a != "advance" for a in acted_turns.get(after.turn, []))):
                done_turn3 = True
                break

        extras["turns_acted"] = {str(k): v for k, v in acted_turns.items()}
        extras["reached_turn3"] = done_turn3
        extras["elapsed_s"] = round(time.time() - started, 1)
    except Exception as exc:  # noqa: BLE001
        extras["error"] = f"{type(exc).__name__}: {exc}"
        extras["elapsed_s"] = round(time.time() - started, 1)
    finally:
        if grounder is not None:
            try:
                grounder.close()
            except Exception:  # noqa: BLE001
                pass
        elif model is not None:
            model.close()
        try:
            st = parse_state(relist(d))
            extras["final"] = digest(st)
            extras["app_alive"] = d.ax.pid_named(APP) is not None
        except Exception as exc:  # noqa: BLE001
            extras["final_error"] = f"{type(exc).__name__}: {exc}"
        lock.close()

    out = {"prereg": "results/skyfall-mtg-prereg.md", "app": APP, "deck": DECK,
           "steps": [s.__dict__ for s in trace], **extras}
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps({"steps": len(trace), "reached_turn3": extras.get("reached_turn3"),
                      "error": extras.get("error"), "out": str(out_path)}, ensure_ascii=False))
    return 0 if (extras.get("reached_turn3") and not extras.get("error")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
