# Public macOS computer-use benchmark: survey, first skydive-agent runs, hint-stripped rerun, wider slice

Date: 2026-12-27. Repo: skydive-lab, head `7bb56d1` (merged to `main` tip `71713b7`).
Benchmark adopted: **macbench** (LocalKinAI), https://github.com/LocalKinAI/macbench, **MIT**.
Local checkout: `~/.capy/work/bench/macbench`.

## Headline numbers

| Run | Slice | Hints | Score |
| --- | --- | --- | ---: |
| Pass 1 (deepseek-v4.1-flash-free planner, quota died mid-run) | 15 sandbox tasks | as published (with `cerebellum` hint) | 2/15 = 13.3% |
| Pass 1 with recovery (best available free planner per task) | 15 sandbox tasks | as published | **6/15 = 40.0%** |
| Rerun, same 15 tasks, hints stripped | 15 sandbox tasks | stripped | **8/15 = 53.3%** |
| Wider slice (all Finder + Terminal tasks minus state-mutating ones) | 62 tasks | stripped | **20/62 = 32.3%** |

Published references on the same board (README v0.2): kinclaw + kinthink + cerebellum +
Kimi-K2.6 = **182/379 = 48.0% STRICT**, kinclaw LLM-only = 112/369 = 30.4%, reference
verifier ceiling 156/185 = 84.3% (not an agent). Our runs use free-tier text planners only
and a different (Finder+Terminal) slice, so the numbers are not like-for-like; see
"Comparison" below.

## 1. What exists as of December 2026

