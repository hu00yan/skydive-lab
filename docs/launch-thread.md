# X launch thread — 中文草稿 / Chinese draft

Status: **draft, not posted**. 8 posts. Numbers are from
`docs/skydive-results.md` and the committed results files; do not publish
until the owner gives the go-ahead.

Screenshot suggestion (attach to post 2 or 7):
`results/voice-hotkey-shots/pill-20261227-122800.png` — the HUD pill:
`✓ done: TextEdit, new document, type hello from skydive (4/4 steps, plan
template:textedit, 4035 ms)`. Crop to the pill and the transcript; the raw
file is a full desktop capture. The repo and the GitHub link stay private
until the publish switch is flipped.

---

**1 / 8**

SkyDiveLab 开源了：一个本地、语音优先的 macOS computer-use agent。

按一个快捷键，说一句话，它在真实桌面上执行，每一步都回读 AX tree 验证。不出网、不调云端模型、不花钱。

repo: https://github.com/hu00yan/skydive-lab

**2 / 8**

Loop 很薄：

hotkey → mic → local whisper (whisper.cpp / mlx) → deterministic planner → AX action → tree re-read verify → memory

没有 screenshot loop，不依赖 vision grounding；目标来自 Accessibility tree，验证是动作之后重新读树。记忆存 pin、flow、summary。

**3 / 8**

我们自己的 34-task hard suite：

• run 15: 33/34 tasks、128/129 steps；唯一失手的 E10 被 below-fold 挡住后如实拒绝，修好后 3/3
• step p50 706 ms / p95 1.70 s
• 0 model calls、0 replans、0 stale clicks
• 20-task 基座 20/20、69/69 steps

**4 / 8**

延迟（本地、零模型调用）：

• reaction path p50 28.7 ms
• barge-in：关键词说完→loop halt p50 75.8 ms；event→halt p50 32.4 ms
• instant grammar 匹配 p50 4.3 µs；live scroll 257 ms、open Calculator 480 ms
• voice：STT p50 404 ms，speech end→transcript p50 647 ms

**5 / 8**

公开基准 macbench（hints stripped，免费 text planner）：

• 15-task slice：8/15 (53.3%)
• 62-task Finder+Terminal slice：20/62 (32.3%)
• 同榜发布参考 kinclaw + Kimi：48.0% STRICT

还没到同水平，slice 也不同；失败主要是 Terminal readback 和 Finder menu。结果全在 repo。

**6 / 8**

也写清楚它不会什么：

• vision grounding：Gemma 4 E2B 0/5、sensenova 1/4，真正干活的是 AX tree
• virtual display：能创建 head（368 ms），但 CGEventPostToPid 是死的，没有后台指针通道
• Windows：只有接口，未在真机验证
• 模板以外的自由语音 → unplanned

**7 / 8**

几个我们觉得值得抄的设计决定：

1) 优先级：background AX → virtual display → 最后才占用屏幕（34 个任务里 22 个纯 AX 可跑）
2) 每步 tree re-read 验证；变了才算过，没变就 settle + retry
3) pin / flow / summary 记忆，跨 session 复用
4) 每个数字都带 commit 和 results JSON

**8 / 8**

怎么玩：

```bash
git clone https://github.com/hu00yan/skydive-lab
cd skydive-lab
tools/skydive "open the notes app"
```

需要 macOS + Accessibility / Screen Recording / Microphone 权限。欢迎 issue / PR，也欢迎来对一遍我们的数字。

---

## Notes for the owner

- 发布前把 repo 从 private 翻成 public（这一步由你来做）；链接确认：`hu00yan/skydive-lab`。
- 截图建议用 pill 那张：`results/voice-hotkey-shots/pill-20261227-122800.png`；记得裁掉桌面其它区域。
- If X's 280 weighted-character limit is tight, posts 3 and 5 are the ones
  to split: post 3 → score, post 5 → macbench slice + reference.
- 数据来源 / sources: `docs/skydive-results.md`; commits `0136d4c`
  (run 15), `25500f9` (E10), `8a6c063` / `fead270` (reaction), `7ab5aa9`
  (barge-in), `5b89954` / `77f593f` (instant), `a7cc458` (voice),
  `4952d4f` / `7bb56d1` (macbench), `4f04679` (vision), `5d42579` (virtual display).
