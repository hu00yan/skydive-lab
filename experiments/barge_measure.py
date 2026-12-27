#!/usr/bin/env python3
"""Measure the always-on barge-in listener (harness/skyfall_barge.py).

    barge_measure.py false-triggers   # ordinary/near/positive/noise WAVs
    barge_measure.py latency          # keyword end -> loop halt, real-time
    barge_measure.py cpu              # idle vs speech CPU of the listener
    barge_measure.py soak --minutes 30  # real-time RSS over 30 minutes

Results are JSON written under ~/.capy/work/barge-eval/results/ and printed.
The listener runs on the real Qwen3-ASR engine (unless --engine whisper); the
loop is the real SkyfallLoop with a fake tree so no screen is touched and no
microphone is opened (WAV replay through the same capture interface).
"""

from __future__ import annotations

import argparse
import array
import json
import os
import random
import resource
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.elements import Element  # noqa: E402
from harness.policy import Choice  # noqa: E402
from harness.skyfall_audio import (WavCapture, discover_engine, pcm_to_wav_bytes,  # noqa: E402
                                   read_pcm_wav)
from harness.skyfall_barge import (KIND_BARGE, STOP_WORDS, BargeListener,  # noqa: E402
                                   QwenAsrEngine, match_stop_words)
from harness.skyfall_loop import Change, SkyfallLoop  # noqa: E402
from harness.verify import Verdict  # noqa: E402

WORK = Path.home() / ".capy/work/barge-eval"
CORPUS = WORK / "corpus"
MANIFEST = WORK / "manifest.json"
RESULTS = WORK / "results"
RATE = 16000


def cpu_s() -> float:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    return ru.ru_utime + ru.ru_stime


def rss_kb(pid: int | None = None) -> int:
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid or os.getpid())],
                         capture_output=True, text=True).stdout.strip()
    return int(out) if out.isdigit() else 0


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return round(ordered[idx], 1)


def stats(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "p50": None, "p95": None, "p99": None, "max": None,
                "mean": None}
    return {"n": len(values), "p50": pct(values, 0.5), "p95": pct(values, 0.95),
            "p99": pct(values, 0.99), "max": round(max(values), 1),
            "mean": round(sum(values) / len(values), 1)}


def make_engine(kind: str):
    if kind == "whisper":
        return discover_engine(language=None)
    return QwenAsrEngine()


def run_wav_listener(wav_path: str | Path, engine, *, noise_amp: float = 0.0,
                     seed: int = 11) -> tuple[list[Change], BargeListener, float]:
    """Offline (non real-time, blocking) pass of one WAV through the listener."""
    pcm, rate = read_pcm_wav(wav_path)
    if noise_amp > 0:
        rng = random.Random(seed)
        n = len(pcm) // 2
        a = array.array("h")
        a.frombytes(pcm)
        for i in range(n):
            a[i] = max(-32768, min(32767, a[i] + int(rng.gauss(0.0, noise_amp))))
        pcm = a.tobytes()
    tmp = WORK / "tmp_mix.wav"
    tmp.write_bytes(pcm_to_wav_bytes(pcm, rate))
    listener = BargeListener(engine=engine,
                             capture_factory=lambda: WavCapture(tmp, realtime=False),
                             blocking=True)
    t0 = time.perf_counter()
    cpu0 = cpu_s()
    listener.start()
    changes: list[Change] = []
    deadline = time.time() + 120.0
    while time.time() < deadline:
        changes.extend(listener.poll())
        if listener.done:
            break
        time.sleep(0.002)
    listener.stop()
    changes.extend(listener.poll())
    wall = time.perf_counter() - t0
    cpu = cpu_s() - cpu0
    return changes, listener, cpu


# ---------------------------------------------------------------- false triggers