| Benchmark | Platform | Tasks | Licence | How tasks are defined | Runs on one Mac (no VM)? | Grading | Published baselines |
| --- | --- | ---: | --- | --- | --- | --- | --- |
| OSWorld (v1) | Ubuntu VM (Windows fork separate) | 368 in `test_all.json` after 2026-11-02 retirement (369 before) | Apache-2.0 | JSON: snapshot id + `config` setup steps + evaluator getter/metric | No — Ubuntu VM image; macOS VM was never released ("licence issues", issue #83) | execution-based evaluator in the VM | OSWorld 2.1: top ~80% (self-reported) |
| OSWorld-Verified / Harbor | Ubuntu | 361 (no Google Drive) | Apache-2.0 | same JSON via Docker/QEMU | No | same | widely cited ~38–53% |
| OSWorld-V2 / 2.1 | Ubuntu Docker image | 108 long-horizon | Apache-2.0 (gated HF) | Python task classes, mocked websites | No | in-VM | ~20% completion |
| macOSWorld | macOS (AWS EC2 Mac instances) | 202 (+29 safety, 5 languages, 30 apps) | CC BY-NC-SA 4.0 | per-task config + evaluator; cloud macOS instance | No without image/AWS | execution-based | paper numbers |
| MacArena (MacPaw) | macOS (UTM/Apple Virtualization) | 421 (221 OSWorld ports + 151 macOSWorld + 49 new), 50 apps | code MIT; tasks mixed (Apache-2.0 / CC BY-NC 4.0) | OSWorld-fork JSON; needs HF bucket `MacArena.utm` / `osworld.utm` | Only by downloading + importing the UTM VM | execution-based into the VM | OpenAI CUA 31.83%, Qwen3-VL-4B 24.23%, UI-TARS-1.5 21.14%, Qwen3-VL-2B 11.40% |
| MacAgentBench | macOS VM (Docker macOS + SSH) | 676 (169×4), 25 apps | MIT | JSON: instruction + app-open `config` + deterministic evaluator (156 getters) + 4.1-checkpoint scoring | No — VM images (`mac_hdd_ng.img` etc.) plus pre-seeded base state | rule-based pass/fail + checkpoint score | leaderboard with Agent-S3 and 16+ models |
| **macbench** (LocalKinAI) | macOS, native | **379** (16 categories; T1 84 / T2 217 / T3 78) | **MIT** | `task.json` + `setup.sh` + `eval.sh` per task | **Yes — no VM** | `eval.sh` exit code | kinclaw stack **48.0% STRICT** (v0.2); LLM-only 30.4%; verifier ceiling 84.3% |
| ScreenSpot / ScreenSpot-Pro | static screenshots | 1,272 / 1,581 | MIT (Pro) | image + instruction + bbox | Yes (no GUI) | point-in-bbox | grounding only (GPT-6 Astra 92.7% on Pro) |
| WorldGUI | Windows | 107 | — | seeded initial states | No (Windows) | task eval | — |
| WorkArena (ServiceNow) | web | 33 types / 19,912 instances (682 ++) | Apache-2.0 | ServiceNow instance + validators | No | validators | — |
| AgentBench | Docker (OS env Ubuntu terminal) | 8 environments | Apache-2.0 | text/shell tasks in Docker | No (Linux Docker) | rule/answer match | — |
| OS-Themis | — | critic framework, not a benchmark | — | milestone decomposition | — | — | — |

**Verdict.** macbench is the only public macOS desktop suite that runs on this Mac without a
VM disk: every other macOS benchmark (macOSWorld, MacArena, MacAgentBench) needs a UTM or
Docker macOS VM image plus, for MacAgentBench, pre-seeded base state that lives in that
image. macbench's flaw, recorded explicitly: 373 of 379 prompts append
`Fast path: cerebellum '…'` (or an equivalent parenthetical) naming the authors' CLI.
A planner without `cerebellum` gets nudged into typing an unknown command; we measured both
on and off.

## 2. Setup against skydive-lab (`7bb56d1`)

- `harness/skyfall_agent.py`
  - `--planner-model` / `--planner-base-url` / `--planner-max-tokens` / `--planner-steps`:
    `CompositePlanner(TemplatePlanner, ModelPlanner(magpie_complete(...)))` (local Magpie
    gateway, no key); 5 retries on 502; schema coercion (`press`→`key`, `keys`/`element`
    aliases, menu→click) that still rejects coordinates.
  - focus fallback: a `focus` step that resolves to a window (which cannot take AXFocused)
    now focuses the app's single editable child and verifies via `verify_focus`.
  - type fallback: a `type` step whose target fails to resolve falls back to the one
    focused editable element.
- `experiments/macbench_eval.py`: mirrors the official Go runner (setup → agent → eval →
  teardown); `--strip-hints` removes `cerebellum` hint sentences/parentheticals from the
  prompt; per-task `capyres` screen lease; owner idle gate; JSON record per task.
- Results: `results/macbench-smoke.json` (smoke 3), `results/macbench-run-20261227.json` +
  `results/macbench-rerun*.json` (pass 1 + quota recovery, hints on), `results/macbench-strip15*.json`
  (hint-stripped 15), `results/macbench-wide62*.json` (62-task slice),
  `results/macbench.slice.json` / `results/macbench.slice-wide.json` / `results/macbench-prereg.md`.

Free planners only: `opencode-zen-free/deepseek-v4.1-flash-free` (quota ran out mid-run →
HTTP 429), then `prime-inference/PrimeIntellect/INTELLECT-4-free` at 8000 (too small for its
reasoning → 502) and finally 16000 tokens (worked, ~10–100 s per plan). $0 spent.

## 3. Results

### 3a. 15-task sandbox slice (Finder 10 + Terminal 5)

Hints as published (pass 1, best available free planner per task): **6/15 = 40.0%**
(007, 008, 025, 026, 043, 295; the first pass alone was 2/15 because the free quota died and
9 tasks never got a plan). All passes went through Terminal shell commands; no Finder UI pass.

Hints stripped (same 15 tasks): **8/15 = 53.3%** — passes 005, 008, 024, 025, 026, 043, 062, 083.
Failures: 001 (type into Finder/terminal readback), 006 (timeout, planner), 007 (Finder nav),
075 (Terminal readback), 081, 082 (Terminal readback), 295 (Terminal readback). The four
tasks that had copied `cerebellum …` passed or failed on their own merits with the hint gone
(062 and 083 passed; 081/082 reached a real Terminal plan).

After the fixes (focus fallback, type fallback) the terminal focus (024) and Finder new folder
(006) cases pass; the remaining repeated failure is Terminal's `AXValue` readback (the shell
text area stops exposing a readable value after some scrollback), which makes the type step's
verification fail even though the keystrokes were posted.

