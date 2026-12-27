# Fix-check pass: T25 + T32 (and the clipped bound read) — pre-registered

Code: `fix-hard-suite` (base `e262109` + the three fixes; commit at the time
of the run recorded in the report). Suite: `tasks-fixcheck.json` (T25 re-run on
a fresh loopback origin 127.0.0.1:8792 — 8791 already prompted this Safari —
and T32 unchanged). One pass, no retries. Run under the capyres `screen` lease
with the machine idle (IORegistry idle >= 300 s).

## Gates (pass/fail)

| # | what | gate | before (tasks36, 2026-12-27 06:12 CST) |
| --- | --- | --- | --- |
| G1 | T25 status + steps | `done`, 6/6 verified, `0` Escape keys sent | failed at step 5, 5/6, Escape closed the card |
| G2 | T32 status + steps | `done`, 3/3 verified, `by=vision`, 1 local Gemma call, 0 API calls | failed at step 2, 2/3 (`arrow` not in AX) |
| G3 | bound scroll-lab AX read (clip probe, same 41-row 748x300 window) | clipped read <= 1.0 s and <= 120 elements, vs the unclipped walk on the same root (baseline 262 elements / 2.1–2.6 s) | 262 elements, 2.08–2.60 s per observe (T30) |
| G4 | image-only link grounding (probe, 5 repeats on vision.html) | hit rate 5/5 (parseable point inside the crop), p50 ground call <= 2.0 s | n/a (no vision fallback before) |

Floor: if G1 or G2 fails, the fix is reported as not effective as measured;
nothing is retried in the same pass.
