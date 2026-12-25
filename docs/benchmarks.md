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

> **更正（2026-12-23）**：这一格的"较小"本身没有唯一解——98×96 比 150×50 窄但面积更大
> （9,408 vs 7,500 px²），14 次点击里有 13 次落在面积较小那一个的 40 px 内。所以这不是
> "不会比较"，是"标签选了两条轴里的一条"。检测与结论见文末
> [关系型指令：确定性剪枝](#关系型指令确定性剪枝2026-12-23)。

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

---

## 关系型指令：确定性剪枝（2026-12-23）

"点两个红按钮里较小的那个"这类指令，**先由元素树定，定不了才问模型**。
实现在 `harness/prune.py`，无依赖、无模型、可无头测试；实验在
`experiments/relational_pruner.py`，数据在 `results/relational-pruner.json`，
详表在 `results/relational-pruner.md`。

```bash
python3 experiments/relational_pruner.py --only coverage     # 24 道题，不联网
python3 experiments/relational_pruner.py --budget-seconds 900
```

覆盖的四类：比较级（smaller/larger、左/右/上/下、最近/最远）、同级属性上的最高级
（最小/最宽/标签最长）、否定（不是 Cancel、不是较小那个）、计数（第三个、左起第二个、最后一个）。

### 表 4：关系题覆盖（24 题，零模型调用）

| 类别 | 题数 | 判对 | 判错 | 正确拒绝 |
| --- | ---: | ---: | ---: | ---: |
| 比较级 | 8 | 8 | 0 | — |
| 最高级 | 4 | 4 | 0 | — |
| 否定 | 2 | 2 | 0 | — |
| 计数 | 3 | 3 | 0 | — |
| 单选题 | 1 | 1 | 0 | — |
| 本来没有唯一解 | 6 | — | 0 | **6** |
| **合计** | **24** | **18** | **0** | **6** |

拒绝的 6 道都是有理由的：两个/三个红按钮只说 "click the red button"、两个一样大的问"较小"、
树上没有蓝色按钮、树里没有颜色却要求"不是红色的那个"（否定条件验证不了就不能当没说过）、
"除了 Approve 任意一个"（剩两个仍然没说是哪个）。

### 表 5：门禁前后（`group/test`，同一张图、同一句 prompt、同一 40 px 判据）

| 场景 | 指令 | 模型单独 | 门禁后 | 门禁后模型调用 |
| --- | --- | --- | --- | ---: |
| scene_a（非关系，对照） | Click the red button. | 2/3 | **3/3**，0.0 px | 0 |
| scene_e（可判定的两按钮） | …the smaller of the two red buttons | 2/3 | **3/3**，0.0 px | 0 |
| scene_f（三按钮数第二个） | the second red button from the left | 3/3 | **3/3**，0.0 px | 0 |
| scene_g（说不清的三按钮） | Click the red button. | — | 剪枝器拒绝，**3/3 问模型** | 3 |

模型单独那臂的两次失手都在 256 预算（77.5 px / 44.4 px），768 以上是 0–6 px。
门禁后 9/9 全对且**没有一次模型调用**：坐标是从树里算的，不是猜的。
scene_g 证明门禁不是"拒绝干活"——剪枝器说不清时模型照样被叫出来。

为什么这一格只跑了一个模型：`opencode-zen-free/*` 四个模型在运行时全部返回
`Free usage limit reached`（上午那轮 86 次调用把当日额度用完了），`INTELLECT-4-free` 没有视觉。
这不是结论的一部分，是额度；恢复后用 `--models a,b,c` 补跑同一条命令。

### 表 6：`scene_d` 的 "较小" 到底是谁

| 按钮 | 尺寸 | 面积 | 结论 |
| --- | --- | ---: | --- |
| 标成 "small" 的 (198,200) | 98×96 | 9,408 px² | 更窄、**面积更大** |
| 标成 "big" 的 (898,598) | 150×50 | 7,500 px² | 更宽、**面积更小** |

拿基准自己的 14 格回放：**0/14** 落在标签 (247,248) 的 40 px 内，**13/14** 落在剪枝器答案
(973,623) 的 40 px 内（中位 8.5 px；2048 下 1–4 px）。上一轮的 0/14 是**标签没有唯一解**，
不是模型不会比较。剪枝器对这种题给答案但标 `confidence=assumed`，并把两条轴的分歧写进 note；
要更严格就用 `prune_min_confidence="certain"`，它会拒绝并要求升级。

### 接线

```python
AgentLoop(observe, planner, prune=True)                        # 默认关闭
AgentLoop(observe, planner, prune=True, prune_min_confidence="certain")
```

顺序不变：精确/前缀标签匹配 → 关系剪枝 → 模型只在剪枝器拒绝时被问，且只能从已有候选里选。

---

## 端侧策略：Skyfall 的 3.19 GB 包，接进我们自己的环（2026-12-23）

第一次有一个模型能在**本机、离线、无 app、无权限**的条件下，用 84–207 ms 做出
"从树的候选里选哪个元素"的决定。这也第一次给出一个清晰的边界：它的提示词里
**没有坐标**，所以关系/几何题它结构性地答不了，而视觉接地的价格是 1.29 s。

```bash
python3 experiments/skyfall_policy.py --repeats 5 --model <...>.litertlm
python3 -m unittest harness.tests.test_skyfall          # 12 个测试，不需要模型
```

详表、局限和交叉验证在 `results/skyfall-policy.md`；代码 `harness/skyfall.py`。

### 表 7：三种延迟，和我们的免费档/付费档放一起

| 通道 | 我们测到 | 谁测的 |
| --- | ---: | --- |
| 端侧决策（树 5–43 元素，暖） | **84–207 ms** | 本表，M1 Pro，load 22–25 |
| 端侧 router（8 路由打分，暖） | 92–94 ms | 本表 |
| 端侧视觉接地（原生 1280×800） | **1.29 s** | 本表，n=25 |
| 免费 API 模型（单次定位） | 1.8–9.6 s | 表 1 |
| 付费 UI-TARS | 745–876 ms | `results/stability.md` |

**读法**：树内决策比免费档快一个量级；视觉接地和免费档的下限一样慢，
精度还不如免费档的 2048 档（0–2 px vs 6.5–13 px）。所以端侧模型买的是
"语义匹配 + 正确拒绝 + 零成本零网络"，不是"更准的点"。

### 表 8：它答什么、不答什么（同一批 scene_a–g）

| 类别 | 结果 | 原因 |
| --- | --- | --- |
| 树里标签能匹配（scene_a/b/c） | **3/3**，P=1.0，0 px | 这是它训练的那个任务 |
| 树里没有颜色（scene_a_no_colour） | 正确回答 `none`，P=1.0 | 拒绝而不是瞎点 |
| 关系题（scene_d/e/f，中性标签） | **0/3，全部 `none`** | 提示词只有 `id role "label"`，没有坐标；scene_d 和 scene_e 喂进去是**同一个前缀** |
| 无唯一解（scene_g） | 正确拒绝，P=0.998 | 和剪枝器一致 |
| 视觉接地解关系题（scene_e） | 9.2 px 点对 | 树路径不行、像素路径行 |

**结论落到接线上**：关系/几何继续归 `harness/prune.py`（18/18、零模型调用），
端侧模型只在标签匹配上工作，且只能从候选里选。这和他们自己的设计一致
（"deterministic rules decide most commands before the model is called"），
只是他们把规则写死在自己的 app 里，我们把规则写在自己的环里。

### 不能引用的数字

他们发表的 **98.1% router / 100% decide / 100% verify** 是在他们自己的 UiPad
660 格 held-out split 上、用完整的规则层+路由层+安全检查测的，`.litertlm` 本体、
Neural Engine 上跑。我们**没有那个 split**，上表每一格都是我们自己的题。
引用时只能写"他们自报"，不能写成"实测"。

---

## 混合策略：剪枝器定几何、端侧模型定语义，在真机上三步对照（2026-12-23）

**这一节先写预测，再跑。** 预测写于 `experiments/hybrid_live.py` 第一次运行之前，
落在同一个 commit 里；下面的实测表是之后加的，预测一个字都没改。

```bash
python3 experiments/hybrid_live.py --modes pruner,model,hybrid --min-idle 0 --budget 40
```

### 赌的是什么

前两节各自把一侧量清楚了：几何 18/18、零模型调用（`harness/prune.py`），
语义 84–207 ms、关系题结构性全 `none`（`harness/skyfall.py`）。这一节的赌注是
**两者相加不是折中，而是并集**：剪枝器能证的就证，证不了的交给人格化的端侧模型，
于是同一份指令上混合应该只输在"树本身没答案"的那一格。

实现：`harness/policy.py`，一个 `choose(query, elements) -> Choice` 契约三种后端
（`pruner` / `model` / `hybrid`），默认关闭，`AgentLoop(policy=...)` 与
`python3 -m harness.cli --policy {pruner,model,hybrid}` 接入。策略只提议、不动作，
坐标永远来自树。

### 七步真机脚本（TextEdit 富文本窗 + Finder 列表窗，同一批窗口、同一批句子）

| 步 | 指令 | 家族 | 真值 |
| --- | --- | --- | --- |
| `finder_file` | Click the file named charlie.txt. | 语义 | `charlie.txt` |
| `finder_back` | Click the button that goes back to the previous folder. | 语义（无词表） | `back` |
| `finder_listview` | Click the radio button that shows the files as a list. | 语义（无词表） | `list view` |
| `te_focus` | Focus the text editor. | 语义 | 唯一 editor |
| `te_type` | Type skydive-lab into the text editor. | 语义 + 读回 | 同上，`read_text` 验证 |
| `te_smallest_button` | Click the smallest button. | **几何** | `font size`（19×13） |
| `te_second_checkbox` | Click the second checkbox from the left. | **几何** | `italic`（左起第二） |

### 预登记预测

| | 剪枝器单独 | 端侧模型单独 | 混合 |
| --- | --- | --- | --- |
| 决策延迟 p50 | **≤ 1 ms** | **90–250 ms** | **≤ 5 ms** |
| 决策延迟 p95 | ≤ 3 ms | ≤ 450 ms | 150–450 ms |
| 接地误差（选错的步） | 5 步解决、**0 px** | 5 步解决、**0 px** | 7 步全部 0 px |
| N=7 落地的步 | **5/7** | **5/7** | **7/7** |
| 每步模型调用 | 0 | 1 | **0.29**（7 步里 2 步） |

失败面的预测（写下来才好对照）：

- 剪枝器在 `finder_back`、`finder_listview` 上**必须**失手：它的词表里有
  button / radio，但没有 "previous folder" / "shows the files as a list" 这种语义，
  它应当返回 unresolved，而不是瞎挑一个。
- 端侧模型在 `te_smallest_button`、`te_second_checkbox` 上**必须**失手：
  提示词里每个元素只有 `id role "label"`，没有坐标（`results/skyfall-policy.md`
  表 2 的 0/3），预计它答 `none`、P≈0.79，或者答错的候选；
  若它答错，误差应当等于两个候选之间的**几何距离**（checkbox 之间约 24 px），
  而不是"稍微偏一点"。这一格是整个线程要看的对比。
- 混合的代价应该只落在 `finder_back`、`finder_listview` 两步上（剪枝器拒绝 →
  问模型），其余 5 步约 0.3 ms。
- 边界（写清楚才敢用）：N=7、每格一次、机器同时在跑别人的活（load ~6）；
  这不是一套基准，是一次带门禁的真实对照。凡与预测不符的格子，按实测写，
  并把原因追到分数/标签上，不追到"运气"。

### 实测（2026-12-23 23:22 Asia/Shanghai，同一台 Mac，load 5.9 起）

`python3 experiments/hybrid_live.py --modes pruner,model,hybrid --min-idle 0 --budget 60`
（三个 arm 背靠背，各一个 `driver.foreground()` 会话，退出时把前台还给原来那个 app）

| 步 | 家族 | 剪枝器 | 端侧模型 | 混合 |
| --- | --- | --- | --- | --- |
| `te_focus` | 语义 | declined 2.9 ms | **model 0 px** 1030 ms ✅ | **model 0 px** 344 ms ✅ |
| `te_type` | 语义 + 读回 | declined 0.2 ms | **model 0 px** 158 ms ✅ | **model 0 px** 159 ms ✅ |
| `te_second_checkbox` | **几何** | **pruner 0 px** 0.2 ms ✅ | none 258 ms ❌ | **pruner 0 px** 0.3 ms ✅ |
| `te_leftmost_checkbox` | **几何** | **pruner 0 px** 0.2 ms ✅ | none 157 ms ❌ | **pruner 0 px** 0.2 ms ✅ |
| `te_smallest_button` | 几何 | — 真值不唯一，见下 | — | — |
| `finder_file` | 语义 | declined 0.3 ms | model 双胞胎 390 px ✅ | model 双胞胎 390 px ✅ |
| `finder_share` | 语义 | declined 0.3 ms | none 298 ms ❌ | none 287 ms ❌ |
| `finder_listview` | 语义 | declined 0.3 ms | none 312 ms ❌ | none 301 ms ❌ |

| | 剪枝器单独 | 端侧模型单独 | 混合 | 预登记 |
| --- | --- | --- | --- | --- |
| 落地（N=7 可判） | **2/7** | **3/7** | **5/7** | 5 / 5 / 7 |
| 接地误差（选对的步） | **0 px**（2/2） | 0 px（2/2 中 1 步同标签双胞胎） | 0 px | 0 px |
| 决策延迟 p50 | **0.3 ms** | **298 ms** | **287 ms** | ≤1 / 90–250 / ≤5 |
| 决策延迟 p95 | 2.9 ms | 1030 ms | 466 ms | ≤3 / ≤450 / 150–450 |
| 每步模型调用 | 0 | 1.0（7 步 7 次） | **0.63**（8 步 5 次） | 0 / 1 / 0.29 |
| 树读取（每步，不算进决策） | Finder 0.9–1.9 s / TextEdit 30–65 ms | 同 | 同 | — |

**预测对了几条、错了几条，都说清楚：**

- ✅ **关系对比成立，而且成立两次**：`te_second_checkbox`（左起第二个）与
  `te_leftmost_checkbox`（最左），剪枝器 0.2 ms、0 px，端侧模型两次都答 `none`
  （p=0.996 / 极高置信的拒绝）。这就是这个线程要看的那一格：**几何归剪枝器**。
  代价是混合在这两步上只花 0.2 ms，模型一次都没被问。
- ✅ **语义归模型**：`te_focus`、`te_type`（真的打进富文本文档并用 `read_text`
  读回 `skydive-lab`）、`finder_file` 都由模型在 0 px 上解决，剪枝器全部拒绝
  （它的词表里没有 "editor"/"previous folder"/"shares the selected item"）。
- ❌ **延迟比预登记慢了 3–4 倍**：模型 p50 298 ms（预测 90–250），p95 1030 ms
  （预测 ≤450）。原因不是玄学：树从 5 个元素变成 25–196 个元素，前缀长了；
  机器 load ~6；首步还要冷 prefill。**这一格按实测写，不改预测。**
- ❌ **混合没有拿到 7/7，只拿到 5/7**：两格输在同一个结构限制上——
  `finder_share`、`finder_listview` 的模型**在三个 arm 里都一致答 `none`**。
  根因是它的候选字母表只有 51 个 id（`harness/skyfall.py:model_ids`），而 Finder
  窗口的树是 132–196 个元素，且工具栏排在侧栏和内容之后：**"Share" / "list view"
  根本没进它看到的前 51 个候选**。这不是"不懂"，是"没看见"。
  说清楚它意味着什么：混合的上限 = 剪枝器词表 ∪ 模型看见的那 51 个元素，
  要补这一格得给模型做候选窗口（或让它按块打分），而不是调策略顺序。
- ⚠️ **两格必须排除，不硬算**：`te_smallest_button` 的真值 `document actions`
  在 22:58 那次里被剪枝器判成**面积并列**（两个窗口各一个，12×18 = 216 px²），
  之后两次扫描它又不在被裁剪的窗口树里——这一格的数据不干净，按
  `ambiguous` 排除，不计入 7 步分母。
  `finder_file` 命中同一个标签的另一个元素（列表里的文字，与图标相距 390 px），
  按"是不是这个文件"判对，但把 **390 px 一起写出来**，当双胞胎读，不当 0 px 读。
- ⚠️ **`--min-idle 0` 的真实代价，被录到了**：23:58 那次 `te_type` 读回的是
  `skyiv-labhello` / `s'k'yhello`——人还在键盘上，我们的键和他在同一个窗口里的键
  交错。这不是 driver 的 bug，是"在别人的键盘上打字"这件事本身。安静窗口下
  （23:22）同一步读回干净。
- **没测的**：`te_smallest_button`（排除）；模型看见 51 个候选之外的因果反证
  （只从树顺序 + 拒绝概率推断，没做候选窗口的 A/B）；视觉接地这一次一步都没走
  （树里都有答案，不该付 1.29 s）。

**一句话结论**：并集是真的——几何 0.2 ms、0 px，语义 0.3 s、0 px，混合在同一份
脚本上把两边的漏都补上（2/7 + 3/7 的重叠只有 0 格）；但并集的上限被**候选窗口**
卡住（51 个 id / 132 个元素），下一步该修的是那个窗口，不是策略顺序。

---

## 策略前沿：机械真值、候选窗口、执行形态（2026-12-24）

上一节留下的那句话是「要补这一格得给模型做候选窗口，而不是调策略顺序」。
这一节把窗口修掉，并且先把**预测**写下来再跑（预测写于 2026-12-24 02:0x
Asia/Shanghai，本地矩阵跑于 02:1x，真机对照跑在之后；预测一字未改）。

### 一、真值改成机械的（先修尺子）

真值不再是句子，而是 `harness/pins.py` 里的一枚 pin：**role + label + 从窗口根
的树路径 + 矩形**，在建脚本时从活树上取一次，跑的时候对着新树复验。pin 还记住
选出它的那条**机械规则**（"checkbox，从左起第二个"），规则必须仍然指向同一个
节点，否则这一步直接判 `stale` 丢弃，不算失误。

`experiments/policy_steps.py` 是冻结的九步脚本，`results/policy-pins.json` 是
建脚本时的 pin 表：

| 步 | 机械规则 | pin | role:label | 路径 |
| --- | --- | --- | --- | --- |
| `te_focus` | 唯一 editor | 0 | editor:`hello` | (0,0) |
| `te_type` | 唯一 editor | 0 | 同上（label 就是正文，故 pin 忽略 label） | (0,0) |
| `te_second_checkbox` | checkbox 按 x 排序取 1 | — | checkbox:`italic` | (1,0,1) |
| `te_leftmost_checkbox` | checkbox 按 x 排序取 0 | — | checkbox:`bold` | (1,0,0) |
| `te_smallest_button` | **role 恰好是 button**，面积最小且唯一 | — | button:`font size` | (1,5,0) |
| `finder_file` | image:`charlie.txt` | — | image:`charlie.txt` | (0,2,0,0,0,3,0) |
| `finder_back` | button:`back` | — | button:`back` | (1,0,0,0) |
| `finder_share` | button:`Share` | — | button:`Share` | (1,3) |
| `finder_listview` | radio:`list view` | — | radio:`list view` | (1,1,0,1) |

**9/9 通过机械这条线**（预测 6/8，错了，而且错得有意义）：`te_smallest_button`
之所以以前是 ambiguous，是因为句子 "the smallest button" 可以读成"含 menubutton"，
那样最小的是 12×18 的 `document actions`；把 role 钉死成 `button`，最小的是
19×13 的 `font size`，唯一、可复现。**同一句话的两种读法指向两个节点，这就是
标签漂移本身**——上一轮报的 12×18 menubutton 就是那次漂移。两种读法都留在
`harness/tests/test_pins.py` 里（`test_smallest_button_ignores_menubuttons` /
`..._read_the_loose_way_is_a_different_node`），谁也不再靠回忆。

排除规则写进代码而不是写进人脑：面积并列 → 拒绝（`require_unique=True` 时返回
`tie`，不是随便挑一个）；同 role+label 出现孪生且路径消失 → `ambiguous`；规则
不指向 pin → `stale`；树上没有 → `missing`。只有 `path`/`moved`/`shifted` 三种算
可用，其余三步一律**排除**并记在日志里。

### 二、修候选窗口（`harness/candidates.py`）

五种取法，语义各不相同：

| scope | 含义 |
| --- | --- |
| `global` | 整个 app 的树（旧行为），树序，前 51 |
| `focus` | 只取目标窗口，树序，前 51 |
| `visible` | 目标窗口 ∩ 窗口矩形 ∩ 屏幕，树序，前 51 |
| `blocked` | 目标窗口全部元素，每 51 个一块打分，按 `score - score(none)` 边际比较 |
| `narrowed` | 剪枝器打过分的候选排前面，其余按树序 |
| `relevance` | 按指令词与 label 的词袋重合排序（刻意做得很笨，用来证伪） |
| `visible-relevance` | 先裁可见，再按词袋排 |

`blocked` 的跨块比较用的是**边际**而不是 softmax `p`：`p` 在块内归一化，8 个候选
的块天然比 51 个候选的块显得更自信，拿 `p` 比块就是拿两把尺子量。

### 三、预测（跑之前写下）

1. 补窗口的**正解是排序/裁剪，不是多打分**：`visible` 用一次打分拿到结果，
   `blocked` 拿到同样的结果但要付 ~3 倍的打分时间，因此 `blocked` 被支配。
2. `narrowed` 会比 `focus` 好（剪枝器至少能把语义候选往前推）。
3. 混合在 `blocked` 上能到 8/9（只有几何那一步它自己对），模型单独到 6/9。
4. 真机上：`reactive-visible-model` 能落 ≥7/9；`plan-once` 的每任务墙钟比
   `reactive` 省下约 (9−2) 次树读取（≈8 s），但会**在自己的动作改变树之后**
   失手至少一次（点 list view 之后再点别的），因此 `plan-once-replan` 应该把
   那一步救回来、代价是额外一次观测。
5. 通知驱动：AX 通知 < 50 ms 送达，轮询（400 ms 目标）在这台机器上实际周期
   ≥ 900 ms（因为一次 Finder 树读取就要 0.9–1.4 s），因此"400 ms 轮询"是
   名不副实的。

### 四、矩阵实测（快照，未动作）

`results/policy-matrix.json`：60 格，同一批冻结的树与 pin，全部记为
`basis: snapshot`——决策真跑了，什么都没发送。

| scope | 最好落地 | 最好那格 |
| --- | ---: | --- |
| `visible` | **8/9** | `model-first`（剪枝器只在前 4 步后补位） |
| `blocked` | **8/9** | `hybrid` / `model-first` |
| `visible-relevance` | **8/9** | `model-first` |
| `relevance` | 7/9 | `model-first` |
| `global`（旧窗口） | 4/9 | `hybrid` |
| `focus` | 4/9 | `hybrid` |
| `narrowed` | 4/9 | `hybrid` |

读法，对预测逐条：

- ✅ **预测 1 的前半成立**：`visible` 一次打分到 8/9，`blocked` 到 8/9 但每任务
  8899–9156 ms vs 7561 ms（+18%–21%），所以 `blocked` **被 `visible` 支配**。
  机制不是"多打分"，是裁剪：Finder 窗口 77 个节点里只有 48 个中心点在窗口内且
  在屏幕上，51 个 id 的窗口刚好装得下整个窗口，工具栏自然进来了。
- ❌ **预测 2 错了**：`narrowed` 只有 4/9，和 `focus` 一样差。原因可查：剪枝器
  给语义指令打的分数**不是"更可能"**，而只是"词对得上"，把它排前面等于用一把
  不懂语义的尺子重新排一遍，反而把真正的目标挤出了 51 格。**让剪枝器排序是负收益，
  这是这一节最不直观的一条。**
- ⚠️ **预测 3 半成立**：`blocked-hybrid` 8/9、`blocked-model` 6/9，方向对；
  但 8/9 的最好成绩不是混合独有，`model-first` 也能到，且更便宜。
- **唯一的失败格**：`te_smallest_button`，所有 8/9 的格子都输在同一处——剪枝器把
  "smallest button" 解成 `document actions`（menubutton，12×18），而钉死的真值是
  role=button 的 `font size`（19×13）。按**宽松读法**（含 menubutton）复算，同一格
  是 9/9；两种读法都在上面表里，不合并。
- **视觉这一轴**：`vision` 单独 **0/9**，且三次是模型自己拒答（"I cannot see…"）。
  更重要的是一次测量缺陷：TextEdit 的窗口截图只有 156×314 px（`screencapture -l`
  在窗口未被真正置前时给的是缩略图），拿它算 0–1000 网格再到屏幕点，比例是 0.249，
  这一格量的是截图不是模型。`both`（树优先、失败才视觉）在**没有任何一格多落地**
  的前提下每步多付 400 ms–1.4 s，因此"视觉兜底"在这批步骤上是被支配的；但这一条
  要等截图修好重测才敢当结论，下面真机那一节会带修正后的数。

### 五、真机对照（arms 已在代码里冻结，跑之前写下）

`experiments/policy_live.py` 的 `ARMS` 六个臂，在第一次会话之前就写死在文件里：
`reactive-pruner` / `reactive-model-focus`（旧窗口）/ `reactive-model-visible`（窗口修好）/
`reactive-hybrid-blocked` / `plan-once` / `plan-once-replan`。

以上是**跑之前**的全部预测；真机表、通知对照、成本结论见下一节（
`results/policy-frontier.md` 由 `experiments/policy_report.py` 从三个 json 生成）。

---

## 把 Agent S 放到同一张桌子上：同一份脚本、同一棵树、同一帧画面（2026-12-24）

**这一节同样是先写预测，再跑。** 上面每一节都是我们自己的三臂互相比；这一节是把
一个外面的智能体（simular-ai/Agent-S）放到**完全相同的九步脚本**上，用**我们自己的
pin** 当判据，省掉"OSWorld 72.6% vs 我们 X"这种不可比的引用。

### 它是什么（先搞清楚再装）

Apache-2.0，13k star；发的是 Swift 写的 macOS 桌面 app（v0.3.21 dmg，183 MB，Apple
Silicon / macOS 14+，notarized），首次启动要选一个 harness + 模型供应商（Ollama 本地、
OpenRouter 云、Claude Code / Codex 账号、以及 OpenAI 兼容端点）。**app 本身不带模型**，
每条路要么本地 Ollama，要么一把付费 key。headless 那一面是 PyPI 上的 `gui-agents`
库，能直接喂指令 + 截图、拿回一个动作，不需要 GUI 也不需要授权。

两处和任务书不一样，都写在这里：任务书说的 DAG（`Dag`/`Node`/`parse_dag`、
`dag_translator_agent`）在 `gui_agents/s1/core/Manager.py`，那是 **Agent S1**（ICLR
2025）；现在包里的主线是 `AgentS3`，它的类注释原话是 *"Agent that uses no hierarchy
for less inference time"* —— 单层 worker + 每步 reflection，没有 Manager、没有 DAG。
也就是说：**他们把 DAG 规划删掉了**，这是这次对照里最值得记的一条。

### 配置（零成本那一档）

| 项 | 值 |
| --- | --- |
| 库 | `gui-agents` 0.3.2，`pip install -e .`，Python 3.12（它要求 `<3.13`） |
| 规划模型 | `gemini-3.5-flash`，Google AI Studio 免费档 → **$0** |
| 接地模型 | 同一个模型，占的是他们给 UI-TARS 留的槽；坐标按 Gemini 文档的 0–1000 网格解释（`grounding_width/height = 1000`） |
| 开关 | 出厂默认：`enable_reflection=True`、`max_trajectory_length=8` |
| 执行 | **不执行**。他们的 `predict` 已经把点算进 `pyautogui.click(x, y)`，我们只读这个点 |

### 协议（和上面几节的差别）

- **冻结一次世界**：两棵树 + 两张窗口截图（`screencapture -l <id> -o`，去阴影，所以像素
  = 点 × 2 是精确的），同一秒取，四臂都吃这一份输入。
- **不点鼠标**：四臂都只"决定"，落点判据 = 决策点是否落在 pin 的矩形内（`harness/pins.py`）。
  `te_type` 这一步因此只判"落在编辑器里"，读回不在这里测（读回在
  `results/hybrid-live.json` 的 23:22 那次里）。
- 九步全上，一步不删：这次的真值都是机械 selector，没有 `te_smallest_button` 那种
  "两个窗口各一个同尺寸按钮"的含糊（pin 里 `require_unique=True` 已经把它挑成唯一）。
- 四个臂、每个臂跑一次、跑完不重跑。

### 预登记预测

| | Agent S | 剪枝器 | 端侧模型 | 混合 |
| --- | --- | --- | --- | --- |
| 落地（N=9） | **3/9**（语义 3，几何 0） | 2/9 | 2/9 | 4/9 |
| 每步决策延迟 p50 | **40–300 s** | 0.2 ms | 210 ms | 210 ms |
| 每步模型调用 | 3（reflection + generator + grounding） | 0 | 1 | 0.8 |
| 每步 token | ~6.5k | 0 | 0 | 0 |
| 每步成本（免费档 / 挂牌价） | $0 / ~$0.0006 | $0 | $0 | $0 |

失败面也先写下来：

- 他们会**答对语义、答错像素**：规划那句（"Click the Share button …"）大概率点名对的
  控件，但 grounding 槽里是一个通识 VLM，不是点预测模型；1000 网格在 1512 宽的屏上
  一个格 ≈ 1.5 pt，36–40 pt 的工具栏按钮只占 25 个格，落地会差几十到几百 px。
  预测 `finder_share` / `finder_listview` / `finder_back` 三格**全 miss 且误差 > 50 px**。
- `te_second_checkbox` / `te_leftmost_checkbox` / `te_smallest_button` 三格是几何，
  他们的管线里没有任何几何通道（除非 grounding 模型自己会数），预测 **全 miss**。
- 他们会答对的三格：`te_focus`（唯一的编辑器，画面里只有一处）、`te_type`（同上）、
  `finder_file`（charlie.txt 的图标 64×64 pt，是全屏最好认的目标之一）。三格都要求
  grounding 那一帧没把 0–1000 的轴序搞反——**这是我唯一没把握的管线细节**，
  `generate_coords` 只取回答里的前两个整数，Gemini 有时回 `(808,111)`、有时回
  `{"point": [111,807]}`，后者会被当成 (x=111, y=807)。按实测记，不按运气记。

**我们这一侧的对照组**：同一份冻结输入上，本仓的 `ax-focus-*` 三个 cell 已经量过
（`results/policy-frontier.md`）——rules 2/9、model 2/9、hybrid 4/9，p50 0.2 / 209 /
218 ms。本节跑出的三个臂应当**复现这三格**；复现不了，说明我的冻结和他们的冻结不是
同一份输入，那就先别信 Agent S 那一列。

### 实测

（跑完填，一行不改上面的预测。）

### 六、免费 API 模型（文本-only）在同一批 pin 上的实测

`prime-inference/PrimeIntellect/INTELLECT-4-free`，经本地 Magpie（`127.0.0.1:3425`），
零成本、**纯文本**（看不到截图），候选表就是 `visible` 窗口重建出来的
`id role "label"` 行。四格，同一批冻结的树：

| 格 | 落地 | 决策 p50 | 每步 token（in/out） |
| --- | ---: | ---: | --- |
| `ax-visible-model-freeapi` | **9/9** | 1244 ms | 368 / 270 |
| `ax-visible-hybrid-freeapi` | **9/9** | **786 ms** | 368 / 671 |
| `ax-focus-model-freeapi` | 5/9 | 5769 ms | — |
| `ax-blocked-model-freeapi` | 5/9 | 4914 ms | — |

三件事值得写下来：

1. **它比端侧模型多落地一步，而且多的正好是最难那一格**：`te_smallest_button`
   它选 `font size`（输出 927 个推理 token）。端侧模型在这一格永远答 `none`，
   因为它的提示词里没有坐标也没有尺寸；文本模型会**用语义去猜**——"font size"
   听起来就是个小控件。这是一次对的猜测，不是几何能力，一次运行不能当结论。
2. **`blocked` 把它压坏了**（9/9 → 5/9）：分块打分后，每块单独让模型挑，全局
   比较靠的是它自己的边际分数，而它输出的是推理文，边际不可比。换句话说，
   `blocked` 这个窗口策略只对**会打分的**模型成立，对**会说话的**模型是错的窗口。
3. **裁剪对它是决定性的**：`focus`（51 个里塞不下工具栏）5/9，`visible`（48 个）
   9/9。同一个模型、同一批题，只差"给它看哪些元素"。

成本：免费档 $0；把这些 token 按 `$0.10/M in + $0.40/M out` 折算，
`model` 格约 **$0.00014/步**、`hybrid` 格约 **$0.00031/步**（折算，不是账单）。
端侧是 $0/步、209 ms/步；免费 API 是 ~$0.0001/步、786–1244 ms/步。

### 七、执行形态（Simular Box 那条轴）：设计 + 账面

the owner 新加的一轴：Simular Box 的优势不是更准的单步，而是**状态机**——先规划，
然后一口气执行，只在声明的分支点问模型。这一轴在我们的步骤集上怎么落：

- **观测才是主成本，不是决策**。一次 Finder 树读取实测 0.9–1.9 s，端侧决策
  209–300 ms，剪枝器 0.2 ms。一个"每步看一眼"的循环，光看就付了 ~9 × 1.2 s ≈ 11 s；
  而决策总共 ~2 s。
- **状态机把观测从"每步一次"压到"每个 surface 一次"**：同一份九步脚本只有两个
  surface（TextEdit、Finder），规划时 2 次读取，之后每个转移用**属性检查**确认
  （`AXValue`/`AXFocused`/`AXSelected` + 同组兄弟属性，1–5 ms 一次），不是再读一遍树。
- **检查必须和动作分开记**：`harness/policy_live.py` 的每一行同时有 `decision`、
  `act_ms`、`check`（`ok` + `why`）和 `check_ms`。任务成功 = 每步的 check 全过，
  而不是"点对了就算完成"。
- **重规划的触发条件是这个形状唯一的语义**：check 失败 → 那一步重新观测 + 重新决策，
  其它步骤不动。没有 check 的状态机只是一个更快的瞎点循环。

账面（用上面实测的每步观测/决策数，**推导不是实测**）：

| 形态 | 观测 | 决策 | 检查 | 每任务（九步） |
| --- | ---: | ---: | ---: | ---: |
| 反应式 | 9 次 × 1.2 s = 10.8 s | ~1.9 s | ~0.02 s | **~12.7 s** |
| 规划一次 | 2 次 × 1.2 s = 2.4 s | ~1.9 s | ~0.02 s | **~4.3 s** |
| 规划一次 + 重规划 | 2.4 s + 失败数 × 1.2 s | 1.9 s + 失败数 × 0.2 s | 同 | 按失败数线性加 |

这张表是**从实测的每步成本推出来的**，真机臂（`plan-once` / `plan-once-replan`）
跑出来的墙钟才是实测；两者都写进 `results/policy-frontier.md`，标 basis。

## 八、loomhand shuttle on the same nine pins (2026-12-24, snapshot replay)

Source read from `loomhand/shuttle` main (v0.1.73) and `loomhand/cocoonbox` main.
**Live shuttle could not run without permissions**: on macOS the daemon is gated on
Accessibility + Screen Recording granted to `Shuttle.app` (`docs/install.md:30`,
`docs/platforms.md:22`), and nothing was granted (locked console).

What did run is their own runtime, unmodified: `runtime/lib/gui_plan.mts` driven
through the fake desk socket their tests use (`runtime/test/daemon.mts`), replaying the
same frozen trees (`results/policy-trees.json`) and PNGs (`results/snapshots/`) that
our arms and Agent S use. Their four model roles (`decide`, `verify`, `ground`, `ask`,
`docs/config.md`) were served from the Gemini 3.1 Flash-Lite free tier over the
OpenAI-compatible chat wire, because their defaults (typesafe/jev decisions endpoint,
qwen3-vl grounder, claude ask) are paid; this is a substitution and labelled as one.
Target phrase per step is the instruction minus its verb, passed as a `gui_plan` target
(`click` / `check`).

| step | family | loomhand (replay) | basis |
| --- | --- | --- | --- |
| `te_focus` | semantic | miss — `look` timed out at its 5 s cap, text fallback then grounder hit window root | snapshot |
| `te_type` | semantic | landed (textbox `hello`, jev-image 1.00, 4.4 s) | snapshot |
| `te_second_checkbox` | relational | **landed** (checkbox `italic`, jev-image 1.00, 2.3 s) | snapshot |
| `te_leftmost_checkbox` | relational | **landed** (checkbox `bold`, jev-image 1.00, 4.8 s) | snapshot |
| `te_smallest_button` | relational | miss — grounding pointed at window root | snapshot |
| `finder_file` | semantic | miss — click candidate pool excludes `image`; grounding pointed at window root | snapshot |
| `finder_back` | semantic | landed (button `back`, text jev 1.00, 10.3 s) | snapshot |
| `finder_share` | semantic | landed (button `Share`, text jev 1.00, 14.7 s) | snapshot |
| `finder_listview` | semantic | landed (radio `list view`, jev-image 1.00, 5.0 s) | snapshot |
| **total** | | **6/9** | 1 pass, 12 calls, 13,298 in / 1,179 out tokens |

Per step: 1–2 model calls (mean 1.3), 498–3063 tokens, wall clock 2.3–14.7 s (mean 7.3 s,
p50 7.4 s), $0 on the free tier. Two checkbox cells landed structurally right and only
"escalated" because the fake desk does not mutate state (`italic is still off`), so the
target selection is scored, not the post-check.

The three misses are measurement-shaped in part: `te_focus` failed because the
substituted free image call exceeded their runtime's fixed 5 s `look` cap; the two
grounding misses are their grounder (a free general VLM in their Qwen-VL slot)
answering "window root", which their `placed()` refuses as `foreign-hit`. Their tree
resolver itself resolved 6/6 of the candidates that reached it.

What their architecture does: AX tree with roles, names, bounds and states
(`desk.mts`, `wire.md`); candidate resolution on the tree before any model; a
calibrated `decide` model over a list of labelled elements; screenshot `verify` and
crop checks after a grounded click (`gui_plan.mts` `placed`/`grounded`, thresholds
0.9/0.65/0.95); saved flows; 15,000+ lines of desk verbs. What ours does that theirs
doesn't: zero-model geometry pruner, mechanical pins as ground truth, on-device 0-token
decision, and a verifier on the product driver. What theirs does that ours doesn't:
local desktop host over MCP for any coding agent, safety controls, cross-OS (macOS,
Windows, Linux AT-SPI, Android), and a cloud microVM option (cocoonbox).

---

## 扩池：从九步到三十六步，先登记再跑（2026-12-24）

九步太少，任何一格都只是一个样本。这一节把冻结快照上的脚本扩到 **36 步**，
全部从盘上已有的材料读出来，**没有新抓任何窗口、没有屏幕访问**：

- `results/policy-trees.json`（2026-12-23T16:16:33Z 捕获的两棵 AX 树：TextEdit `rich.rtf`
  22 个节点、Finder `Hybrid Folder` 77 个节点）；
- `results/snapshots/*.png`（同一时刻的两张窗口截图）；
- `results/hybrid-live.json`（2026-12-23 真机那次运行留下的读回记录）。

### 一、这 36 步是什么

`experiments/wide_steps.py` 定义步骤，`experiments/policy_wide.py --pins` 用
同一条机械规则（role + label + 轴 + 第几个）对冻结树建 pin，pin 有
**role + label + 树路径 + 矩形**，再在运行时用 `harness.pins.resolve()` 对同一棵树
复验；期望答案就是 pin 本身（`results/policy-wide-pins.json` 的 `expect_answer` 字段），
不是人脑里的记忆。原来的九步保留原 id，是这 36 步的子集（可单独切出来对照）。

| 家族 | 步数 | 怎么来的 |
| --- | ---: | --- |
| semantic | 17 | 标签/角色能被树匹配（含原来的 5 步） |
| relational | 16 | 位置或面积关系：第 2 个/最左/最右/第 3 个/最小/最大（含原来的 3 步） |
| typing | 1 | `te_type`：冻结树里 editor 的 label 是 `hello`，指令输入 `skydive-lab`，读回期望 `helloskydive-lab` 来自 artefact；`results/hybrid-live.json` 里 model arm 的 `seen` 就是 `helloskydive-lab`（同一份指令、同一棵树的真机记录） |
| scroll | 2 | `finder_bluetag` / `finder_orbstack`：目标 rect 的 y 在窗口下沿（y=62+464=526）之下，必须向下滚才看得到 |

**排斥的候选（有歧义就不猜）**：`te_largest_checkbox`（四个 checkbox 面积并列 24×20=480）、
`te_widest_popup`（两个 popup 都是宽 82）、`te_font_size_unqualified`（combo 与 button
都叫 `font size`）、`finder_recents` / `finder_airdrop`（侧栏各有两个同标签行）、
`finder_iconview_unqualified`（list 与 radio 都叫 `icon view`）。

### 二、三臂的协议（跑之前冻结）

- 候选窗口固定为 `visible`（目标窗口 ∩ 窗口矩形 ∩ 屏幕），和 2026-12-24 策略前沿
  选出的窗口相同；两棵树上分别是 22 / 48 个候选，都装得进端侧模型的 51 个 id。
- 三臂看**同一份**候选、**同一组** pin，basis 都是 `snapshot`（只做决策，不发任何动作）。
- **剪枝器**：`harness.prune.rank()`，只接受 `certain`；
- **端侧模型**：Skyfall 的 Gemma 4 E2B `.litertlm`（`harness/skyfall.py`，提示词只有
  `id role "label"`，没有几何）；
- **混合**：剪枝器先判，判不了才把**同一个窗口**交给端侧模型。**不做剪枝器重排**——
  上一节已经测出重排是负收益。
- 两个 scroll 步在 `visible` 下目标不在候选里（任何一臂都看不到它，因为窗口里没有
  滚动动作）；另在完整窗口树 `focus` 上再跑一次作为补充。

### 三、预登记预测（写于运行之前）

按步逐条推出来的，不是事后凑的：

| 臂 | 预测 landed（visible，36 步） | 预测分家族（semantic / relational / typing / scroll） |
| --- | ---: | --- |
| 剪枝器 | **15/36** | 3 / 12 / 0 / 0 |
| 端侧模型 | **18/36** | 17 / 0 / 1 / 0 |
| 混合 | **30/36** | 17 / 12 / 1 / 0 |

逐条理由：

- **剪枝器拿 15**：`te_second_checkbox` `te_leftmost_checkbox` `te_smallest_button`
  `te_rightmost_checkbox` `te_third_checkbox` `te_strikethrough` `te_text_bg_color`
  `finder_search` `finder_leftmost_button` `finder_rightmost_button`
  `finder_second_button` `finder_largest_button` `finder_leftmost_radio`
  `finder_rightmost_radio` `finder_second_radio`。注意 `te_smallest_button` 这次会成立，
  因为 `8f2d10c` 把 role 匹配改成了精确相等，menubutton 不再混进 `button` 池。
- **剪枝器会栽在四个地方，且都可追到代码**：`te_text_color` 的 `text color` 同时是
  `text background color` 的子串（未决）；`te_second_checkbox_right` 会把“从右数第二个”
  当“从左数第二个”（`prune._parse_clause` 对 right 也置 `axis="x"`，不翻方向），
  所以它会答 `italic` 而不是 `align right`——这一步三臂都会错，包括混合；
  `te_smallest_popup` 的 `popup` 不在词表里；`te_second_align_left` 与
  `finder_second_file` 的标签 token 也不会全匹配。
- **端侧模型拿 18**：17 个 semantic 全对 + `te_type`。几何类 16 步全错或答 none
  （它的提示词没有坐标），`te_smallest_popup` 也一样；两个 scroll 步目标不在可见候选里。
- **混合拿 30**：并集，只丢 `te_second_checkbox_right`（剪枝器先答错）、
  `te_second_align_left`、`te_smallest_popup`、`finder_second_file` 和两个 scroll 步。
- **scroll 在完整窗口树（focus）上的补充预测**：剪枝器 0/2（`text` 不在词表），
  端侧模型 2/2（`Blue` 与 `OrbStack` 都落在完整树的 51 个候选内），混合 2/2。

### 四、实测（2026-12-24T04:45:31Z，快照，未动作）

运行命令：

```bash
~/.capy/work/skyfall-eval/venv-litert/bin/python experiments/policy_wide.py --run
python3 experiments/policy_wide.py --report
```

结果文件：`results/policy-wide.json`（逐步行）和 `results/policy-wide.md`（表）。
同一份冻结树、同一份候选窗口（`visible`）、同一组 pin（36/36 自检通过）；
端侧模型 36 次打分，0 次网络调用，0 次动作。

| 臂 | 预测 landed | 实测 landed | 判定 |
| --- | ---: | ---: | --- |
| 剪枝器 | 15/36 | **15/36** | 完全命中（分家族也是 3/12/0/0） |
| 端侧模型 | 18/36 | **19/36** | 差一格，比预测好 |
| 混合 | 30/36 | **31/36** | 差一格，比预测好：同一格被救回 |

分家族（semantic / relational / typing / scroll，n = 17 / 16 / 1 / 2）：

| 臂 | 实测 | 延迟 p50 / p95 | 模型调用 |
| --- | --- | ---: | ---: |
| 剪枝器 | 3 / 12 / 0 / 0 = **15** | 0.2 / 0.2 ms | 0 |
| 端侧模型 | 17 / 1 / 1 / 0 = **19** | 210.2 / 363.0 ms | 36 |
| 混合 | 17 / 13 / 1 / 0 = **31** | 133.8 / 222.0 ms | 20 |

**预测没对在哪**：唯一差的一格是 `te_second_align_left`——“alignment”这个词不在
任何标签里，预测剪枝器会拒绝、端侧模型也答不了；实测模型把它选对了
（checkbox `align center`）。所以模型和混合各多 1 分；其余 35 步的预测方向都对。
唯一答错的一格是 `te_second_checkbox_right`：剪枝器按“从左数第二个”去数，
答了 `italic`，距真值 `align right` **394 px**——这是 `prune.py` 的方向 bug
（`from the right` 只把 `axis` 设成 `"x"`，没翻方向），混合先信了剪枝器，一起错。
另外端侧模型在 `te_rightmost_checkbox` 上答 `align right`（离 `fully justify` 25 px），
模型自己的 0.519 置信度也是全场最低；剪枝器在这一步是对的。
另有 2 步三臂全灭且符合预测：`te_smallest_popup`（`popup` 不在剪枝器词表）和
`finder_second_file`（`image` 不在可点池，模型又没有几何）。

**scroll 的补充探测（完整窗口树 `focus`）——预测没中**：

| 臂 | 预测 | 实测 |
| --- | ---: | ---: |
| 剪枝器 | 0/2 | 0/2 |
| 端侧模型 | 2/2 | **0/2** |
| 混合 | 2/2 | **0/2** |

`Blue` 与 `OrbStack` 确实落在完整树的 51 个候选内，但端侧模型给 `Blue` 答 `none`
（p≈0.67），给 `OrbStack` 答了侧栏里最像的 `Recents`（p≈0.98）——提示词里没有坐标，
“往下滚”这个动作它答不出来。`visible` 协议下这 2 步本来就不可能有候选，所以不算
决策错误，单列。

**原来的九步切片**（同一次运行，`visible`）：剪枝器 3/9、端侧模型 6/9、混合 9/9。
端侧模型的 6/9 与上一节 `ax-visible-model-ondevice` 一致；剪枝器从 2/9 到 3/9 是因为
`8f2d10c` 精确匹配 role 后 `te_smallest_button` 不再把 menubutton 算进 button 池；
混合 9/9 与旧表的 4/9 不同，原因有二：这次的混合不在拒绝后重排（上一节已判定重排为负），
以及同一个 role 修复。

### 五、修正（2026-12-24T04:47:44Z）："from the right" 翻方向

上面 04:45:31Z 那张表里的唯一答错格 `te_second_checkbox_right` 是 `harness/prune.py`
的方向 bug：`_parse_clause` 对"from the right"只设了 `axis="x"`，排序仍按 x 升序，
于是"从右数第二个"被当成"从左数第二个"。修法是给 `Query` 加 `axis_from`，`right` / `bottom`
时排序取负方向（并按此顺手补上 `lowest` / `highest` 两个 y 轴最高级词）。同一份冻结树、
同一组 pin 重跑后：

| 臂 | 修前 landed / wrong / declined | 修后 landed / wrong / declined | p50 ms（前 → 后） | 调用 |
| --- | --- | --- | ---: | ---: |
| 剪枝器 | 15 / 1 / 20 | **16 / 0 / 20** | 0.2 → 0.2 | 0 |
| 端侧模型 | 19 / 1 / 16 | **19 / 1 / 16** | 210.2 → 224.0 | 36 |
| 混合 | 31 / 1 / 4 | **32 / 0 / 4** | 133.8 → 147.2 | 20 |

逐格对比：三臂都只有 `te_second_checkbox_right` 一格变化（剪枝器改答 `align right`，
0.0 px；混合由剪枝器答对），其余 35 步决策不变；端侧模型的 ms 差异是重跑抖动。
原来的九步切片仍是剪枝器 3/9、端侧模型 6/9、混合 9/9。`from the bottom` / `lowest` /
`highest` 的 y 轴镜像与 `rightmost` / `last` 一起加了单测；解析器认不出的方向短语
（如"from the middle"）仍然落到"无标签匹配"并拒绝，不猜。

**这个尺子现在能说话的范围**：36 步仍然只来自两个窗口、一个快照时刻，且全部是决策层
（`snapshot`），没有任何一步真的动作；`te_type` 的 `helloskydive-lab` 读回是 2026-12-23
真机记录里的 artefact，本次没有重放。它足以把“剪枝器只覆盖几何、模型只覆盖语义”的
结论量到 36 步，而不是 9 步。

## 三个剩余缺口（36 步）：预登记（2026-12-24，先登记再改）

`results/policy-wide.md`（`521cba5` 之后）里只剩三处三臂全灭：两个 scroll 步、
`te_smallest_popup`、`finder_second_file`。三处都先在冻结树上诊断，再写下预测，再改代码。

### 诊断（写于改代码之前，全部来自 `results/policy-trees.json`）

1. **scroll（`finder_bluetag` / `finder_orbstack`）**：窗口 frame `(235,62,940,464)`，下沿
   y=526；`Blue` 中心 `(336,898)`、`OrbStack` 中心 `(336,578)`，都在窗口下沿之外（"off-screen
   below"）。`visible` 候选里本来就没有它们（按构造）；`focus` 全树里两者都在 51 个候选内，
   但剪枝器把 "scroll down" 当标签 token（拒绝），端侧模型没有几何、答 `none` / `Recents`。
   可判定的是"点哪个节点 + 它在可见区下方"，真正缺的是动作：roll 滚完要重新读树才知道
   点击坐标。冻结快照里没有滚后的树，所以这一格是**动作缺口，不是决策缺口**，本轮不改
   任何一臂，按 0/2 记录并写明原因。
2. **`te_smallest_popup`**：`popup` 不在 `prune.ROLES` 词表里，被当作标签 token；无角色时
   pool 只取 `ACTIONABLE`（button/checkbox/...），三个 popup 都不在池里 → 拒绝。树上：
   `typeface` 82×22（1804）、`style` 82×22（1804）、`line spacing` 53×22（1166）。
   加 `popup` 角色词后唯一最小是 `line spacing`；两个 rival 只是更宽、不高（高度相同），
   不触发"两种读法"守卫。
3. **`finder_second_file`**：不是候选过滤问题——`visible` 的 48 个候选里三个文件都在
   （`alpha.txt` x=461、`bravo.txt` x=573、`charlie.txt` x=685，同在 y=128）。缺口在词表：
   `file` 不是角色词（落成标签 token 后无匹配），且 `image` 不在 `ACTIONABLE`，所以即便
   无角色关系查询也不会把文件图标放进池。关系本身（"从左数第二个"）已由 `ordinal` +
   `axis_from` 支持。修法：`file` 映射到可打开的 `image` 项（`AXOpen` 动作，侧栏装饰图标
   没有），从左数第二个应为 `bravo.txt`。

### 预登记预测（写于改代码与重跑之前）

| 臂 | landed 改前 | 预测 landed 改后 | 预测 declined | 预测 calls |
| --- | ---: | ---: | ---: | ---: |
| 剪枝器 | 16/36 | **18/36**（+`te_smallest_popup`、+`finder_second_file`） | 18 | 0 |
| 端侧模型 | 19/36 | **19/36**（两步都不改模型提示） | 16 | 36 |
| 混合 | 32/36 | **34/36**（两步都改由剪枝器落地） | 2 | **18**（少 2 次模型调用） |

- 其余 34 步决策不变；wrong 仍为 0（端侧模型那 1 个错格不变）。
- scroll：`visible` 仍 0/2 三臂，`focus` 补充仍 0/2 三臂；本轮不尝试把它算成 landed。
- ms：剪枝器仍 ~0.2 ms；端侧/混合的 p50 只随重跑抖动。
- 回退条件：任一步的拒绝路径变宽（例如无角色、或 tie 时开始猜），即撤销该改动。

### 实测（2026-12-24T06:00:35Z，快照，未动作）

命令：`~/.capy/work/skyfall-eval/venv-litert/bin/python experiments/policy_wide.py --run`，
`python3 experiments/policy_wide.py --report`。同一份冻结树、同一组 pin。

| 臂 | 改前 landed / wrong / declined | 改后 landed / wrong / declined | p50 ms（前 → 后） | calls（前 → 后） |
| --- | --- | --- | ---: | ---: |
| 剪枝器 | 16 / 0 / 20 | **19 / 0 / 17** | 0.2 → 0.2 | 0 → 0 |
| 端侧模型 | 19 / 1 / 16 | **19 / 1 / 16** | 224.0 → 223.3 | 36 → 36 |
| 混合 | 32 / 0 / 4 | **34 / 0 / 2** | 147.2 → **0.4** | 20 → **17** |

逐格变化（每步 its own before/after）：

- 剪枝器：`te_smallest_popup` declined → ✅ `popup:line spacing`（0.2 ms）、
  `finder_second_file` declined → ✅ `image:bravo.txt`（0.2 ms）、
  `te_typeface` declined → ✅ `popup:typeface`（0.2 ms，副产物：`popup` 成为角色词后
  "Open the typeface popup." 不再把 popup 当归标签 token）。其余 33 步决策不变。
- 端侧模型：36 步决策全不变（提示词没动）。
- 混合：`te_smallest_popup` / `finder_second_file` 改由剪枝器落地（各 0.2 ms、0 调用），
  `te_typeface` 也从调用模型变成剪枝器落地（少 1 次调用）。其余 33 步不变。
- scroll：`visible` 三臂仍 0/2，`focus` 补充仍 0/2；本轮没有把 scroll 记成 landed。

**预测核对**：scroll 0/2 命中；两步各自的行为命中；剪枝器 landed 预测 18、实测 19
（多的一格是 `te_typeface`——预登记时没把 "typeface popup" 这句也受益于 `popup` 角色词
算进去）；混合 landed 预测 34 命中，calls 预测 18、实测 17（同一原因）。拒绝路径没有放宽：
`harness/tests` 190 个测试全绿（新增 4 个：最小 popup、tie popup 拒绝、只有 AXOpen 的
文件计入 second file、没有可打开文件时拒绝）。

**为什么 scroll 不改**：冻结树上能算的是关系（节点中心 `(336,898)` / `(336,578)` 都在窗口
下沿 y=526 之下 = "off-screen below"）和"滚完点哪个节点"的意图；但滚完的树不在快照里，
点击坐标要等动作之后重新读，因此这一步是动作缺口，不是决策缺口——按 0/2 记，不造 landed。

## Cheap architecture tests on the 36-step snapshot (2026-12-25)

Two zero-install tests from the survey `jam_01MAMEGX3A813RTW603YBYPC7E`: split the
17 on-device calls into prefill vs candidate scoring (Test 0), then pre-register
deterministic-extension rules for the same 17 steps and rerun the frozen three-arm
sweep (Test 1).

### Test 0 — prefill/decode split (measured, no code semantics changed)

`experiments/policy_split.py --run` times the three phases of `SkyfallModel.decide`
on exactly the 17 steps the hybrid sends to the model: candidate-list prefix prefill
(cached per distinct prefix, cloned), task suffix prefill, and `run_text_scoring`
over the 51+1 candidate ids. Output: `results/policy-split.json`.

| phase | total ms across 17 calls | share |
| --- | ---: | ---: |
| prefix prefill (cold, 4 of 17 prefixes differ) | 942.7 | 22.1% |
| task suffix prefill | 691.8 | 16.2% |
| candidate scoring (`run_text_scoring`, 52 targets) | 2631.7 | **61.6%** |
| clone | 5.4 | 0.1% |

Warm-call median: total 210.2 ms = suffix 38.3 ms (18.2%) + scoring 171.7 ms
(**81.7%**); prefix 0 on a cache hit. **Decode is not under 20%**: the 223 ms is
dominated by per-candidate scoring, so a model that emits an action/element in one
forward pass (a small VLA / action head) has room to move this number. Family 2 is
not closed by the timer split; Test 3 remains admissible.

### Test 1 — pre-registered deterministic-extension rules (written before code)

Diagnosis of the 17 hybrid model calls: 15 landed and 2 scroll steps that the
model correctly declines (target below the visible fold). The 15 odd sentences are
vocabulary/pattern gaps in `harness/prune.py`, not semantics:

| gap | steps | rule |
| --- | --- | --- |
| `editor` and `menubutton` are not roles; static `text` rows are not in the unnamed actionable pool | `te_focus`, `finder_group`, `finder_googledrive`, `finder_path_tmp` | R1 role vocabulary: add `editor`, `menubutton` (before the `menu`→`menu item` alias); add `text` to `ACTIONABLE` |
| filler/light words are treated as label filters; only the first role word is stripped | `finder_file`, `finder_alpha`, `finder_bravo`, `finder_back`, `finder_forward`, `finder_share`, `te_type` | R2 token hygiene: drop `named/called/labeled/labelled`, `goes/go/previous/next/folder`, `selected`, `shows/show/display/displays`, `as`, `files/file`; strip every role word; a `type X into the <role>` sentence drops the payload and resolves on the role |
| inflection differs between instruction and label | `finder_share` (shares/share), `te_second_align_left` (alignment/align), `finder_columnview` (columns/column) | R3 prefix match: label word equals token, or one is a prefix of the other with the shorter >= 4 chars |
| the head clause loses the label word behind a scope phrase | `finder_columnview` (`in columns`) | R4 fallback: when the head tokens are empty or match nothing, retry with all content words |
| a stopword-stripped token leaves two candidates | `te_text_color` (text color vs text background color) | R5 unique exact-phrase tiebreak: if exactly one matching candidate's full label appears as a contiguous phrase in the instruction, pick it; otherwise keep declining |

**Pre-registered prediction (before editing code):**

| arm | landed before | predicted landed | predicted wrong | predicted declined | predicted calls |
| --- | ---: | ---: | ---: | ---: | ---: |
| `pruner` | 19/36 | **34/36** | 0 | 2 (the two scroll steps) | 0 |
| `ondevice` | 19/36 | **19/36** (prompt untouched) | 1 | 16 | 36 |
| `hybrid` | 34/36 | **34/36** | 0 | 2 (scroll) | **2** (down from 17) |

- Gate: 0 wrong answers and model calls fall by k=15; expected Δ landed = +15 pruner, +0 hybrid (already landed those 15 through the model).
- The two scroll steps stay declined at `visible` and 0/2 at `focus`; no rule may resolve them.
- Every existing pruner landing must stay identical (no widened refusal path).
- ms: pruner ~0.2; hybrid p50 ~0.3, p95 ~225 (the two scroll calls still invoke the model).

**Measured (2026-12-24T16:53:04Z, frozen snapshot, nothing sent):**

| arm | landed before → after | wrong | declined before → after | p50 ms before → after | calls before → after |
| --- | --- | ---: | --- | ---: | ---: |
| `pruner` | 19/36 → **34/36** | 0 | 17 → 2 | 0.2 → 0.2 | 0 → 0 |
| `ondevice` | 19/36 → 19/36 | 1 | 16 → 16 | 223.3 → 210.3 | 36 → 36 |
| `hybrid` | 34/36 → 34/36 | 0 | 2 → 2 | 0.4 → 0.2 | 17 → **2** |

Prediction check: landed and wrong matched exactly (`pruner` predicted 34, measured 34;
`hybrid` calls predicted 2, measured 2; the two scroll steps stayed declined at
`visible` and 0/2 at `focus`). The 15 model-answered non-scroll steps are now decided
by the pruner at 0.2 ms. The `hybrid` p95 cell reads 0.4 ms because only 2 of 36 rows
are model calls, so the 95th percentile lands on a pruner row; the two model calls
are 214.8 and 210.5 ms (row max). `harness/tests` 198 tests green (8 new cases for the
extension rules). The on-device prompt was untouched, so its decisions are identical.


### Test 3 — sub-1B VLA swap (pre-registered before download)

Test 0 left decode at 61.6% of the 17 model calls (81.7% of a warm call), so a
model that emits one decision in a single forward pass is not ruled out. Test 1
removed 15 of the 17 hybrid model calls; the on-device arm still spends ~210 ms
per call.

**Protocol (frozen):** swap a 2026 sub-1B GUI VLA onto the `ondevice` arm's
36 steps under the existing 51-letter candidate contract: the same visible-window
candidate list (id + role + label, 51-letter alphabet, `none` allowed), the same
task sentence, the same pins. The model answers one letter (or `none`), greedy.
Prefer **Deixis-0.8B** (Apache-2.0, 0.8B, base Holo3.1-0.8B; Q4_K_M GGUF + mmproj
under llama.cpp is the cheap on-device path; BF16 Holo3.1-0.8B is the fallback).
Decision latency is measured from request to decoded letter.

**Gate (pre-registered):**

- landed >= **19/36** (the current on-device arm's count), **0 wrong**;
- p95 decision latency < **224 ms**;
- 0 tokens / free download only.

If the download is slow on this network or the model will not follow the
51-letter contract, record the exact failure and stop rather than grinding.

**Measured (2026-12-25T01:09Z, frozen snapshot, nothing sent):**

| model | landed | wrong | declined | p50 ms | p95 ms | gate |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `ondevice` (Gemma 4 E2B Skyfall) | 19/36 | 1 | 16 | 210.3 | 359.2 | baseline |
| **Deixis-0.8B** (BF16, 51-letter contract) | **10/36** | **26** | 0 | 458.8 | 562.8 | **FAIL** (needs >=19 landed, 0 wrong, p95 <224 ms) |

Model: `eschatialabs/Deixis-0.8B` BF16 (1.7 GB safetensors, Apache-2.0, base
Holo3.1-0.8B). Download: HF was reachable but flaky (SSL_ERROR_SYSCALL on
roughly half of attempts); the 535 MB Q4_K_M GGUF landed in 60 s, the BF16
safetensors needed retries and took a few minutes. The installed llama.cpp 0.7.0
cannot load the GGUF (`tensor 'blk.0.ssm_beta.weight' not found` — Qwen3.5 linear
attention); the Transformers 5.26.0 path loaded it, with the Qwen3.5 kernels
falling back to reference PyTorch (no flash-linear-attention). The model answers
a letter (often followed by a stray `<think>` block) but chooses the wrong one
26 times: its published contract is screenshot -> JSON click/box/drag/not_found,
so AX-tree candidate letters are out of distribution. Latency alone already
fails the 224 ms gate (p95 563 ms). No code in the harness was changed.

### Test 4 — live reaction harness: synthetic pre-registration (2026-12-25)

Goal (local-skydive bar): a random target-app change (show/hide/move) is detected
and clicked with **p50 reaction <= 300 ms over >= 20 trials**, **zero stale clicks**
when the target is cancelled or moves, and **every action verified by re-reading
the tree**. This pre-registration is written before `experiments/reaction_harness.py`
exists; the first run is the virtual-time synthetic stream, not the desktop.

**World (synthetic, virtual time, seed 20261225).** 36 trials per arm, shuffled:
24 `show` (target appears and stays), 6 `cancel` (appears, hides after a hold),
6 `move` (appears, jumps to a second slot after a hold). Gap between trial starts
uniform 0.8–1.6 s; hold uniform 60–300 ms after the show; move delta (+140, +40) px.
A click is **stale** if any state change (hide or move) happened after the
observation the click was based on and before the click lands. Reaction = click
delivery time minus the show event, scored on the 24 plain-show trials only.

**Clock model (all derived from the measured budget, none measured in this run):**
notify delivery 13 ms (measured earlier), pruner 0.2 ms (measured), on-device model
latency ~ N(210, 90) ms clipped to [120, 420] (matches measured p50 210 / p95 359),
window tree read 8 ms (derived), click delivery 6 ms (derived), poll period 250 ms.

**Arms (identical target query "Target"):**

- **(a) `poll-250`** — turn-based: full read every 250 ms; when the target is
  visible, decide and click from that snapshot (no pre-click re-read); one
  post-click verification read.
- **(b) `notify-pruner`** — change-driven: wait for the AX notification, read,
  `harness.prune.rank` decides, **pre-click re-read** (aborts if gone, adopts the
  current rect if moved), click, post-click re-read.
- **(c) `notify-model`** — same as (b) but the on-device model makes the decision
  (same pre/post re-read).

**Gates (pre-registered):**

- G1: (b) and (c) p50 reaction **<= 300 ms** on their 24 show trials.
- G2: (b) and (c) have **0 stale clicks** across all 36 trials.
- G3: **100%** of clicks in every arm have a post-click re-read that confirms the
  target left the tree.
- G4 (ablation, expected to fail): (c) *without* the pre-click re-read should show
  >= 1 stale click; recorded to show the verify step is what earns G2.
- G5: (b) p50 <= 60 ms; (c) p50 in (200, 300) ms and p95 > 300 ms.

**Predictions:** (a) p50 ~140 ms, 1–3 stale clicks, G1 pass / G2 fail. (b) p50 ~35 ms,
0 stale, G1–G3 pass. (c) p50 ~245 ms, 0 stale with verify, G1–G3 pass but p95 ~390 ms
(so the 300 ms bar is a p50 bar that the model arm only just clears). Latency of the
on-device arm is the one to watch once the measurement is live.

## 采集与变化检测层（Capture layer）——预注册

预注册时间：2026-12-25T05:55Z，在任何真实帧采集之前写定。

协议：Swift helper 用 ScreenCaptureKit `SCStream` 抓主显示器（32 px tile、稀疏 luma 网格、阈值 12、`min_ratio=0`），Python wrapper 解析 JSONL 事件；探测窗口（helper 自己的不抢焦点的 borderless NSWindow）每 N ms 黑/白翻转作为已知屏幕变化，事件时间戳减翻转时间戳 = 反应延迟。屏幕锁 `~/.capy/locks/screen.lock` 内运行；只在 idle 与 4 fps 段计 CPU（进程 CPU 秒 / wall 秒）。

| 量 | 预测（p50） | 预测（p95 / 备注） |
| --- | --- | --- |
| capture（SCStream 回调入口 → 像素基址可读） | ≤ 1.5 ms | ≤ 4 ms |
| tile diff（3024×1964 BGRA，~5890 tiles × 64 采样） | 3–10 ms | ≤ 15 ms |
| 反应延迟（probe 翻转 → 事件发出，60 fps） | 20–45 ms | ≤ 70 ms |
| 事件速率：4 Hz 翻转 | 4 /s（≥ 95% 命中） | 0.25 s 间隔 |
| 事件速率：50 ms 翻转（最大速率） | ≥ 50 /s（受 60 fps 帧率限制） | ≈ 60 /s 上限 |
| CPU：60 fps 静止（idle） | ≤ 25% 单核 | ≤ 35% |
| CPU：4 fps 静止（idle） | ≤ 5% 单核 | ≤ 10% |
| CPU：4 fps + 4 Hz 翻转 | ≤ 8% 单核 | ≤ 15% |

判定：任一项超出预测上界，按实测记录并分析原因（不重跑改口）。"capture/diff" 从每帧日志取 p50/p95；"反应延迟" 只在能唯一配对（翻转后最近事件）的帧上统计。

