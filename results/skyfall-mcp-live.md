# MCP server — live pass (one pass, 2026-12-26)

Protocol: `python3 experiments/mcp_live_pass.py` — a fake MCP client over real
stdio pipes to `python3 -m harness.skyfall_mcp --live --min-idle 0 --budget 60
--lock-timeout 60`, one run, no retries. Each MCP call acquires the shared
`~/.capy/locks/screen.lock` flock inside the server itself (that per-call lock
is the serialisation; an outer `flock` around the script would make the
server's own lock wait on it).

Preconditions at pass time: screen unlocked, 336 s HID idle, frontmost app
Solo Arcanum, Calculator not running. Full transcript: `results/skyfall-mcp-live.json`.

| # | Call | Result |
| --- | --- | --- |
| L1 | `status` | **hold** — `mode=live`, `screen_locked=false`, accessibility/tree true, screen recording true, input true, frontmost `Solo Arcanum` (659 ms incl. capability probe) |
| L2 | `task "open Calculator"` | **hold** — `done`, 1/1 step verified ("frontmost is 'Calculator'"), 5.2 s |
| L3 | `observe {"app":"Calculator","limit":100,"query":"7"}` | **hold** — 25 elements, display 15 (`Last Expression` "7 + 8" was Calculator's restored state), pruner chose `e7` = `button "7"` (316,643,48×48) in 129 ms |
| L4 | `act {"action":"click","query":"7","app":"Calculator"}` | **miss** — activate confirmed frontmost, click receipt `x=340 y=667`, but the re-read tree was **unchanged** (digest identical), so the tool honestly returned `ok=false`, `verified.ok=false`. No retry (one-pass rule). |
| L5 | `listen` | **hold** — `available=false`, reason: no transcript store at `~/.capy/work/skydive-audio/transcripts.jsonl` yet |

Cleanup: Calculator was quit (we started it), Solo Arcanum restored frontmost
(`via: bundle`, confirmed), no leftover windows.

## L4: what the miss does and does not show

- The MCP tool's contract held: it refused to report success when the tree did
  not change (`isError: true`, `ok: false`), and the click receipt shows it was
  posted at the button's centre.
- Two explanations fit the evidence and could not be separated without a second
  live run, which the protocol excludes:
  1. The click fired before Calculator's window was actually on-screen/key
     after activation: `MacDriver.activate` returns as soon as `frontmost`
     reports the app, with no bound-window confirmation (the deterministic
     check exists only with `--window APP=TITLE` bindings), and the pointer
     click followed an AX read of ~0.1 s.
  2. The display's AX value does not refresh inside the 0.15 s settle + one
     AX read.
- Follow-up candidate: a live arm with `--window Calculator=Calculator` (the
  bound-window activation path) or an explicit settle/key-window wait after
  activate before clicking. Neither was live-tested here.
- Pre-existing state note: Calculator showed `7 + 8` / `15` on launch, i.e. the
  state restored from an earlier session (not written by this pass).
