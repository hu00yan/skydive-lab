"""Provider presets + a connectivity doctor.

Keys are read from the environment and never printed. `doctor` answers one
question: from *this* shell, which endpoint can actually be reached, and does
it accept the key we hold?
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    key_env: str
    model: str
    models_path: str = "/models"

    @property
    def key(self) -> str:
        return os.environ.get(self.key_env, "")


PRESETS = {
    "openrouter": Provider("openrouter", "https://openrouter.ai/api/v1",
                           "OPENROUTER_API_KEY", "qwen/qwen3-vl-30b-a3b-instruct"),
    "dashscope": Provider("dashscope", "https://dashscope.aliyuncs.com/compatible-mode/v1",
                          "DASHSCOPE_API_KEY", "qwen3-vl-plus"),
    "deepseek": Provider("deepseek", "https://api.deepseek.com/v1",
                         "DEEPSEEK_API_KEY", "deepseek-chat"),
    "groq": Provider("groq", "https://api.groq.com/openai/v1",
                     "GROQ_API_KEY", "meta-llama/llama-4-scout-17b-16e-instruct"),
    "cerebras": Provider("cerebras", "https://api.cerebras.ai/v1",
                         "CEREBRAS_API_KEY", "llama-4-scout-17b-16e-instruct"),
}


def tls_reachable(host: str, port: int = 443, timeout: float = 5.0) -> tuple[bool, str]:
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=host) as tls:
                return True, f"tls ok ({tls.version()})"
    except Exception as exc:  # noqa: BLE001 - we want the reason verbatim
        return False, f"{type(exc).__name__}: {exc}"


def probe(provider: Provider, timeout: float = 8.0) -> dict:
    host = urllib.request.urlparse(provider.base_url).hostname
    ok, detail = tls_reachable(host)
    result = {"provider": provider.name, "host": host, "tls": detail, "key": bool(provider.key)}
    if not ok:
        return result
    if not provider.key:
        result["http"] = "skipped (no key in env)"
        return result
    req = urllib.request.Request(
        provider.base_url.rstrip("/") + provider.models_path,
        headers={"Authorization": f"Bearer {provider.key}"},
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(4000)
            result["http"] = resp.status
            try:
                data = json.loads(body)
                names = [m.get("id", "") for m in data.get("data", [])][:5]
                result["models_sample"] = names
            except json.JSONDecodeError:
                pass
    except urllib.error.HTTPError as exc:
        result["http"] = exc.code
        result["body"] = exc.read(300).decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        result["http"] = f"{type(exc).__name__}: {exc}"
    result["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return result


def main() -> None:
    print(f"{'provider':<12} {'tls':<34} {'http':<10} latency")
    for name, provider in PRESETS.items():
        r = probe(provider)
        print(f"{name:<12} {r['tls'][:33]:<34} {str(r.get('http', '-'))[:9]:<10} "
              f"{r.get('latency_ms', '-')}")
        if r.get("models_sample"):
            print(f"{'':<12} models: {', '.join(r['models_sample'])}")
        if r.get("body"):
            print(f"{'':<12} note: {r['body'][:160]}")


if __name__ == "__main__":
    main()