### 3b. Wider slice: 62 tasks, hints stripped

All 50 finder tasks + all 20 terminal tasks, minus 8 that mutate the owner's own state
(055 add to Favorites, 073 smart folder, 074 pin sidebar, 079 empty Trash, 085 clipboard,
294 reads ~/Documents, 290 pip install, 296 kills TextEdit). Frozen in
`results/macbench.slice-wide.json`. One measurement per task.

- **20 / 62 = 32.3%** (Wilson 95% CI 21.9–44.6%); whole-suite 20/379 = 5.3% STRICT.
- Finder 16/45 = 35.6%; Terminal 4/17 = 23.5%.
- Difficulty: T1 4/11 (36%), T2 16/40 (40%), T3 0/11 (0%).
- Passes: 001, 005, 006, 008, 010, 024, 025, 026, 033, 043, 051, 058, 062, 063, 065, 067,
  068, 075, 077, 080.
- Failure classes (n=42): 26 agent/verification failures, 13 timeouts at the 300 s task cap
  (free planner slow or 502-ing), 2 eval-timeout (eval.sh hung 60 s on Terminal/AppleScript
  state checks), 1 foreground-budget spend.

Main failure surfaces:

1. **Terminal readback**: `shell` (AXTextArea) has no readable `AXValue` in some Terminal
   states, so a correct typing step fails verification and the agent replans (081, 082,
   089, 295, ...; several reached a correct shell plan but never counted it).
2. **Finder menu navigation**: planner asks to click menu-bar items ("View", "显示") that the
   AX pool does not carry or that match many elements (053, 057, 060, 061, 052...).
3. **Free planner latency/502**: 13 of 62 hit the 300 s timeout while the planner retried.
4. **Eval harness timeouts**: 283, 284, 286, 287, 289 had `eval.sh` killed at 60 s
   (Terminal-related osascript), scored fail regardless of agent action.

## 4. Comparison with published numbers

| System | Benchmark | Score | Notes |
| --- | --- | ---: | --- |
| kinclaw + kinthink + cerebellum + Kimi-K2.6 | macbench v0.2 full 379, hints present | **48.0%** STRICT | the authors' own stack; can use the `cerebellum` hints |
| kinclaw LLM-only | macbench v0.1 369 | 30.4% | |
| Reference verifier | 185 tasks | 84.3% | not an agent |
| skydive agent + free planner, 15-task slice | hints present | 6/15 = 40.0% | first pass, mixed planner availability |
| skydive agent + free planner, 15-task slice | hints stripped | 8/15 = 53.3% | |
| skydive agent + free planner, 62-task Finder+Terminal slice | hints stripped | 20/62 = 32.3% | whole-suite equivalent 5.3% STRICT only because it is a 62/379 slice |

We are below the published reference stack on the wider (larger, more honest) slice: 32.3%
versus 48.0% on the full board with the hint present — and our slice excludes 13 categories
where we have no app templates, so we cannot claim a full-suite number. What the measurement
does show: hint removal moved the 15-task slice from 6/15 to 8/15, and the remaining failures
are mostly verification/planner-infrastructure, not wrong actions.

## 5. State left on the Mac

- `~/Desktop/kinbench` removed; the burn folder created by task 078 removed; Terminal quit;
  Safari restored as frontmost; screen lease released.
- Finder preferences touched by tasks 051/058/080 (read as: AppleShowAllFiles 0,
  FXPreferredViewStyle icnv at the end of the run; ShowHardDisks key not present).

## 6. Night of 2026-12-27/28: sweep cancelled, failure classes fixed instead

Per the owner's rule (a benchmark is a detector, not the deliverable) the full-sweep and sanity
re-runs were stopped after the first task; the rest of the night went into diagnosing and
fixing the failure classes recorded in the 62-task run (`results/macbench-wide62*.json`).
Commit `1fb0a12` (pushed to skydive-lab main, tip `4d1e356`); 78 harness tests green.

