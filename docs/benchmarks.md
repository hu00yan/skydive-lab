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

---

## 免费模型实测（2026-12-23）：零成本那一档能不能进视觉环

不是排行榜，是**用本仓库自己的协议、在零成本端点上跑的** 86 次真实调用。
一分钱没花（每个调用的 `usage` 计价都是 0），一次跑完 609 秒，全程单进程、无 GUI 应用、
无前台输入（开始和结束各查一次 `pmset -g therm`，都是 ok）。

```bash
python3 experiments/free_models_sweep.py --budget-seconds 900
```

- 端点：Magpie 网关 `http://127.0.0.1:3425/v1`（不需要 key），免费模型包括 `group/test`、
  `opencode-zen-free/*-free`；`PrimeIntellect/INTELLECT-4-free` 直连 `api.pinference.ai`
  还列着 `INTELLECT-4 (free, non ZDR)`，价格为 0。
- 守卫：脚本先读 `/v1/models`，凡是被标价 > 0 的一律拒绝运行（这次被拒 0 个）。
- 环境：`experiments/make_frames.sh` 现在也生成 `scene_d`（两按钮），四张 1280×800 合成桌面，
  按 32×32 px/token 缩放到 256 / 768 / 2048 三档，真值坐标也在缩放后的空间里比较。

### 表 1：单目标定位，误差 vs 视觉预算

`成功` = 点中误差 ≤ 40 px（不到按钮半宽）；`单目标中位误差` 是 scene_a/b/c 三张图的中位数，
`scene_d`（两按钮选较小）单独列在表 2，否则会把两种情况混成一个数。

| 模型 | 预算 | 成功(≤40px) | 单目标中位误差 | 中位延迟 | 中位 prompt tok |
| --- | ---: | ---: | ---: | ---: | ---: |
| group/test | 256 | 1/4 | 40.7 px | 3745 ms | 277 |
| group/test | 768 | 2/4 | 10.6 px | 3830 ms | 553 |
| group/test | 2048 | 3/4 | 0.0 px | 2816 ms | 717 |
| deepseek-v4.1-flash-free | 256 | 1/4 | 58.1 px | 2408 ms | 864 |
| deepseek-v4.1-flash-free | 768 | 1/4 | 50.5 px | 2604 ms | 1150 |
| deepseek-v4.1-flash-free | 2048 | 3/4 | 0.0 px | 2478 ms | 1316 |
| subq-savant-1.4-free | 256 | 2/4 | 22.4 px | 3488 ms | 861 |
| subq-savant-1.4-free | 768 | 3/4 | 3.6 px | 1838 ms | 1150 |
| subq-savant-1.4-free | 2048 | 3/4 | 1.0 px | 2418 ms | 1314 |
| mimo-v2.6-flash-free | 256 | 3/4 | 9.6 px | 5432 ms | 782 |
| mimo-v2.6-flash-free | 768 | 3/4 | 3.5 px | 6037 ms | 1292 |
| mimo-v2.6-flash-free | 2048 | 3/4 | 0.0 px | 6062 ms | 1522 |
| hy4-flash-free | 256 | 3/4 | 7.0 px | 9564 ms | 823 |
| hy4-flash-free | 768 | 2/4 | 38.8 px | 9369 ms | 1342 |
| hy4-flash-free | 2048 | 3/4 | 0.0 px | 8380 ms | 1575 |

### 表 2：关系型选择（"两个红按钮，点较小的那个"）—— 全军覆没

| 模型 | 256 | 768 | 2048 |
| --- | ---: | ---: | ---: |
| group/test | 400 px 错 | 715 px 错 | 816 px 错 |
| deepseek-v4.1-flash-free | 406 px 错 | 718 px 错 | 未答（回了 tool_call） |
| subq-savant-1.4-free | 387 px 错 | 723 px 错 | 816 px 错 |
| mimo-v2.6-flash-free | 416 px 错 | 720 px 错 | 818 px 错 |
| hy4-flash-free | 410 px 错 | 708 px 错 | 818 px 错 |

**14 次尝试，0 次点对**；误差 387–818 px，正好是两个按钮之间的距离——它们都点了大的那个。
和 `results/stability.md` 里付费便宜模型（deepseek 818 px、mistral-5-nano 808 px）是同一个失败，
所以这不是免费档的问题，是**这一类模型不会做比较**。加预算治不了：2048 比 256 还准不了。

### 表 3：走完任务需要几步（`harness/baseline.py` 那三道预登记任务）