def false_triggers(args) -> dict:
    rows = json.loads(MANIFEST.read_text())
    engine = make_engine(args.engine)
    ok, why = engine.available()
    if not ok:
        raise SystemExit(f"engine unavailable: {why}")
    # warm the model so load time is not attributed to the first file
    _, listener, _ = run_wav_listener(CORPUS / "positive_en_00.wav", engine)
    out_rows: list[dict] = []
    t_start = time.perf_counter()
    cpu_start = cpu_s()
    for r in rows:
        if r["kind"] == "noise" and r["id"] != "noise_room_tone":
            continue
        changes, listener, cpu = run_wav_listener(r["wav"], engine)
        s = listener.summary()
        barges = [c for c in changes if c.kind == KIND_BARGE]
        row = {
            "id": r["id"], "kind": r["kind"], "lang": r["lang"], "text": r["text"],
            "triggered": bool(barges), "keyword": barges[0].detail["keyword"] if barges else None,
            "heard": barges[0].detail["text"] if barges else (s["texts"][-1] if s["texts"] else ""),
            "chunks": s["chunks"], "audio_ms": s["audio_ms"], "cpu_s": round(cpu, 3),
            "texts": s["texts"],
        }
        out_rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)

    # noise-mixed arms: ordinary speech + gaussian noise
    noise_rows: list[dict] = []
    for amp in (120.0, 400.0):
        for r in rows:
            if r["kind"] != "ordinary":
                continue
            changes, listener, cpu = run_wav_listener(r["wav"], engine, noise_amp=amp)
            barges = [c for c in changes if c.kind == KIND_BARGE]
            s = listener.summary()
            noise_rows.append({
                "id": r["id"], "kind": f"noisy_{int(amp)}", "lang": r["lang"], "amp": amp,
                "text": r["text"], "triggered": bool(barges),
                "keyword": barges[0].detail["keyword"] if barges else None,
                "heard": barges[0].detail["text"] if barges else (s["texts"][-1] if s["texts"] else ""),
                "chunks": s["chunks"], "cpu_s": round(cpu, 3), "texts": s["texts"],
            })
            print(json.dumps(noise_rows[-1], ensure_ascii=False), flush=True)

    by_kind: dict[str, dict] = {}
    for row in out_rows + noise_rows:
        k = row["kind"]
        b = by_kind.setdefault(k, {"n": 0, "triggers": 0})
        b["n"] += 1
        b["triggers"] += 1 if row["triggered"] else 0
    for k, b in by_kind.items():
        b["rate"] = round(b["triggers"] / b["n"], 4) if b["n"] else None
    total_wall = time.perf_counter() - t_start
    total_cpu = cpu_s() - cpu_start
    audio_s = sum(r["audio_ms"] for r in out_rows) / 1000.0
    result = {
        "engine": engine.name, "stop_words": list(STOP_WORDS),
        "by_kind": by_kind, "rows": out_rows, "noise_rows": noise_rows,
        "wall_s": round(total_wall, 1), "cpu_s": round(total_cpu, 1),
        "audio_s": round(audio_s, 1),
        "cpu_per_audio_s": round(total_cpu / audio_s, 3) if audio_s else None,
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "false_triggers.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print(json.dumps({"by_kind": by_kind}, indent=2))
    return result


# -------------------------------------------------------------------- latency


def trim_tail(pcm: bytes, rate: int, *, frame_ms: int = 30, threshold: float = 250.0) -> bytes:
    """Cut trailing silence so the keyword's acoustic end is the clip's end."""
    step = int(rate * frame_ms / 1000) * 2
    end = 0
    for off in range(0, len(pcm), step):
        chunk = pcm[off:off + step]
        a = array.array("h")
        a.frombytes(chunk[:len(chunk) // 2 * 2])
        if a and (sum(v * v for v in a) / len(a)) ** 0.5 >= threshold:
            end = off + len(chunk)
    return pcm[:end]


def build_latency_wav(keyword_wav: Path, trail_wav: Path, out: Path,
                      lead_ms: float = 300.0) -> float:
    """[lead silence][keyword clip trimmed] + [400 ms gap][trailing ordinary speech]
    Returns the keyword acoustic end time in seconds from the start of the file."""
    kw, rate = read_pcm_wav(keyword_wav)
    kw = trim_tail(kw, rate)
    trail, _ = read_pcm_wav(trail_wav)
    lead = b"\x00\x00" * int(rate * lead_ms / 1000)
    gap = b"\x00\x00" * int(rate * 400 / 1000)
    out.write_bytes(pcm_to_wav_bytes(lead + kw + gap + trail[:int(rate * 1.6) * 2], rate))
    return (len(lead) + len(kw)) / 2 / rate


class TickSource:
    """The listener's barge events + a steady fake screen-change tick."""

    def __init__(self, listener: BargeListener, period: float = 0.12):
        self.listener = listener
        self.period = period
        self.last = time.perf_counter()
        self.ticks = 0

    def poll(self):
        out = self.listener.poll()
        now = time.perf_counter()
        if now - self.last >= self.period:
            self.last = now
            self.ticks += 1
            out.append(Change(now, "fake", "tick", {"seq": self.ticks}))
        return out


def make_running_loop(listener: BargeListener):
    state = {"n": 0, "halt_at": None}

    def observe():
        time.sleep(0.05)
        return [Element("button", f"Run {state['n'] % 2}", 100, 100, 80, 30, "code")]

    def act(_action):
        state["n"] += 1
        time.sleep(0.02)

    def verify(before, after, choice):
        return Verdict(len(before) != len(after) or before[0].label != after[0].label,
                       "tree re-read", 0.9)

    class Policy:
        def choose(self, query, elements):
            return Choice(element=elements[0], by="pruner", ms=0.1)

    source = TickSource(listener)
    loop = SkyfallLoop("click run", source=source, observe=observe, policy=Policy(),
                       act=act, verify=verify, barge=lambda c: c.kind == KIND_BARGE)
    return loop, state


def latency(args) -> dict:
    engine = make_engine(args.engine)
    ok, why = engine.available()
    if not ok:
        raise SystemExit(f"engine unavailable: {why}")
    # warm load
    run_wav_listener(CORPUS / "positive_en_00.wav", engine)
    keywords = [
        ("positive_en_00.wav", "stop"), ("positive_en_01.wav", "wait"),
        ("positive_en_02.wav", "cancel"), ("positive_en_03.wav", "stop"),
        ("positive_en_04.wav", "wait"), ("positive_en_05.wav", "cancel"),
        ("positive_zh_08.wav", "等等"), ("positive_zh_09.wav", "停"),
        ("positive_zh_10.wav", "不对"), ("positive_zh_12.wav", "等等"),
        ("positive_zh_13.wav", "停"), ("positive_zh_14.wav", "不对"),
    ]
    trail = CORPUS / "ordinary_en_00.wav"
    trials: list[dict] = []
    for rep in range(args.repeats):
        for kw_file, kw in keywords:
            out = WORK / "tmp_latency.wav"
            kw_end_s = build_latency_wav(CORPUS / kw_file, trail, out)
            captures: list[WavCapture] = []

            def factory():
                cap = WavCapture(out, realtime=True)
                captures.append(cap)
                return cap

            listener = BargeListener(engine=engine, capture_factory=factory)
            loop, state = make_running_loop(listener)
            listener.start()
            t_loop = threading.Thread(target=loop.run, kwargs={"seconds": 6.0, "wait_ms": 5},
                                      daemon=True)
            t_loop.start()
            deadline = time.time() + 6.0
            while time.time() < deadline and not loop.halted:
                time.sleep(0.002)
            halt_at = time.perf_counter()
            t_loop.join(timeout=2.0)
            listener.stop()
            started = captures[0].started_at if captures else None
            kw_end_at = (started or 0.0) + kw_end_s
            hits = listener.stats["hits"]
            ev = hits[0]["emitted_at"] if hits else None
            row = {
                "keyword": kw, "file": kw_file, "rep": rep,
                "heard": hits[0]["text"] if hits else None,
                "halted": bool(loop.halted),
                "loop_att": loop.stats()["attempts"],
                "kw_end_at": kw_end_at,
                "total_ms": round((halt_at - kw_end_at) * 1000.0, 1) if started else None,
                "listener_ms": round((ev - kw_end_at) * 1000.0, 1) if ev else None,
                "loop_ms": round((halt_at - ev) * 1000.0, 1) if ev else None,
                "stt_ms": round(hits[0]["stt_ms"], 1) if hits else None,
                "chunk_audio_ms": round(hits[0]["audio_ms"], 1) if hits else None,
                "engine": engine.name,
            }
            trials.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)

    totals = [r["total_ms"] for r in trials if r["total_ms"] is not None]
    listener_ms = [r["listener_ms"] for r in trials if r["listener_ms"] is not None]
    loop_ms = [r["loop_ms"] for r in trials if r["loop_ms"] is not None]
    by_lang: dict[str, dict] = {}
    for r in trials:
        lang = "zh" if any("\u4e00" <= ch <= "\u9fff" for ch in (r["heard"] or r["keyword"])) else "en"
        by_lang.setdefault(lang, []).append(r)
    result = {
        "engine": engine.name, "chunk_ms": 200.0, "repeats": args.repeats,
        "detected": sum(1 for r in trials if r["halted"]), "n": len(trials),
        "total_ms": stats(totals), "listener_ms": stats(listener_ms),
        "loop_ms": stats(loop_ms),
        "by_lang": {lang: stats([r["total_ms"] for r in rows
                                 if r["total_ms"] is not None])
                    for lang, rows in by_lang.items()},
        "trials": trials,
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "latency.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print(json.dumps({k: result[k] for k in
                      ("engine", "detected", "n", "total_ms", "listener_ms", "loop_ms",
                       "by_lang")}, indent=2))
    return result


