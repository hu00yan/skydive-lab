#!/usr/bin/env python3
"""Groq whisper STT: WER / CER and latency on the TTS command corpus.

    SKYFALL_GROQ_PROXY=http://127.0.0.1:7890 \
        python3 experiments/groq_stt_bench.py --out results/groq-stt-bench.json

Two passes:
  direct  engine.transcribe on each whole WAV — STT ms (upload + decode +
          download, retries included in `attempts`), WER (en) / CER (zh)
  stream  the same WAV replayed in real time through AudioDaemon (energy
          endpoint, 420 ms silence) — speech end -> transcript latency

The corpus is the barge-eval TTS set (ordinary sentences only; en + zh), each
entry has the reference text in its manifest.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.skyfall_audio import (AudioDaemon, KIND_FINAL, GroqWhisperEngine, WavCapture,  # noqa: E402
                                   read_pcm_wav, word_error_rate)

DEFAULT_CORPUS = Path.home() / ".capy/work/barge-eval"


def _chars(text: str) -> list[str]:
    return [c for c in text.lower() if c.isalnum()]


def cer(ref: str, hyp: str) -> float:
    r, h = _chars(ref), _chars(hyp)
    if not r:
        return 0.0 if not h else 1.0
    prev = list(range(len(h) + 1))
    for i, rc in enumerate(r, 1):
        cur = [i]
        for j, hc in enumerate(h, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rc != hc)))
        prev = cur
    return prev[-1] / len(r)


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, max(0, int(round(q / 100.0 * (len(ordered) - 1)))))], 1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="groq_stt_bench.py")
    parser.add_argument("--corpus", default=str(DEFAULT_CORPUS))
    parser.add_argument("--out", default=str(ROOT / "results/groq-stt-bench.json"))
    parser.add_argument("--model", default=None)
    parser.add_argument("--proxy", default=None)
    parser.add_argument("--tries", type=int, default=6)
    parser.add_argument("--kind", default="ordinary")
    parser.add_argument("--langs", default="en,zh")
    parser.add_argument("--no-stream", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--pace", type=float, default=0.0,
                        help="seconds to sleep between requests (Groq free tier is RPM-limited)")
    args = parser.parse_args(argv)

    corpus = Path(args.corpus).expanduser()
    manifest = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))
    langs = [x for x in args.langs.split(",") if x]
    items = [m for m in manifest if m.get("kind") == args.kind and m.get("lang") in langs]
    if args.limit:
        items = items[:args.limit]

    engine = GroqWhisperEngine(model=args.model, proxy=args.proxy, tries=args.tries, language="auto")
    ok, why = engine.available()
    if not ok:
        print("unavailable:", why, file=sys.stderr)
        return 2

    rows: list[dict] = []
    for i, item in enumerate(items, 1):
        pcm, rate = read_pcm_wav(item["wav"])
        lang = "zh" if item["lang"] == "zh" else "en"
        attempts_before = engine.attempts
        t0 = time.perf_counter()
        try:
            res = engine.transcribe(pcm, rate, lang)
            err = cer(item["text"], res.text) if lang == "zh" else word_error_rate(item["text"], res.text)
            row = {"id": item["id"], "lang": lang, "ref": item["text"], "hyp": res.text,
                   "stt_ms": round(res.stt_ms, 1), "attempts": engine.attempts - attempts_before,
                   "err": round(err, 4), "ok": True}
        except Exception as exc:  # noqa: BLE001
            row = {"id": item["id"], "lang": lang, "ref": item["text"], "hyp": "",
                   "stt_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                   "attempts": engine.attempts - attempts_before, "err": 1.0, "ok": False,
                   "error": str(exc)[:200]}
        rows.append(row)
        if args.pace > 0:
            time.sleep(args.pace)
        metric = "CER" if lang == "zh" else "WER"
        print(f"[{i}/{len(items)}] {item['id']} {metric}={row['err']:.2f} "
              f"stt={row['stt_ms']:.0f}ms tries={row['attempts']} "
              f"hyp={row['hyp']!r}", flush=True)

    stream_rows: list[dict] = []
    if not args.no_stream:
        for i, item in enumerate(items, 1):
            daemon = AudioDaemon(engine=engine, capture=WavCapture(item["wav"], realtime=True),
                                 language="zh" if item["lang"] == "zh" else "en")
            daemon.start()
            final = None
            deadline = time.perf_counter() + 60.0
            while time.perf_counter() < deadline and final is None:
                for ch in daemon.poll():
                    if ch.kind == KIND_FINAL:
                        final = ch
                        break
                if final is None:
                    time.sleep(0.01)
            daemon.stop()
            if final is not None:
                row = {"id": item["id"], "lang": item["lang"], "text": final.detail["text"],
                       "stt_ms": final.detail["stt_ms"],
                       "latency_ms": final.detail["latency_ms"],
                       "audio_ms": final.detail["audio_ms"]}
            else:
                row = {"id": item["id"], "lang": item["lang"], "error": daemon.error or "no transcript"}
            stream_rows.append(row)
            print(f"  stream [{i}/{len(items)}] {item['id']} "
                  f"end->transcript={row.get('latency_ms')} ms  stt={row.get('stt_ms')} ms",
                  flush=True)

    def agg(lang: str) -> dict:
        sel = [r for r in rows if r["lang"] == lang]
        if not sel:
            return {}
        stt = [r["stt_ms"] for r in sel if r["ok"]]
        return {
            "n": len(sel), "ok": sum(1 for r in sel if r["ok"]),
            "metric": "CER" if lang == "zh" else "WER",
            "err": round(sum(r["err"] for r in sel) / len(sel), 4),
            "stt_ms": {"p50": _pct(stt, 50), "p95": _pct(stt, 95), "max": max(stt) if stt else None},
        }

    stream_lat = [r["latency_ms"] for r in stream_rows if r.get("latency_ms") is not None]
    payload = {
        "when": time.strftime("%Y-%m-%d %H:%M:%S"), "engine": engine.name, "model": engine.model,
        "url": engine.url, "corpus": str(corpus), "kind": args.kind,
        "calls": engine.calls, "attempts": engine.attempts,
        "summary": {"en": agg("en"), "zh": agg("zh"),
                    "end_to_transcript_ms": {"n": len(stream_lat), "p50": _pct(stream_lat, 50),
                                             "p95": _pct(stream_lat, 95),
                                             "max": max(stream_lat) if stream_lat else None}},
        "rows": rows, "stream": stream_rows,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    print(json.dumps(payload["summary"], indent=2))
    print("written:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