模型只挑**标签**，坐标由 `harness` 解析，跑在无头的 `FakeDriver` 上，一次 GUI 都没开。
任务做完没有由判据（`FakeApp.done()`）决定，模型说 "done" 不算数。

| 模型 | t-click-button | t-type-field | t-two-step | 三轮合计 |
| --- | --- | --- | --- | ---: |
| group/test | ✅ 1 步 | ✅ 1 步 | ✅ 2 步 | 9.0 s |
| deepseek-v4.1-flash-free | ✅ 1 步 | ✅ 2 步 | ✅ 3 步 | 14.8 s |
| subq-savant-1.4-free | ✅ 1 步 | ✅ 2 步 | ✅ 2 步 | 22.6 s |
| mimo-v2.6-flash-free | ✅ 1 步 | ❌ 1 步 | ❌ 0 步 | 14.9 s |
| hy4-flash-free | ✅ 1 步 | ✅ 1 步 | ❌ 1 步 | 81.2 s |
| INTELLECT-4-free | ✅ 1 步 | ✅ 1 步 | ✅ 2 步 | 33.4 s |

失败都记下来了，没重试到通过：`mimo` 两个任务都栽在**指令跟随**（一次点了 Search、一次回了
一段散文解析不出来）；`hy4` 是提供商 `502 empty reply`。

### 试过但用不了的免费模型（证据，不是猜测）

| 模型 | 实测原因 |
| --- | --- |
| `PrimeIntellect/INTELLECT-4-free`（视觉） | **只有文本**：让它描述截图，原话 "I don't see any image attached to your message" |
| `opencode-zen-free/iceman-free` | 不定位：2500 token 下稳定回 `act click 0 0`（误差 306 / 974 px），每次 15–30 s |
| `opencode-zen-free/nemotron-3.5-super-vl-free` | `503 Endpoint is unavailable` |
| `opencode-zen-free/longcat-2.5-preview-free`、`step-5-preview-free`、`muse-spark-1.3-contributor-free` | `404`：已经不是 OpenCode 的免费模型了 |
| `workbuddy-ai/deepseek-v4.1-flash` | `403`：账号被提供商限制 |
| `opencode-zen-free/big-pickle`、`flint-v1.1-free`、`muse-ember-1.1-free` | 900 token 下只有思考、没有输出（没在 2500 下重试） |

### 这些数字落到选型上

1. **免费档做"点这个按钮"是够的，但要给够 token。** 2048 预算下五个模型都是 0–2 px，
   和上一轮付费 deepseek 同水平；256 预算下 median 从 7 px（hy4）烂到 58 px（deepseek）。
   **cruise 档不该是 256，至少 768，静态帧 2048 不亏**——prompt token 从 277 涨到 717，
   在免费端点上这是零成本，在付费端点上按 0.05–0.1 $/M 算也约 3.5e-5 $/次。
2. **关系型选择（"较小的 / 右边那个 / 第三个"）不要交给免费档，加预算也没用。**
   要么先用 AX 树/OCR 把候选缩到一个（本仓库 `guarded_click_from_model` 的做法），
   要么升级到 GUI 专用模型。
3. **`INTELLECT-4-free` 别放进视觉环，可以放进规划环。** 它看不见图，但在表 3 里三道任务
   1–2 步全过；它是推理模型，输出预算给到 6000 以上（2500 时端点返回 502
   "the whole output spent on reasoning"）。
4. **延迟是免费档的真实代价**：单次定位 1.8–9.6 s，比付费 ui-tars 的 745–876 ms 慢一个量级。
   500 ms 的环里它只能当"慢脑"，快脑必须靠确定性手段。
5. **推理型免费模型（hy4）不稳定**：每次 800–1600 输出 token、8–10 s，还贡献了本次唯一的
   两次 `502`。要 500 ms 级就别选它；subq-savant-1.4-free 是这一档里最快又准的。

### 局限（说清楚才敢用）

- 每格 n=1、四张合成图，只够回答"这一类行不行"，**不能排模型名次**。
- 合成桌面比真实界面干净得多；真实界面上还有 OCR/AX 树，论文里 ScreenSpot-Pro 的 57.6%
  （通用 27B）才是"专业软件定位"的真实水位。
- `deepseek-v4.1-flash-free` 的 scene_d@2048 回了 `tool_call` 而不是 DSL，按"未答"记，
  没有替它补跑——补跑就等于挑样本。
