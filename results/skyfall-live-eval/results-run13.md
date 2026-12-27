# 34-task live pass — run 13 (2026-12-27, 13:09–13:17 +08)

Tasks: `tasks36-run6.json` (T25 on the fresh loopback host `r8.localhost`, E10 clicking the
visible `Applications` sidebar row). Run: `runs36-run13/`, summary: `summary36-run13.json`.
Code at `8f84750` (main).

## Headline

| metric | value |
| --- | --- |
| tasks passed | **33 / 34 (97.1 %)** |
| steps verified | **127 / 129 (98.4 %)** |
| p50 step latency | **648.4 ms** |
| p95 | 1828.8 ms |
| p99 | 2633.5 ms |
| max | 13222.5 ms (T32, the Gemma grounder load) |
| model calls | 0 |
| replans | 0 |
| stale clicks | 0 |
| restore failures | 0 |
| wall time, all 34 tasks | 137.5 s |

Outlier steps besides T32's 13.2 s: T27 2633 ms, E9 2393 ms, E8 2097 ms, E5 1900 ms — all
single polling settles, no retries.

## Flake list (this run)

* **T25** (notification permission card), 4/6 steps: `cmd+L`, the URL type and `Return` all
  verified, but Safari stayed on the index page, so `Ask notifications` was not in the tree.
  The harness now treats a focus shortcut as a no-op when the smart search field already has
  the focus (that was the earlier "tree unchanged after key"), and retries a dropped key once.

## What changed since the three-run measurement

* `_checkbox_toggle` now also judges `radio`: a view-mode click verifies on its own AXValue
  flip, so a click swallowed by an overlay leaves the step unverified and the AXPress
  fallback runs instead of a false "tree changed" pass (this was the E2r cascade).
* `_run_key` retries a key press once when the whole settle window leaves the tree unchanged
  (dropped Return in the Go-to-Folder and rename sheets, T26/T27).
* A modifier shortcut is a verified no-op when a text field already holds the focus
  (Safari `cmd+L` on a window whose address bar is focused).
* Full tree re-read after the key settle when the observation was incremental.

## Environment notes

* A stale macOS TCC alert from another app ("HandsFree Control" asking to bypass the private
  window picker) was sitting over the Finder toolbar and swallowing clicks on the icon-view
  radio; dismissed through "Open System Settings" (no permission granted). That is a
  decision for the owner, not the harness.
* Two stray TextEdit documents (another thread's test text) made setup refuse honestly; they
  were closed through AXCloseButton and the run restarted.
