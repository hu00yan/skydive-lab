# Pre-registration — local MCP server for the Skydive harness (`harness/skyfall_mcp.py`)

Date: 2026-12-26. Thread: skydive MCP (jam_01MARAVT3004G6GCVXHB8FM2EV).
Written before any code was run.

## What ships

`harness/skyfall_mcp.py`, a zero-dependency JSON-RPC 2.0 **stdio MCP server**
(newline-delimited JSON). The official Python MCP SDK is not installed on this
Mac and installing it needs the flaky proxy, so the protocol slice an MCP client
actually uses is implemented directly: `initialize`, `notifications/initialized`,
`ping`, `tools/list`, `tools/call`.

Tools:

| Tool | Arguments | Returns |
| --- | --- | --- |
| `status` | none | mode (`demo`/`live`), permissions (accessibility, screen recording, input allowed, screen locked, idle seconds, foreground gate open), frontmost app, version |
| `observe` | `app?`, `window?`, `limit?` (default 60), `query?` | element list (`id`, `role`, `label`, rect, value/focused), count, frontmost app; ids are reused by `act` |
| `act` | `action` (`click`/`press`/`focus`/`type`/`key`/`scroll`), `ref?` (id from last `observe`), `query?` (resolved by the pruner/first unique label), `x`/`y?` (point click), `text?` | receipt + verification (`ok`, `reason`, `confidence`), before/after tree change |
| `task` | `instruction`, `max_replans?` | `SkyfallAgent` result as JSON (`status`, steps, reason, wall_ms, log) |
| `listen` | `since?` (seq), `limit?` | audio transcript entries from lane B's JSONL store; `available: false` + reason when the store is absent |

`listen` reads a documented JSONL contract (`{"ts", "text", "speaker"?, "final"?}`
per line) at `--transcripts` or `SKYDIVE_TRANSCRIPTS`, default
`~/.capy/work/skydive-audio/transcripts.jsonl`. Until lane B lands, the tool
reports `available: false` rather than inventing data.

Modes: `python3 -m harness.skyfall_mcp --demo` (default; `DemoDevice`, no screen
I/O) and `--live` (`MacDriver`, every call wrapped in the shared
`~/.capy/locks/screen.lock` flock; input tools take the driver's foreground
context with `--min-idle 0`, budget `--budget 60`, and restore the frontmost app
on exit). Permission requests are surfaced in `status` with the exact System
Settings pane when a grant is missing.

## Offline expectations (must all hold)

1. `python3 -m unittest discover -s harness/tests -t .` stays green and
   `harness/tests/test_skyfall_mcp.py` adds the new coverage.
2. Protocol: `initialize` answers with `protocolVersion` echoed when known,
   `capabilities.tools`, `serverInfo.name == "skydive-mcp"`; `notifications/initialized`
   produces no response; `ping` returns `{}`; `tools/list` lists exactly the five
   tools above with JSON schemas; an unknown tool is an error result with
   `isError: true`; malformed JSON / unknown method / missing params return
   JSON-RPC errors without crashing the server.
3. A fake client speaking over a real subprocess pipe (`--demo`) can:
   `observe` the demo Finder/TextEdit tree, `act` click a sidebar row by `ref`
   and get `ok: true` with the tree changed, `act` click by `query`, `act` type
   into the demo editor with read-back verification, `task` a template
   instruction to `done`, `status` with mode `demo`, `listen` -> `available:
   false` with a reason.
4. In-process server with a fake live device/driver: live `observe`/`act` go
   through the flock wrapper (lock file touched, released), `act` without a
   matching ref/query returns `ok: false` and does not call the driver, and a
   locked screen in `status` reports `screen_locked: true` plus the refusal.
5. Refusal paths never raise out of `tools/call`: they come back as
   `isError: true` with a JSON body carrying `ok: false` and a reason.

## Live pass (exactly one, after the offline suite is green)

On the real Mac, under `flock ~/.capy/locks/screen.lock`, through the MCP server
as a subprocess with a fake-client script:

- **L1** `status` -> `mode: "live"`, `screen_locked: false`, `permissions.tree: true`.
- **L2** `task` "open Calculator" -> `status: "done"`, all steps verified.
- **L3** `observe` -> >= 10 elements including `button "7"`.
- **L4** `act` `{"action": "click", "query": "7"}` -> `ok: true`, tree change
  verified (display shows 7/Digit 7).
- **L5** `listen` -> honest `available: false` (lane B not landed yet).
- Cleanup: Calculator quit if we launched it; frontmost app restored to what it
  was before the pass; no leftover windows.

If the screen is locked at the time of the pass, stop and record the pass as
blocked (not retried in a loop).

## Dated corrections (2026-12-26, after implementation, before the live pass)

1. **Protocol errors.** The MCP 2025-06-18 tools spec puts unknown tools and
   invalid arguments in JSON-RPC protocol errors (`-32602`), and only tool
   *execution* failures in `isError: true`. The server follows the spec, so
   expectation 2 is corrected: unknown tool/argument -> `-32602`, execution
   refusal (`ok: false`, locked screen, unverified action) -> `isError: true`.
2. **`act` gained an optional `app` argument.** Because the foreground context
   restores the previous frontmost app when it exits, an action needs to raise
   its target app inside the same foreground session. L4 therefore runs as
   `act {"action":"click","query":"7","app":"Calculator"}`: raise Calculator,
   baseline read, click, re-read, then give the front back.
3. **Locking for the live pass.** The server takes the shared flock per call;
   wrapping the pass in an outer `flock` on the same file would deadlock the
   server's own acquisition. The pass relies on the server's per-call lock.
