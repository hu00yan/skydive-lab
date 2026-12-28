"""Skyfall planning modes: local, hybrid, cloud.

Every mode keeps the deterministic fast path: instant grammar and the
instruction templates run first; a model is asked only when the instruction
falls outside them.

    local   deterministic -> local small model (llama.cpp, MiniCPM/Qwen class)
    hybrid  deterministic -> local model -> cloud model for hard plans
    cloud   deterministic -> cloud model (OpenAI-compatible, user key)

The same OpenAI-compatible chat call serves both the local llama-server and a
cloud endpoint; only where it runs and whether it needs the network differs.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

MODES = ("local", "hybrid", "cloud")
DEFAULT_CONFIG_PATH = Path.home() / "Library/Application Support/SkyDiveLab/config.json"
DEFAULT_LOCAL_MODEL = Path.home() / ".capy/work/skyfall-models/MiniCPM4-0.5B-Q4_K_M.gguf"
DEFAULT_LOCAL_PORT = 18181
DEFAULT_CLOUD_BASE_URL = "http://127.0.0.1:3425/v1"
DEFAULT_CLOUD_MODEL = "prime-inference/PrimeIntellect/INTELLECT-4-free"
DEFAULT_PLANNER_PROVIDER = "magpie"
DEFAULT_ANTSEED_BASE_URL = "http://127.0.0.1:8379/v1"
DEFAULT_ANTSEED_MODEL = "nvidia-nemotron-3-5-lightning-30b-a3b"
DEFAULT_ANTSEED_KEY_FILE = Path.home() / ".config/antseed/key.txt"
STATE_DIR = Path.home() / ".capy/work/skyfall-models"


class LocalModelError(RuntimeError):
    pass


@dataclass
class PlannerStats:
    """What the model half of a planner actually did, for the report."""

    model_calls: int = 0
    network_calls: int = 0
    backends: list[str] = field(default_factory=list)
    ms: list[float] = field(default_factory=list)

    def note(self, backend: str, ms: float, *, network: bool) -> None:
        self.model_calls += 1
        if network:
            self.network_calls += 1
        if backend not in self.backends:
            self.backends.append(backend)
        self.ms.append(round(ms, 1))

    def as_dict(self) -> dict:
        return {
            "planner_calls": self.model_calls,
            "planner_network": self.network_calls > 0,
            "planner_backends": list(self.backends),
            "planner_ms": list(self.ms),
        }


def _defaults() -> dict:
    return {
        "mode": "hybrid",
        "local_model": str(DEFAULT_LOCAL_MODEL),
        "local_port": DEFAULT_LOCAL_PORT,
        "local_base_url": "",
        "planner_provider": DEFAULT_PLANNER_PROVIDER,
        "cloud_base_url": DEFAULT_CLOUD_BASE_URL,
        "cloud_model": DEFAULT_CLOUD_MODEL,
        "cloud_max_tokens": 6000,
        "api_key": "",
        "antseed_base_url": DEFAULT_ANTSEED_BASE_URL,
        "antseed_model": DEFAULT_ANTSEED_MODEL,
        "antseed_key_file": str(DEFAULT_ANTSEED_KEY_FILE),
        "stt_engine": "mlx",
        "min_idle_seconds": 300,
    }


def load_config(path: str | Path | None = None) -> dict:
    """Defaults, then the app's config file, then environment overrides."""
    cfg = _defaults()
    chosen = path or os.environ.get("SKYFALL_CONFIG") or DEFAULT_CONFIG_PATH
    p = Path(chosen).expanduser()
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if isinstance(data, dict):
            for key in cfg:
                if key in data and data[key] not in (None, ""):
                    cfg[key] = data[key]
            # the app writes snake_case, accept its camelCase variants too
            aliases = {
                "local_model": "localModel", "local_port": "localPort",
                "local_base_url": "localBaseURL", "cloud_base_url": "cloudBaseURL",
                "cloud_model": "cloudModel", "stt_engine": "sttEngine",
                "min_idle_seconds": "minIdleSeconds",
                "planner_provider": "plannerProvider",
                "antseed_base_url": "antseedBaseURL",
                "antseed_model": "antseedModel",
                "antseed_key_file": "antseedKeyFile",
            }
            for snake, camel in aliases.items():
                if camel in data and data[camel] not in (None, ""):
                    cfg[snake] = data[camel]
    env_map = {
        "SKYFALL_MODE": "mode",
        "SKYFALL_LOCAL_MODEL": "local_model",
        "SKYFALL_LOCAL_PORT": "local_port",
        "SKYFALL_LOCAL_BASE_URL": "local_base_url",
        "SKYFALL_CLOUD_BASE_URL": "cloud_base_url",
        "SKYFALL_CLOUD_MODEL": "cloud_model",
        "SKYFALL_API_KEY": "api_key",
        "SKYFALL_PLANNER_PROVIDER": "planner_provider",
        "SKYFALL_ANTSEED_BASE_URL": "antseed_base_url",
        "SKYFALL_ANTSEED_MODEL": "antseed_model",
        "SKYFALL_ANTSEED_KEY_FILE": "antseed_key_file",
    }
    for env, key in env_map.items():
        if os.environ.get(env):
            cfg[key] = os.environ[env]
    if cfg.get("local_port"):
        cfg["local_port"] = int(cfg["local_port"])
    if cfg.get("min_idle_seconds") is not None:
        cfg["min_idle_seconds"] = int(cfg["min_idle_seconds"])
    mode = str(cfg.get("mode") or "hybrid").strip().lower()
    cfg["mode"] = mode if mode in MODES else "hybrid"
    cfg["api_key"] = os.environ.get("SKYFALL_API_KEY", cfg.get("api_key") or "")
    return cfg


