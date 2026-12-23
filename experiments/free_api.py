#!/usr/bin/env python3
"""One free API model as a label picker, with its price on every call.

`prime-inference/PrimeIntellect/INTELLECT-4-free` through the local Magpie
gateway: zero cost, text-only, and it reasons before it answers, so the output
budget has to be large enough that the reasoning does not eat the answer (the
crew rule: 2500 returns 502 with everything spent on thinking).

It only ever picks an id from a list we hand it. It never invents a point, and
it never sees an image -- which is exactly why the matrix has no
`vision x freeapi` cell.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:3425/v1"
MODEL = "prime-inference/PrimeIntellect/INTELLECT-4-free"
LETTERS = ([chr(c) for c in range(ord("A"), ord("Z") + 1)]
           + [chr(c) for c in range(ord("a"), ord("z") + 1) if chr(c) != "n"])

SYSTEM = ("You pick the one UI element that best matches a task. The list gives "
          "each element an id, a role and its accessibility label. If no element "
          "fits, answer none. Reply with only the element id, one letter, or none.")


def ask(instruction: str, lines: list[str], *, tries: int = 3,
        max_tokens: int = 8000) -> dict:
    """One call. Returns the picked index, the raw reply, tokens and ms."""
    listing = "\n".join(f"{LETTERS[i]} {line}" for i, line in enumerate(lines))
    user = f"Elements:\n{listing}\n\nTask: {instruction}\nReply with only the id or none."
    body = json.dumps({"model": MODEL, "temperature": 0, "max_tokens": max_tokens,
                       "messages": [{"role": "system", "content": SYSTEM},
                                    {"role": "user", "content": user}]}).encode()
    last: dict = {"index": None, "raw": "", "ms": 0.0, "tokens_in": 0, "tokens_out": 0}
    for attempt in range(tries):
        started = time.perf_counter()
        try:
            req = urllib.request.Request(f"{BASE}/chat/completions", data=body,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=180) as response:
                payload = json.load(response)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last.update(raw=f"error: {exc}", ms=(time.perf_counter() - started) * 1000)
            time.sleep(2.0 * (attempt + 1))
            continue
        ms = (time.perf_counter() - started) * 1000
        usage = payload.get("usage") or {}
        text = ((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        index = parse(text, len(lines))
        last = {"index": index, "raw": text.strip()[:80], "ms": round(ms, 1),
                "tokens_in": usage.get("prompt_tokens"),
                "tokens_out": usage.get("completion_tokens"),
                "reasoning": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                "cost": (usage.get("cost") or 0)}
        if index is not None or "none" in text.lower():
            return last
        time.sleep(1.0)
    return last


def parse(text: str, n: int) -> int | None:
    """The last bare id in the reply; `none` and prose fall back to nothing."""
    cleaned = (text or "").strip().strip(".`* ")
    if not cleaned:
        return None
    if re.fullmatch(r"(?i)none", cleaned):
        return None
    match = re.search(r"(?<![A-Za-z])([A-Za-z])(?![A-Za-z])", cleaned)
    if not match:
        return None
    letter = match.group(1)
    if letter not in LETTERS:
        return None
    index = LETTERS.index(letter)
    return index if index < n else None
