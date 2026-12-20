# 别再自己造实验了：公开基准里的真实水位（2026-12-19 快照）

> 数据全部来自公开排行榜，不是我自己跑的。自己跑的那几个合成实验只用来验证
> "某一类模型在某一类子任务上会不会稳定失败"，不能当排名用。

## OSWorld 2.1（108 个长程桌面任务，partial score）

| 排名 | 模型 | 分数 | 谁跑的 |
| ---: | --- | ---: | --- |
| 1 | Claude Opus 5.5 | 81.8% | Anthropic 自报 |
| 2 | Claude Fable 5.1 | 80.7% | Anthropic 自报 |
| 3 | Claude Sonnet 5.5 | 80.1% | Anthropic 自报 |
| 4 | MiniMax M4 | 80.0% | MiniMax 自报 |
| 5 | Kimi K3.1 Pro | 79.6% | Moonshot 自报 |

来源：benchlm.ai 的 OSWorld 2.1 页（14 个模型，全部实验室自报，无独立复现）。
读法：**95% 置信区间约 ±9 分**，前五名基本并列，别拿 1–2 分差距做架构决策。

Skydive 官方在这套基准上的说法是"准确率与旧版持平、单任务 11 分钟 → 2 分钟"，
也就是**它优化的是时间，不是分数**——这与我之前那份报告的核心判断一致。

## ScreenSpot-Pro（1,581 个专业软件界面定位题，no tools）

| 排名 | 模型 | 准确率 |
| ---: | --- | ---: |
| 1 | GPT-6 Astra | **92.7%** |
| 2 | Inkling 2 Small（开源最优） | 83.8% |
| 3 | GPT-5.6 Sol | 76.9% |
| 4 | Inkling 2 Mini | 76.5% |
| 5 | Muse Glimmer-30B | 75.4% |
| 6 | Muse Glimmer 1.5 | 72.6% |
| 7 | Qwen3.8-27B | 57.6% |
| 8 | Nemotron 3.5 Super VL | 43.5% |
| 9 | Gemma 4 31B | 5.9% |

来源：llmlearner 的 ScreenSpot-Pro no-tools 榜，取自 OpenAI GPT-6 Astra 发布页的 no-tools 行。

**这张表才是"定位"这件事的真实水位**：通用开源 27B 只有 57.6%，小模型 5–44%，
顶级闭源 92.7%。我那几个合成实验里"单目标 1 px、两按钮选小的 800 px"的断层，
和 57.6% 这个数字是同一个现象——**单点定位 ≠ 目标选择**。

## 这些数字怎么落到设计上

1. **规划交给前沿模型**（OSWorld 前五那一档），但一次任务只调几次，不在 500 ms 环里。
2. **定位别指望模型**：ScreenSpot-Pro 最好的也只 92.7%，而专业软件里 8% 的失误就是点错按钮。
   确定性手段（代码/无障碍树/OCR）能拿到的目标，就一定不要交给模型。
3. **模型只在"确定性手段拿不到唯一候选"时兜底**，而且只能从已有候选里选，不许自报坐标
   —— `harness/loop.py` 里的 `guarded_click_from_model` 就是这条规则的实现。
4. **基准只用来判断代际**，不要用我这种 n=3 的合成实验排名。

## 还没接上的基准

`relay.simular.cloud/mcp`（Simular 的 CUA）目前接不上，原因已定位：

- MCP 端点返回 **401**；
- opencode 里存的 `box` 凭据：access token **2026-11-04 就已过期**，refresh token 再刷新返回
  `invalid_grant`（"the code or refresh token is invalid, expired, spent, or for another client"）；
- 所以 `opencode mcp auth box` 会提示 "already has valid credentials. Re-authenticate?"，
  **必须选 Yes 走一次新的 OAuth**，旧凭据已经不可用。

接上之后它可以作为外部 harness 的对照组：同一批任务，比较"我们的确定性壳"与"他们的 CUA"。