# ------------------------------------------------------------------------ cpu


def cpu_arm(args) -> dict:
    engine = make_engine(args.engine)
    ok, why = engine.available()
    if not ok:
        raise SystemExit(f"engine unavailable: {why}")
    rows = json.loads(MANIFEST.read_text())
    arms: list[dict] = []
    # warm
    run_wav_listener(CORPUS / "positive_en_00.wav", engine)

    # 1) idle: 30 s WAV of room tone
    room = CORPUS / "noise_room_tone.wav"
    pcm, rate = read_pcm_wav(room)
    idle_file = WORK / "tmp_idle30.wav"
    idle_file.write_bytes(pcm_to_wav_bytes(pcm * 2, rate))
    cpu0, t0 = cpu_s(), time.perf_counter()
    listener = BargeListener(engine=engine, capture_factory=lambda: WavCapture(idle_file, realtime=True))
    listener.start()
    while not listener.done and time.perf_counter() - t0 < 45.0:
        time.sleep(0.05)
    listener.stop()
    wall = time.perf_counter() - t0
    cpu = cpu_s() - cpu0
    arms.append({"arm": "idle_room_tone", "wall_s": round(wall, 2), "cpu_s": round(cpu, 3),
                 "cpu_pct": round(cpu / wall * 100, 2), "chunks": listener.summary()["chunks"],
                 "frames": listener.summary()["frames"]})

    # 2) speech: all ordinary en/zh spoken back to back, real-time paced
    speech_pcm = b"".join(read_pcm_wav(CORPUS / (r["id"] + ".wav"))[0]
                          for r in rows if r["kind"] == "ordinary")
    speech_file = WORK / "tmp_speech.wav"
    speech_file.write_bytes(pcm_to_wav_bytes(speech_pcm, rate))
    audio_s = len(speech_pcm) / 2 / rate
    cpu0, t0 = cpu_s(), time.perf_counter()
    listener = BargeListener(engine=engine, capture_factory=lambda: WavCapture(speech_file, realtime=True))
    listener.start()
    while not listener.done and time.perf_counter() - t0 < audio_s + 30.0:
        time.sleep(0.05)
    listener.stop()
    wall = time.perf_counter() - t0
    cpu = cpu_s() - cpu0
    s = listener.summary()
    arms.append({"arm": "ordinary_speech", "wall_s": round(wall, 2), "audio_s": round(audio_s, 2),
                 "cpu_s": round(cpu, 3), "cpu_pct": round(cpu / wall * 100, 2),
                 "cpu_per_audio_min": round(cpu / audio_s * 60.0, 2),
                 "chunks": s["chunks"], "chunk_stt_ms": s["chunk_stt_ms"]})

    result = {"engine": engine.name, "arms": arms}
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "cpu.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
    return result