def _chat_completion(url: str, model: str, prompt: str, *, api_key: str = "",
                     max_tokens: int = 1024, timeout: float = 120.0,
                     retries: int = 3) -> str:
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0,
    }).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    last: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=body, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return (data["choices"][0]["message"].get("content") or "")
        except (urllib.error.HTTPError, urllib.error.URLError, OSError, KeyError,
                ValueError) as exc:
            last = exc
            if attempt + 1 < retries:
                time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"planner model {model} at {url}: {last}")


class LlamaCppServer:
    """A warm llama-server child, reused across calls and CLI invocations."""

    def __init__(self, model_path: str | Path, port: int = DEFAULT_LOCAL_PORT,
                 context: int = 4096, gpu_layers: int = 99,
                 state_dir: str | Path = STATE_DIR):
        self.model_path = Path(model_path).expanduser()
        self.port = int(port)
        self.context = context
        self.gpu_layers = gpu_layers
        self.state_dir = Path(state_dir).expanduser()
        self.base_url = f"http://127.0.0.1:{self.port}/v1"

    def healthy(self) -> bool:
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/health", timeout=1.0) as resp:
                return resp.status == 200
        except Exception:  # noqa: BLE001
            return False

    def ensure(self, wait_s: float = 60.0) -> None:
        marker = self.state_dir / f"llama-server-{self.port}.model"
        if self.healthy():
            try:
                served = marker.read_text(encoding="utf-8").strip()
            except OSError:
                served = ""
            if served == str(self.model_path):
                return
            # a warm server with a different model (or unknown provenance):
            # restart it so the configured model is the one answering
            stop_local_server(self.port, self.state_dir)
            time.sleep(0.5)
        if not self.model_path.exists():
            raise LocalModelError(f"local model not found: {self.model_path}")
        binary = shutil.which("llama-server") or (
            "/opt/homebrew/bin/llama-server"
            if Path("/opt/homebrew/bin/llama-server").exists() else None)
        if not binary:
            raise LocalModelError("llama-server is not installed")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.state_dir / f"llama-server-{self.port}.log"
        log = open(log_path, "ab")
        try:
            proc = subprocess.Popen(
                [binary, "-m", str(self.model_path), "--host", "127.0.0.1",
                 "--port", str(self.port), "-c", str(self.context),
                 "-ngl", str(self.gpu_layers), "--no-webui"],
                stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                cwd=str(self.state_dir), start_new_session=True)
        finally:
            log.close()
        (self.state_dir / f"llama-server-{self.port}.pid").write_text(
            f"{proc.pid}\n", encoding="utf-8")
        marker.write_text(str(self.model_path), encoding="utf-8")
        deadline = time.perf_counter() + wait_s
        while time.perf_counter() < deadline:
            if proc.poll() is not None:
                tail = ""
                try:
                    tail = log_path.read_text(encoding="utf-8", errors="replace")[-400:]
                except OSError:
                    pass
                raise LocalModelError(f"llama-server exited {proc.returncode}: {tail}")
            if self.healthy():
                return
            time.sleep(0.25)
        raise LocalModelError(f"llama-server did not become ready in {wait_s:.0f} s")


