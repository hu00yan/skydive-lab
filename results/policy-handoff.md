# Handoff: the six live arms, in one command

Everything in `results/policy-frontier.md` that says `snapshot` or `derived` was
measured against frozen trees. The arms that *act* on the machine were not run,
because the console was locked. This is the whole pass that fills that gap.

## Precondition

- The Mac is **unlocked** and the owner is present. A locked console hides every
  window from the accessibility API, so the arms would abort at the first read
  (`LookupError: no window titled ...`), which is the honest failure and not a
  result.
- `--min-idle 0` is authorised **only while he is supervising**; per `CREW.md`
  it means "he allows a run on a machine that is being used". If he is not
  present, drop the flag and let the default 120 s gate apply.
- The two surfaces exist: `/tmp/skydive-live/Hybrid Folder` (three files) and
  `/tmp/skydive-live/rich.rtf`. `policy_snapshot.py` recreates both with `open -g`
  if they are missing.

## The command

```bash
cd ~/mycode/skydive-lab
V=~/.capy/work/skyfall-eval/venv-litert/bin/python

# 1. trees stay frozen (the arms must be scored against the same pins);
#    only the screenshots are refreshed, because a window that was not
#    really raised gets captured as a 156 px thumbnail
$V experiments/policy_live.py --recapture --arms "" --min-idle 0 --budget 30

# 2. the six frozen arms, one session each, in one pass (~4 min)
$V experiments/policy_live.py --min-idle 0 --budget 150 \
   --arms reactive-pruner,reactive-model-focus,reactive-model-visible,reactive-hybrid-blocked,plan-once,plan-once-replan

# 3. notification vs poll, once the view radio can be pressed (~20 s)
$V experiments/notify_vs_poll.py --interval 0.4 --seconds 8 --foreground --min-idle 0

# 4. rebuild the tables from the new json
$V experiments/policy_report.py
```

Without the litert venv the model arms fail at import (`litert_lm` is a nightly
wheel that only lives in that venv); `reactive-pruner` alone runs on system python.

Expected duration: ~5 s of model load, ~60 s per acting arm, ~20 s for the notify
pass. Foreground time is spent only on TextEdit and Finder, and the previously
frontmost app is restored after every arm (`driver.last_foreground_seconds`).

## What to compare against

The predictions are frozen in `docs/benchmarks.md` (section "策略前沿", written
before the snapshot matrix ran). The live pass either reproduces or contradicts:

| arm | snapshot/derived says | a live pass confirms if |
| --- | --- | --- |
| `reactive-pruner` | 2/9 landed, 0.2 ms | the two relational steps land with 0 model calls |
| `reactive-model-focus` | 2–4/9 | the toolbar steps fail with `none` — the old ceiling, on the machine |
| `reactive-model-visible` | 8/9 | ≥7/9 landed, receipts verified, `checks` all true |
| `reactive-hybrid-blocked` | 8/9 at +18–21% | same landed count, measurably more decision ms |
| `plan-once` | same decisions, ~1/4 the wall clock | `observe_ms` ≈ 2 reads for the whole task, and **at least one** failed check where an earlier click changed the tree |
| `plan-once-replan` | that check gets rescued | the failed step lands on the replan, at one extra observation |

Anything that disagrees is a finding, not a bug to hide: the previous run's
lesson was that a saved number beats a remembered one.

## What is already certain

- 9/9 steps pin mechanically, and both readings of "the smallest button" are in
  `harness/tests/test_pins.py`.
- Clipping to the visible window is what broke the 51-id ceiling: 2–4/9 → 8/9
  (on-device) and 9/9 (free text model), 3/3 runs.
- Pruner-narrowing and word-bag re-ranking are negative value; `blocked` costs
  +18–21% for the same answer; vision-as-fallback added 0 steps in 28 cells.

None of that needs a live confirmation — it is a decision-quality claim measured
on identical inputs. The live pass adds the *task completion* claim: that the same
choices survive a real click, a real check, and a real clock.
