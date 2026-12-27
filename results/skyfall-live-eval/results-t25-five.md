# T25 fix check — five consecutive runs (2026-12-28, 01:00–01:06 +08)

Task: `tasks-t25-36.json` (T25 exactly as in `tasks36.json`; the runner rewrites the
loopback notify URL to a virgin `<n>.localhost` origin per pass, see below).
Runs: `runs-t25-five/run1..run5`.

| run | notify origin | result | steps | p50 step | wall |
| --- | --- | --- | --- | --- | --- |
| 1 | n31.localhost | done | 6/6 | 745.6 ms | 5.73 s |
| 2 | n32.localhost | done | 6/6 | 727.9 ms | 5.74 s |
| 3 | n33.localhost | done | 6/6 | 730.9 ms | 5.67 s |
| 4 | n34.localhost | done | 6/6 | 719.1 ms | 5.77 s |
| 5 | n35.localhost | done | 6/6 | 731.4 ms | 5.67 s |

5/5, 0 model calls, 0 replans, 0 stale clicks.

## What was failing

Three separate failure modes were left in T25:

1. **Consumed origin.** Safari keeps a site's notification decision forever, so
   `127.0.0.1:8791` (and `localhost:8791`, `r5..r8.localhost`) answered "denied"
   automatically. `run_live_eval.py` now mints `n<k>.localhost` from a counter
   (`~/.capy/work/skyfall-eval/notify-host.txt`) and rewrites the loopback
   `notify.html` URL in the plan for that pass; the task file is untouched.
2. **Return taken as autocompletion.** Typing the URL and pressing Return in the
   same breath makes Safari accept the field's completion instead of navigating:
   the field held the right URL, the tree changed (the address bar collapsing)
   and the page stayed on the index. `_run_key` now pauses 150 ms before a
   Return/Enter and, when the key did change the tree, lets the tree settle
   (quiet 750 ms, cap 1.8 s) so the page load lands before the next step looks.
3. **A dropped key.** `_run_key` already retries a key once when the whole settle
   window leaves the tree unchanged (from the previous wave).

## Also found

`reset_safari` restores the start state by window *title*; every fixture page in
the lab shares the title `Skyfall Safari Lab`, so a run that ends on
`notify.html`/`details.html` is not detected as a different state. The T25 pass
works because the suite's `safari_reset: "reopen"` closes and reopens the window
each time, but a task that leaves another page open would not be caught.