| # | Failure class (tasks in the 62-run) | Diagnosis in the harness | Fix | Evidence |
| --- | --- | --- | --- | --- |
| 1 | **Typed text loses characters** — Terminal read-back shows `kdir` for `mkdir`, `KinBurn Burn.fpbf` for `KinBench Burn.fpbf`; 078, 081, 082, 084, 088, 089, 090, 285, 291, 292, 293, 295 (~11) | `MacDriver.type_text` switched the input source (Doubao IME→ABC) and began typing at once; per-char pacing was 12 ms. The verifier then correctly refused the mangled text. | Wait 0.15 s after an input-source switch before typing; pace at 20 ms/char (`harness/driver_macos.py`) | Single-task replay **291-terminal-brew-list FAIL → PASS** (27.4 s, full command read back, eval PASS); `results/macbench-replay-291.json` |
| 2 | **Finder menu-bar clicks unreachable** — "View" declined as ambiguous (16 substring matches), "显示" absent; 052, 053, 054, 057, 060, 061, 066 (~7) | Menu-bar items live outside the window tree; the existing menu fallback only ran when the window query was fully idle, so an ambiguous window match blocked it. | New `_menu_click`: after the window-tree attempt fails, match the query against `menu_elements()` only and AXPress the menubar item directly (skips ambiguity in the window pool). | code + 78 tests |
| 3 | **Template misfire** — 070 planned TextEdit typing because the prompt mentioned "TextEdit.app's bundle" | `_textedit_steps` matched any "textedit" + "write …" | Skip the template when the instruction mentions `TextEdit.app`, `TextEdit's` or `TextEdit bundle` | code + tests |
| 4 | **Timeout / budget** — 13 tasks killed at 300 s (planner slow) and 5 eval.sh killed at 60 s; 081 hit "foreground budget spent" | Runner defaults too tight for the free planner; eval.sh AppleScript queries sometimes need >60 s; the foreground budget starts before planning. | Runner defaults: task timeout 480 s, agent budget 450 s, eval timeout 120 s | `experiments/macbench_eval.py` |
| 5 | **044-terminal-pipe-grep "expected 5, got 4"** | **Benchmark label defect, not the agent**: the fixture has 4 case-sensitive `kinbench` lines (line 3 is `KINBENCH`, line 7 is `KinBench`), so `grep -c 'kinbench'` → 4 is correct. | none (recorded; do not change the benchmark) | `tasks/044-terminal-pipe-grep/{setup,eval}.sh` |
| 6 | Planner 502 / slow (root of many 300 s timeouts) | Free model infrastructure (`PrimeIntellect/INTELLECT-4-free`), not the agent | none in code; runner timeout raised (class 4) | 5-retry logs |

Unchanged from the earlier report: 62-task slice 20/62 = 32.3% (hints stripped), 15-task slice
8/15 = 53.3% (hints stripped) / 6/15 (hints present), published kinclaw reference 48.0% STRICT.
The 62-task numbers above are the before-measurement; the fixes are validated only by the
single 291 replay, per the owner's "fix first, measure once" rule.

## 7. Second round: largest still-open class fixed

After the four fixes in §6, the classes still open in the 62-task run were: Terminal type
verification refusing when the shell's `AXValue` is unreadable (082, 083, 089, 084, ~4),
menu-label locale mismatch (queries in Chinese "显示" against an English View menu, and
"the File menu … no element"), 4; key steps whose shortcut leaves the AX tree unchanged
(007, 060, 066), 3; the Go-to-Folder sheet not in the pool (071), 1; free-planner 502 /
timeout (13, external; runner timeout raised); and the 044 label defect (not fixed).

**Chosen class: Terminal type verification when the shell exposes no readable AXValue**
(082 `find …`, 083 `cd …`, 089 `zip -P …`, 084 `mkdir …`). The keystrokes were posted to
the focused editor, but `read_text` raised `Unsupported: 'shell' exposes no readable
AXValue`, so the step was refused.

Fix (commit `5f57aa5`, main tip `9e173e0`): `SkyfallAgent._verify_typed` receives the type
receipt and, only when the read-back is unavailable and the tree text does not show the
text, accepts the step if ALL of: element role is editable (`editor`/`field`), the receipt
reports `typed == text` with `characters >= len(text)`, and `verify_focus` says the element
is the system-wide focused control. Otherwise the step is still refused. Recorded in the
log as "text unreadable …; verified by keystroke receipt of N chars into the focused editor".

