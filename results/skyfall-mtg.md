# Skyfall × Solo Arcanum (MTG) — end-to-end live result

Runner: `experiments/skyfall_mtg.py` (live pass under `~/.capy/locks/screen.lock`).
Pre-registration and dated amendments: `results/skyfall-mtg-prereg.md`.
Traces: `results/skyfall-mtg-live-pass1.json` … `-pass3.json` (failed attempts,
offline-fixed) and `results/skyfall-mtg-live.json` (pass 4, the measured pass).

## Finding 1 — the app has a full accessibility tree (the brief's premise is false)

Solo Arcanum (`dev.arcanetable.desktop` 0.4.11, window 独弈) is a webview app: macOS
AX returns the DOM tree, localized zh-CN, **including cards**.

| screen | AX elements | examples |
| --- | --- | --- |
| lobby | 23, all labelled | 人机对战, 联机对战, 71 副可用套牌 |
| 选择模式 dialog | 60 | 1V1 / 2V2 / 多人混战, 本地 N 副套牌 per format |
| Vintage setup dialog | 71 | 我方套牌 popup, 10 `Vintage — …` menuitems, AI 难度 |
| in game | 70–115 | `废矿 · 地`, `五彩玛珂 · 神器`, `费用 {2}{W}`, oracle text, `当前步骤：行动`, `第 1 局 0:0 · 第 2 回合`, `你的回合`, `进入开战步骤`, `结算`, `全部结算 2 个对象依次结算`, `保留这副手牌` |

So the loop ran tree-first. Card name, type, cost and rules text are all in the tree.

## Finding 2 — end-to-end pass 4 (one live pass, screen lock held)

| phase | action | result |
| --- | --- | --- |
| lobby → PvAI | AXPress 人机对战 | 选择模式 dialog |
| format | pointer click 最近玩过 row → heading 特选 Vintage | ok |
| deck | 我方套牌 popup → `Vintage — Mono-White Initiative` | preview updated |
| start | AXPress 开始对局 → mulligan screen → AXPress 保留这副手牌 | in game |
| round 1 | 确定 确认选择 (pre-game reveal prompt) → play land `古墓` → cast `黑玉玛珂` → resolve → cast `五彩玛珂` → confirm imprint → advance | ok |
| round 1, AI | resolve ×4 (`结算` grounded click first, pointer after) | ok |
| round 2 | play land `卡拉卡斯` → 进入开战步骤 → 进入结束步骤 | ok |
| round 3 | play land `灵魂洞窟` | **stop: reached round 3 with a card play** |

32 steps, 83.6 s, no crash, app alive at the end (round 3, our main phase).
Success criterion as pre-registered: **met** (reach round 3, ≥1 legal play in each
of our turns — turn 1 land + two Moxes, turn 2 land, turn 3 land).

Passes 1–3 failed and were fixed offline, each recorded with a dated amendment:
P1 stalled on the pre-game hand-reveal prompt (no `confirm` rule); P2 stalled
repeating a click on a battlefield Mox counted as a hand card; P3 reached round 3
but never played a land (` · 地` matcher missed `平原 · 基本地～平原`) and stopped
on a step advance.

## Finding 3 — vision on this app

- **OCR** (`tesseract -l chi_sim+eng --psm 11 tsv` on the 3024×1776 window shot):
  0/7, 0/5, 0/5 hand card names recovered in the three main-phase reads. It
  returns 44–53 words of UI text but not card names (tiny stylised card text).
- **Grounding** (on-device Gemma 4 E2B, `GemmaGrounder`): 4 attempts in pass 4 —
  `结算` point (1383,866) inside its box (hit); `结算` (1338,827) outside;
  `进入结束步骤` (1334,809) outside; `进入开战步骤` (1334,843) outside. 1/4 inside;
  every miss fell back to the AX centre and the intended action still landed.
  (Pass 2: 4/5 inside on 结算; the grounder is more reliable on the big
  bottom-right button than on the step button.)
- A macOS microphone prompt for the Capy app sat over the centre of this display
  for the whole session (not from this thread). Clicks avoided it (lobby via
  AXPress, the 最近玩过 row at its left edge); it pollutes window screenshots.

## Finding 4 — what the on-device model decides

`SkyfallModel.decide` on the candidate list (hand cards + 进入开战步骤) with intent
“在你的行动阶段：打出一张牌（先出地，再出神器），或者进入开战步骤” — 11 calls
in pass 4: `进入开战步骤` ×7 (p .93–1.0, margin 19–23), `卡拉卡斯 · 传奇地` ×1
(p .95), `None` ×3 (p .91–.99). It never matched the planner's Mox plays; the
recorded decision is the planner's (tree-grounded), model pick logged per step.

## Cost

$0 — on-device Gemma 4 E2B only (no API calls).
