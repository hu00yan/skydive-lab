"""One live pass through the MCP server, as a fake MCP client over real stdio.

    python3 experiments/mcp_live_pass.py

Launches `python3 -m harness.skyfall_mcp --live` and drives the five tools once:
status -> task "open Calculator" -> observe -> act click 7 -> listen.
Each MCP call takes the shared `~/.capy/locks/screen.lock` flock itself (the
server's per-call lock is the serialisation; an outer `flock` around this
script would make the server's own lock wait on it). The frontmost app from
before the pass is restored and Calculator is quit afterwards if we started it.
Results go to results/skyfall-mcp-live.json.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "results" / "skyfall-mcp-live.json"
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


class Client:
    def __init__(self, *args: str):
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "harness.skyfall_mcp", *args],
            cwd=str(REPO), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, bufsize=1)
        self.next_id = 0

    def request(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        msg: dict = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read() if self.proc.poll() is not None else ""
            raise RuntimeError(f"server gave no reply to {method}; stderr={err}")
        return json.loads(line)

    def notify(self, method: str) -> None:
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.proc.stdin.flush()

    def tool(self, name: str, arguments: dict | None = None, timeout: float = 45.0):
        started = time.perf_counter()
        resp = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        wall = round((time.perf_counter() - started) * 1000, 1)
        result = resp.get("result") or {}
        body = None
        if result.get("content"):
            try:
                body = json.loads(result["content"][0]["text"])
            except (KeyError, json.JSONDecodeError):
                body = result["content"][0].get("text")
        return {"name": name, "arguments": arguments or {}, "rpc_id": resp.get("id"),
                "wall_ms": wall, "is_error": bool(result.get("isError")),
                "error": resp.get("error"), "body": body}

    def close(self) -> int:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            return self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return -9


def main() -> int:
    from harness.driver_macos import activate_app, frontmost_app_name

    before = {}
    try:
        before["frontmost"] = frontmost_app_name()
    except Exception as exc:  # noqa: BLE001
        before["frontmost"] = None
        before["frontmost_error"] = f"{type(exc).__name__}: {exc}"
    calc = subprocess.run(["pgrep", "-x", "Calculator"], capture_output=True, text=True)
    calc_was_running = bool(calc.stdout.strip())
    before["calculator_was_running"] = calc_was_running

    client = Client("--live", "--min-idle", "0", "--budget", "60", "--lock-timeout", "60")
    calls: list[dict] = []
    started = time.time()
    try:
        calls.append({"name": "initialize", "reply": client.request(
            "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "mcp-live-pass", "version": "1"}})})
        client.notify("notifications/initialized")
        calls.append(client.tool("status"))
        calls.append(client.tool("task", {"instruction": "open Calculator"}))
        calls.append(client.tool("observe", {"app": "Calculator", "limit": 100, "query": "7"}))
        calls.append(client.tool("act", {"action": "click", "query": "7", "app": "Calculator"}))
        calls.append(client.tool("listen"))
    finally:
        code = client.close()
        cleanup: dict = {"exit_code": code}
        try:
            if not calc_was_running:
                subprocess.run(["osascript", "-e", 'tell application "Calculator" to quit'],
                               capture_output=True, text=True, timeout=20)
                cleanup["calculator_quit"] = True
            if before.get("frontmost"):
                cleanup["restore"] = activate_app(before["frontmost"])
        except Exception as exc:  # noqa: BLE001
            cleanup["error"] = f"{type(exc).__name__}: {exc}"

    record = {"started": started, "wall_s": round(time.time() - started, 1),
              "before": before, "calls": calls, "cleanup": cleanup}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")

    for c in calls:
        if "reply" in c:
            print(f"initialize -> protocol {c['reply'].get('result', {}).get('protocolVersion')}")
            continue
        body = c.get("body") or {}
        summary = ""
        if isinstance(body, dict):
            if c["name"] == "status":
                perm = body.get("permissions") or {}
                summary = (f"mode={body.get('mode')} locked={perm.get('screen_locked')} "
                           f"tree={perm.get('accessibility')} capture={perm.get('screen_recording')} "
                           f"input={perm.get('input')} front={body.get('frontmost')!r}")
            elif c["name"] == "task":
                summary = (f"status={body.get('status')} steps={len(body.get('steps') or [])} "
                           f"wall={body.get('wall_ms')} ms reason={body.get('reason')!r}")
            elif c["name"] == "observe":
                labels = [e.get("label") for e in body.get("elements") or []]
                summary = (f"count={body.get('count')} chosen_ref={body.get('chosen_ref')} "
                           f"by={body.get('by')} has_7={'7' in labels} first={labels[:6]}")
            elif c["name"] == "act":
                summary = (f"ok={body.get('ok')} target={body.get('target')} "
                           f"verified={body.get('verified')} changed={body.get('tree_changed')}")
            elif c["name"] == "listen":
                summary = f"available={body.get('available')} reason={body.get('reason')!r}"
        flag = "ERROR" if c.get("is_error") else "ok"
        print(f"{c['name']:9s} {flag:5s} {c['wall_ms']:7.1f} ms  {summary}")
    print(f"cleanup: {json.dumps(cleanup)}")
    print(f"record: {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