Replay (one task): **082-finder-find-duplicates FAIL → PASS** (195.4 s, `results/macbench-replay-082.json`,
eval PASS: both duplicate pairs identified). Log note: in this replay state Terminal's
AXValue was readable again, so the step verified by read-back ("read back …") rather than
through the new receipt branch; the receipt branch itself is a unit-tested fallback.

## 8. Menu-label locale class (commit 09a9fc7)

Class: Finder menu-bar clicks failed because `menu_elements()` only collected leaf `AXMenuItem`s
and never the top-level `AXMenuBarItem` titles, so a query like "View" could not resolve; a query
in the other language ("显示" from a Chinese plan on an English menu bar) never matched either.

Fix: `driver_macos.menu_elements()` now includes `AXMenuBarItem` nodes (flagged `menubar`),
and `SkyfallAgent._menu_click` retries a failed query with a small bilingual alias table for
standard macOS menu names (View↔显示, File↔文件, …) read against the app's own menu titles.

Replay (one task, 052-finder-toggle-sidebar): the agent's log now shows
`step 1 click verified: menu item 'View' pressed` and `step 2 click verified: menu item
'Hide Sidebar' pressed` — the menu path works — but `eval.sh` still reports
`post ShowSidebar: 1` (expected 0), i.e. the toggle did not update Finder's
`com.apple.finder ShowSidebar` default. The menu press itself is confirmed; the task's
evaluator state did not change. Not re-run per the one-replay rule.

## 9. Menu-bar press seam (commit f52e3ad)

Per the follow-up, `_menu_click` now ensures the target app has a key window before pressing
a menu-bar item: if the observation tree has no `window` element it sends `cmd+n`, waits, then
presses. Replay of 052 (`results/macbench-replay-052b.json`): steps still verify
(`menu item 'View' pressed`, `menu item 'Hide Sidebar' pressed`) but `eval.sh` again reads
`post ShowSidebar: 1` — FAIL. Manual probes on this Mac (recorded here) show the same with a
real pointer click: clicking the View menubar item (geometry from AX) opened the menu and the
Hide Sidebar item got a real position (184,312 262×24), a click at its centre landed, yet the
sidebar element count and `com.apple.finder ShowSidebar` stayed unchanged. So the premise that
the press only needed a key window does not hold on this Mac; the evaluator's state key was
not updated by the menu toggle in these runs.

## Provenance

External reference: macbench (LocalKinAI), MIT, README v0.2 numbers
(kinclaw + Kimi 182/379 = 48.0% STRICT; LLM-only 30.4%; verifier ceiling
84.3%). Those are the benchmark's own published figures, not our runs.

Our runs, each read from a committed results file (SHA = commit that added it):

| measurement | results file(s) | commit |
| --- | --- | --- |
| 15-task slice, hints present: pass 1 2/15, recovery 6/15 | `results/macbench-run-20261227.json`, `results/macbench-rerun-unplanned.json`, `results/macbench-rerun2.json`, `results/macbench-smoke.json` | `0405d41` |
| 15-task slice, hints stripped: 8/15 | `results/macbench-strip15*.json` (pass 001, 005, 008, 024, 025, 026, 043, 062, 083 — 8/15) | `4952d4f` |
| 62-task Finder+Terminal slice, hints stripped: 20/62 (32.3%) | `results/macbench-wide62*.json`, `results/macbench.slice-wide.json` | `7bb56d1` |
| Task 291 replay FAIL → PASS | `results/macbench-replay-291.json` | `1fb0a12` |
| Task 082 replay FAIL → PASS | `results/macbench-replay-082.json` | `5f57aa5` |
| Task 052 menu press verified, eval still FAIL | `results/macbench-replay-052.json`, `052b.json` | `09a9fc7`, `f52e3ad` |

Section 6/7/8/9 replay numbers are single observations after the fixes, not a
re-run of the 62-task slice; the 20/62 figure is the before-measurement.