# ----------------------------------------------------------------------- soak


def soak(args) -> dict:
    engine = make_engine(args.engine)
    ok, why = engine.available()
    if not ok:
        raise SystemExit(f"engine unavailable: {why}")
    rows = json.loads(MANIFEST.read_text())
    speech = [r for r in rows if r["kind"] in ("ordinary", "positive")]
    # Build a mixed audio loop: speech files with 700 ms gaps, cycled.
    pieces: list[bytes] = []
    gap = b"\x00\x00" * int(RATE * 0.7)
    i = 0
    total_s = 0.0
    while total_s < args.minutes * 60.0 + 5.0:
        pcm, rate = read_pcm_wav(speech[i % len(speech)]["wav"])
        pieces.append(pcm + gap)
        total_s += (len(pcm) + len(gap)) / 2 / rate
        i += 1
    loop_file = WORK / "tmp_soak.wav"
    loop_file.write_bytes(pcm_to_wav_bytes(b"".join(pieces), RATE))
    samples: list[dict] = []
    listener = BargeListener(engine=engine, capture_factory=lambda: WavCapture(loop_file, realtime=True))
    rss0 = rss_kb()
    cpu0, t0 = cpu_s(), time.perf_counter()
    listener.start()
    next_sample = t0 + 30.0
    while time.perf_counter() - t0 < args.minutes * 60.0:
        time.sleep(1.0)
        now = time.perf_counter()
        if now >= next_sample:
            s = listener.summary()
            samples.append({"t_s": round(now - t0, 1), "rss_kb": rss_kb(),
                            "chunks": s["chunks"], "hits": s["hits"],
                            "audio_s": round(s["audio_ms"] / 1000.0, 1), "cpu_s": round(cpu_s() - cpu0, 2)})
            print(json.dumps(samples[-1]), flush=True)
            next_sample = now + 30.0
    listener.stop()
    wall = time.perf_counter() - t0
    cpu = cpu_s() - cpu0
    s = listener.summary()
    result = {
        "engine": engine.name, "minutes": args.minutes, "wall_s": round(wall, 1),
        "audio_s": round(s["audio_ms"] / 1000.0, 1), "chunks": s["chunks"],
        "hits": s["hits"], "chunk_stt_ms": s["chunk_stt_ms"],
        "rss_start_kb": rss0, "rss_end_kb": rss_kb(),
        "rss_delta_kb": rss_kb() - rss0,
        "rss_min_kb": min([x["rss_kb"] for x in samples] + [rss0]),
        "rss_max_kb": max([x["rss_kb"] for x in samples] + [rss_kb()]),
        "cpu_s": round(cpu, 1), "cpu_pct": round(cpu / wall * 100, 2),
        "samples": samples,
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "soak.json").write_text(json.dumps(result, indent=2))
    print(json.dumps({k: v for k, v in result.items() if k != "samples"}, indent=2))
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 experiments/barge_measure.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("false-triggers", "latency", "cpu", "soak"):
        p = sub.add_parser(name)
        p.add_argument("--engine", default="qwen3", choices=("qwen3", "whisper"))
        if name == "latency":
            p.add_argument("--repeats", type=int, default=2)
        if name == "soak":
            p.add_argument("--minutes", type=float, default=30.0)
    args = ap.parse_args(argv)
    RESULTS.mkdir(parents=True, exist_ok=True)
    fn = {"false-triggers": false_triggers, "latency": latency, "cpu": cpu_arm,
          "soak": soak}[args.cmd]
    fn(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
