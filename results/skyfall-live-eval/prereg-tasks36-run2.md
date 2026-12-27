# Full 34-task re-run on main after the fixes — pre-registered

Code: main `3b5b49f` (the three fixes + sibling main). Suite:
`tasks36-run2.json` — `tasks36.json` with exactly one change: T25's URL is
`http://localhost:8791/notify.html` instead of `127.0.0.1:8791`, because
Safari remembers the notification decision per host and `127.0.0.1` was
already answered in the earlier pass (fresh host = the task's fresh-origin
precondition). Same setup, same 34 tasks, same runner, one pass, no retries.

Gates (same as tasks36, prereg-tasks36.md):

| gate | target |
| --- | --- |
| tasks | >= 32/34; expectation 34/34 with the fixes |
| steps | >= 127/129; expectation 129/129 |
| failures | pre-registered list: none expected; any failure gets a class |
| invariants | 0 model calls, 0 replans, 0 stale clicks, 0 restore failures |
| latency | report p50 / p95 / p99 / max; T30's observe read is the one the clip fix touches |

Run under the capyres `screen` lease, only when HID idle >= 60 s (rule) and the
Captain's window is open.
