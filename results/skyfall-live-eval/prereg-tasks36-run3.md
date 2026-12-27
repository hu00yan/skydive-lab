# Clean 34-task run after the flake fixes (`tasks36-run3.json`)

Code: main + flake fixes (`_set_finder_view` press-until-selected, key settle
quiet 450 ms / cap 1.6 s for a loading page, fresh T25 host). Suite:
`tasks36-run3.json` = `tasks36-run2.json` with two changes:

1. **T25 URL host** `r5.localhost:8791` (fresh host; Safari remembers the
   notification decision per host and `localhost:8791` was answered in run5).
2. **E10 premise fixed**: the green-tag sidebar row sits at y≈806–835 while
   the Finder windows end at y≈603 (below the fold) — the visible clip now
   hides it honestly. E10 clicks `Applications`, a sidebar row that is
   actually visible in the new window (`cmd+n`).

Gate: tasks ≥ 32/34, steps ≥ 127/129, zero invariants, report p50/p95/p99/max
and any failure class. One pass, no retries.