def local_complete(config: dict, stats: PlannerStats) -> Callable[[str], str]:
    """`complete(prompt) -> str` against a local model, no network."""
    base_url = str(config.get("local_base_url") or "").strip()
    server: LlamaCppServer | None = None
    if base_url:
        url = base_url.rstrip("/") + "/chat/completions"
        model = str(config.get("local_model_name") or "local")
    else:
        server = LlamaCppServer(config.get("local_model") or DEFAULT_LOCAL_MODEL,
                                int(config.get("local_port") or DEFAULT_LOCAL_PORT))
        url = ""
        model = "local"

    def complete(prompt: str) -> str:
        nonlocal url
        if server is not None:
            server.ensure()
            url = server.base_url + "/chat/completions"
        started = time.perf_counter()
        try:
            text = _chat_completion(url, model, prompt, max_tokens=768, timeout=180.0)
        except Exception:
            stats.note("local", (time.perf_counter() - started) * 1000.0, network=False)
            raise
        stats.note("local", (time.perf_counter() - started) * 1000.0, network=False)
        return text

    return complete


def resolve_cloud_route(config: dict) -> dict:
    """Pick the cloud planner route: Magpie (existing) or Antseed.

    Antseed is the local gateway in front of free marketplace models; its
    bearer key lives in `~/.config/antseed/key.txt` unless `api_key` is set.
    """
    provider = str(config.get("planner_provider") or DEFAULT_PLANNER_PROVIDER).strip().lower()
    if provider not in ("magpie", "antseed"):
        raise ValueError(f"unknown planner_provider {provider!r}; known: magpie, antseed")
    if provider == "antseed":
        base_url = str(config.get("antseed_base_url") or DEFAULT_ANTSEED_BASE_URL).strip()
        model = str(config.get("antseed_model") or DEFAULT_ANTSEED_MODEL)
        key_file = Path(str(config.get("antseed_key_file") or DEFAULT_ANTSEED_KEY_FILE)).expanduser()
        api_key = str(config.get("api_key") or "")
        if not api_key and key_file.exists():
            try:
                api_key = key_file.read_text(encoding="utf-8").strip()
            except OSError:
                api_key = ""
        return {"provider": provider, "base_url": base_url, "model": model,
                "api_key": api_key, "key_file": str(key_file)}
    return {
        "provider": provider,
        "base_url": str(config.get("cloud_base_url") or DEFAULT_CLOUD_BASE_URL).strip(),
        "model": str(config.get("cloud_model") or DEFAULT_CLOUD_MODEL),
        "api_key": str(config.get("api_key") or ""),
        "key_file": "",
    }


def cloud_complete(config: dict, stats: PlannerStats) -> Callable[[str], str]:
    """`complete(prompt) -> str` against the selected OpenAI-compatible cloud route."""
    route = resolve_cloud_route(config)
    url = route["base_url"].rstrip("/") + "/chat/completions"
    model = route["model"]
    api_key = route["api_key"]
    provider = route["provider"]
    max_tokens = int(config.get("cloud_max_tokens") or 6000)

    def complete(prompt: str) -> str:
        started = time.perf_counter()
        try:
            text = _chat_completion(url, model, prompt, api_key=api_key,
                                    max_tokens=max_tokens, timeout=180.0, retries=3)
        except Exception:
            stats.note(provider, (time.perf_counter() - started) * 1000.0, network=True)
            raise
        stats.note(provider, (time.perf_counter() - started) * 1000.0, network=True)
        return text

    return complete


def stop_local_server(port: int = DEFAULT_LOCAL_PORT, state_dir: str | Path = STATE_DIR) -> bool:
    pid_file = Path(state_dir).expanduser() / f"llama-server-{int(port)}.pid"
    if not pid_file.exists():
        return False
    try:
        pid = int(pid_file.read_text().strip())
        os.kill(pid, 15)
    except (OSError, ValueError):
        return False
    finally:
        try:
            pid_file.unlink()
        except OSError:
            pass
    return True


