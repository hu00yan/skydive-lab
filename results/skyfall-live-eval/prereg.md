# Local Skydive wave 4 — live end-to-end evaluation (pre-registration)

Frozen before the first measured live run (2026-12-25 23:xx Asia/Shanghai), after
only read-only tree probes and one throwaway rename probe on a `probe-*.txt`
file in our own scratch folder (`~/Documents/skyfall-eval`).

## Setup (outside the measured pass)

- `~/Documents/skyfall-eval/` holds `alpha.txt`, `beta.txt`, `archive/`, and one
  fresh plain-text scratch document `scratch.txt`.
- One Finder window on `~/Documents/skyfall-eval` in icon view; one TextEdit
  window with `scratch.txt` open (the only document used all pass).
- Before each task the display is woken (`caffeinate -u`), the console is
  checked unlocked, and the CLI takes `~/.capy/locks/screen.lock` itself (no
  outer flock) and restores the previously frontmost app on exit.
- Steps come from `tasks.json` (`--plan`, source `script`): the agent still
  decides every target with `cua_policy`, acts through `SkyfallLoop`, and
  verifies by re-reading the tree / AX value.
- One task (E2) is run twice back-to-back; the second run (E2r) should plan
  from the memory layer (`plan_source: memory`, `reused: true`).

## Pre-registered expectations

| id | task | steps | success | main risk |
| --- | --- | --- | --- | --- |
| E1 | Finder window -> list view | 2 | yes | pruner ambiguity between the radio and a menu item |
| E2 | column view then icon view | 3 | yes | middle radio click must change the tree digest |
| E2r | E2 again, from the memory layer | 3 | yes (memory hit) | replay only differs if the first run was not recorded |
| E3 | cmd+shift+n, type `wave4-scratch`, Return | 4 | yes | typed name must show up in the tree for the read-back |
| E4 | cmd+j, click Show item info twice, cmd+j | 5 | yes | checkbox label digest changes only if a re-read is fresh |
| E5 | TextEdit focus editor, type ASCII line | 3 | yes | system-wide focus identity must match the editor handle |
| E6 | TextEdit focus editor, type 测试通过 | 3 | yes (medium: unicode events are the unproven path) | non-ASCII falls back to CGEvent unicode events |
| E7 | select alpha.txt, Return, type gamma, Return | 5 | yes | Finder rename selects the base name only, extension kept |
| E8 | select gamma.txt, cmd+delete | 3 | yes | tree must drop the item for the key step to verify |
| E9 | cmd+w closes the Finder window | 2 | yes | tree after close is the desktop only, still a change |
| E10 | cmd+n new window, click 绿色 | 3 | yes (exercises the `_norm` CJK fix) | tag row label must resolve through the pruner |

## Known defect fixed on the way

`cua_policy._pruner._norm` stripped everything outside `[a-z0-9# ]`, so a CJK
query parsed to an empty token list and the pruner refused. `_norm` now keeps
CJK (`\u3400-\u4dbf`, `\u4e00-\u9fff`), `cua_policy` tests are 32/32 (the 36-step
snapshot stays 34/36, 0 wrong), the harness suite stays 303/303.

## Stop rules

- Console locked (`CGSSessionScreenIsLocked`) -> stop and report, no retries.
- One pass only, no re-runs to improve a number; a failed task is reported as
  measured.
