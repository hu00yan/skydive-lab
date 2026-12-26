# Skyfall × Solo Arcanum (MTG) — pre-registered live pass (2026-12-26)

Subject: `/Applications/Solo Arcanum.app` (`dev.arcanetable.desktop` 0.4.11, window
title 独弈), a local MTG client with 4 bundled Vintage decks plus 10 more under
`~/Library/Application Support/SA/decks` (installed on this Mac, configured by
the owner).

Question: can Skydive drive a real card game end to end through the UI —
launch → Vintage → pick a configured deck → game vs the AI → a few turns —
reading the board from screenshots?

The brief assumed the accessibility tree would not describe cards. That is the
first thing this pass checks; the earlier probe already showed a DOM-level tree
with Chinese card names, so the path is **tree-first, vision recorded alongside**.

## Measured (one live pass, screen lock held, `~/.capy/locks/screen.lock`)

1. **Accessibility exposure** — number of AX elements and labelled elements in
   the lobby and in-game, and whether card names / oracle text are in the tree.
2. **End-to-end game** (primary success): reach turn 3 with at least one legal
   play in each of our turns (turn 1: land + spell; turn 3: ≥1 legal play),
   no crash and no unrecoverable dialog.
3. **Vision read**: tesseract (`chi_sim+eng`) on the window capture of our main
   phase vs the AX hand labels — how many of the hand card names OCR recovers.
4. **Vision grounding**: on-device Gemma 4 E2B (`harness.skyfall_vision.GemmaGrounder`)
   on the live window shot, target 进入开战步骤; success if the returned point
   is inside the AX box of that button. The grounded point is the click for the
   first advance-to-combat action; the AX centre is the fallback if the state
   does not change.
5. **Model decisions**: on-device Gemma (`SkyfallModel.decide`, text scoring) is
   asked at every our-turn main-phase decision to pick from the candidate list
   (hand cards + advance button) with the intent
   “在你的行动阶段：打出一张牌（先出地，再出神器），或者进入开战步骤”.
   Recorded per step; the planner's deterministic choice is what ships unless
   the model's pick is also legal (it was not, in the offline probe).

## Frozen protocol

- P0: SIGTERM any running Solo Arcanum; `open -a "Solo Arcanum"`; wait for the
  window; activate. Exit 3 if the console is locked.
- P1: lobby → press **人机对战** (AXPress).
- P2: 选择模式 dialog → click the 最近玩过 row (Vintage); confirm the next
  dialog heading is 特选 Vintage. If not, vision-ground 特选 Vintage on the
  dialog shot and click it (recorded).
- P3: open the 我方套牌 popup → pick menuitem **Vintage — Mono-White Initiative**
  → confirm the preview text changed.
- P4: press **开始对局**.
- P5: mulligan screen → press **保留这副手牌**.
- P6: loop (≤ 70 steps, 1 s pause when waiting on the opponent):
  1. 游戏已暂停 → press 继续对战.
  2. 保留这副手牌 → press.
  3. 全部结算… → pointer click it (resolves our stack); else 结算 → click.
  4. our turn, 行动 step: land in hand and no land 新进场 → play the land;
     else a 神器 hand card → cast it; else 进入开战步骤 (vision-grounded click
     the first time, AX centre after).
  5. our turn, later steps: any button starting 进入… → click; else 结束回合.
  6. opponent turn: sleep 1 s.
  7. stop when turn ≥ 3 and we have acted in it; or the game ends.
- P7: leave the game running (the test was asked for); write trace JSON.

Each step's observation (turn, whose turn, step, hand labels, stack/resolve
buttons), the model's candidates and pick, the action, and whether the state
changed afterwards are written to `results/skyfall-mtg-live.json`.

## Prior probe facts (not part of the measured pass)

- Lobby tree: 23 labelled elements; in-game ~70–106, card names + oracle text.
- 最近玩过 row → 特选 Vintage; 我方套牌 popup → 10 Vintage decks.
- Pointer click on a hand card plays a land directly; a 0-cost artifact goes on
  the stack and 全部结算 resolves it with a pointer click (AXPress did not).
- A system microphone prompt of the Capy app sits over the centre of this
  display (not this thread's); clicks in the centre are avoided (AXPress used
  for lobby buttons), screenshots may include it.

## Wave 2 amendment (2026-12-26, after live pass 1 — dated, before pass 2)

Pass 1 (protocol as written above) ran 76 steps and stopped at turn 1, opponent's
part of the round: the game was waiting on a **pre-game hand-reveal prompt** the
protocol had no rule for — `选择要从起手牌中使用的牌（可以不选，直接确认）` with
button `确定 确认选择` (Chancellor of the Annex, 别馆督长 in the keep). Nothing
was advanced, no crash. Recorded as pass 1, not re-run as-is.

Frozen amendment for pass 2 (only these two rules change):

- **R-confirm**: any button whose label starts with 确定 / 确认 / 好 / 完成 / 是
  is pressed (pointer) when no other rule applies; logged as `confirm`.
- **Loop cap** raised to 120 steps, wait sleep 0.8 s (pass 1 spent 70 × ~1.2 s
  idle while the prompt sat unanswered).

Everything else (P0–P7, success criteria, measurements) unchanged.

## Wave 3 amendment (2026-12-26, after live pass 2 — dated, before pass 3)

Pass 2 ran 126 steps (207 s). It passed the pre-game prompt (R-confirm) and
reached round 2, our main phase: cast one 五彩玛珂 (stack resolved with a
vision-grounded click on 结算), then stalled repeating a click that did not
land. Three planner bugs, all offline-fixed before pass 3:

- **hand candidates** — the hand band was y-extended by 60 pt, so a Chrome Mox
  on 你的战场 (centre y 753.5) and a turn-banner text (`第 2 回合 · …`) were
  counted as hand cards and kept being clicked on the battlefield. Hand cards
  now must be `button`/`group` roles with `e.y >= 你的手牌.top`.
- **land played** — `新进场` was matched across the whole tree, so the
  opponent's newly-entered land marked ours as played (we skipped our land on
  round 2). Now only elements inside 你的战场 count.
- **castable artifact** — any 神器 in hand was clicked, including 虚空魔镜
  (cost {2}, unplayable with no mana). Only 玛珂 (Mox, cost 0) is castable in
  this planner; and an action whose state digest does not change is marked
  failed for the rest of the round so the planner falls to its next rule
  (advance) instead of clicking it again.

P0–P7 and the success criteria are unchanged.

## Wave 4 amendment (2026-12-26, after live pass 3 — dated, before pass 4)

Pass 3 reached round 3 (33 steps, 84.6 s, app alive, no crash) and exited 0,
but inspection of the trace shows the round-3 stop fired after a step advance
only, and no land was ever played: the land rule matched the literal
` · 地` label, while the basic lands are `平原 · 基本地～平原`.

Frozen fixes for pass 4:

- **land**: a hand card is a land when the text after ` · ` contains 地
  (平原 · 基本地～平原 qualifies; 神器 / 生物 do not).
- **stop condition**: round ≥ 3 counts as reached only after a card play
  (`play_land` or `cast_artifact`) in that round has been verified, not an
  `advance` alone.

P0–P7 and the measurement set are unchanged.