_HARD = re.compile(
    r"\b(and|then|plus|using|twice|after|before|switch|return|toggle|select|rename|move|"
    r"create|compute)\b|[,;:]", re.I)


def is_hard(instruction: str) -> bool:
    """A plan that will need several steps or a conditional reading."""
    return bool(_HARD.search(instruction or ""))


class HybridPlanner:
    """Deterministic fast path, then local for simple plans, cloud for hard ones.

    A hard instruction (several actions, sequencing, or conditions) goes to
    the cloud planner first, since a 0.5-1.5 B local model is weak at those;
    a simple one stays local and never touches the network. Either model
    falls back to the other when its reply does not parse.
    """

    def __init__(self, fast, local, cloud):
        self.fast = fast
        self.local = local
        self.cloud = cloud

    def plan(self, instruction: str, prefix: str = ""):
        try:
            quick = self.fast.plan(instruction, prefix=prefix)
        except TypeError:
            quick = self.fast.plan(instruction)
        if quick is not None and quick.steps:
            return quick
        order = [self.cloud, self.local] if is_hard(instruction) else [self.local, self.cloud]
        for planner in order:
            plan = planner.plan(instruction, prefix=prefix)
            if plan is not None and plan.steps:
                return plan
        return None

    def replan(self, instruction: str, plan, index: int, failure: dict):
        for planner in (self.cloud, self.local):
            new = planner.replan(instruction, plan, index, failure)
            if new is not None and new.steps:
                return new
        return None


def build_planner(mode: str | None = None, config: dict | None = None, *,
                  stats: PlannerStats | None = None):
    """CompositePlanner (or HybridPlanner) for a mode; None when no mode is requested."""
    from .skyfall_agent import CompositePlanner, ModelPlanner, TemplatePlanner

    mode = (mode or (config or {}).get("mode") or "").strip().lower()
    if not mode:
        return None
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}; known: {', '.join(MODES)}")
    cfg = load_config()
    if config:
        cfg.update({k: v for k, v in config.items() if v is not None})
    stats = stats if stats is not None else PlannerStats()
    fast = TemplatePlanner(strict=True)
    local = ModelPlanner(local_complete(cfg, stats), max_steps=6)
    cloud = ModelPlanner(cloud_complete(cfg, stats), max_steps=6)
    if mode == "local":
        return CompositePlanner(fast, local)
    if mode == "cloud":
        return CompositePlanner(fast, cloud)
    return HybridPlanner(fast, local, cloud)


def probe(mode: str | None = None, config_path: str | Path | None = None) -> dict:
    cfg = load_config(config_path)
    chosen = (mode or cfg["mode"]).strip().lower()
    server = LlamaCppServer(cfg.get("local_model") or DEFAULT_LOCAL_MODEL,
                            int(cfg.get("local_port") or DEFAULT_LOCAL_PORT))
    out = {
        "mode": chosen,
        "modes": list(MODES),
        "config_path": str(Path(config_path or os.environ.get("SKYFALL_CONFIG")
                                or DEFAULT_CONFIG_PATH).expanduser()),
        "local_model": str(server.model_path),
        "local_model_present": server.model_path.exists(),
        "local_server_healthy": server.healthy() if server.model_path.exists() else False,
        "local_base_url": cfg.get("local_base_url", ""),
        "planner_provider": cfg.get("planner_provider", DEFAULT_PLANNER_PROVIDER),
        "cloud_base_url": cfg.get("cloud_base_url", ""),
        "cloud_model": cfg.get("cloud_model", ""),
        "cloud_key_set": bool(cfg.get("api_key")),
        "antseed_base_url": cfg.get("antseed_base_url", DEFAULT_ANTSEED_BASE_URL),
        "antseed_model": cfg.get("antseed_model", DEFAULT_ANTSEED_MODEL),
        "antseed_key_file": str(Path(str(cfg.get("antseed_key_file")
                                           or DEFAULT_ANTSEED_KEY_FILE)).expanduser()),
    }
    try:
        out["cloud_route"] = {k: (v if k != "api_key" else bool(v))
                              for k, v in resolve_cloud_route(cfg).items()}
    except ValueError as exc:
        out["cloud_route"] = {"error": str(exc)}
    return out


if __name__ == "__main__":  # pragma: no cover - tiny manual probe
    print(json.dumps(probe(sys.argv[1] if len(sys.argv) > 1 else None), indent=2))
