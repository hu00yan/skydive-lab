# 五套实现横向对比：谁负责"看"、谁负责"点"、谁负责"想"

读的是真实代码与文档（2026-12-20），不是 README 的宣传语。

## 1. 循环形态

| 项目 | 循环 | 快慢分工 |
| --- | --- | --- |
| **NanoSkydive**（核心 ~900 行） | 两层：*decision model* 每次"看一眼"产出命令；*instruction model* 在指令之间检查结果、给下一步 | 决策模型高频、指令模型低频，**默认可以是同一个模型** |
| **Freefall**（~21k 行 Python+Swift） | 屏幕+语音持续流，"快决策模型"处理即时判断，大模型只规划 | 两类模型职责写死在架构里 |
| **MiniSkydive** | 实时流 + 快/深双档（fast 立即执行；planning 校验结果、回看历史屏） | 双档 + 端上 ASR |
| **Steelman open-skydive** | 本地 ASR → 规划 LLM → **Dexter-1 0.8B VLA 执行鼠标** | 动作交给专门的 0.8B 小模型 |
| **nafisfaysal OpenSkydive** | 本地语音 + Apple Vision OCR + 系统原语点击 | 尽量不依赖大模型 |

共同点：**没有一家把"看→想→点"塞进一次大模型调用**。全部是"小步、多次、可中断"。

## 2. 谁产出坐标（这决定精度天花板）

| 做法 | 代表 | 风险 |
| --- | --- | --- |
| 模型直出像素坐标 | NanoSkydive / MiniSkydive / Freefall | 受 ScreenSpot-Pro 上限约束（最强 92.7%，开源 27B 57.6%） |
| 模型直出 0–1000 网格，客户端换算 | NanoSkydive（对 Gemini 系） | 换算错就整体偏移，但可校验 |
| 模型只在小 VLA 头里回归偏移 | Steelman（Dexter-1 0.8B） | 需要专门模型，跨分辨率泛化要测 |
| **确定性候选 + 模型只做选择** | 本仓库 `harness/` | 候选缺失时退化，需要兜底 |

NanoSkydive 的 `parse()` 有两个值得抄的细节：数值越界直接判 `error`（`(x, y) is outside the WxH image`），
以及把 `click the 3rd button` 这种散文判成"不是命令"而不是猜一个坐标。

## 3. 流式执行

NanoSkydive 的 `lines()` 是"文本增量进、整行进、**换行一到就执行**"，和我这边 `dsl.py` 的思路一致。
这决定了首动作延迟 ≈ 首 token 延迟，而不是整段响应时间。

## 4. 语音

MiniSkydive 是唯一把 **SenseVoice-Small int8 端上跑**（约 20 ms 部分结果、零 ASR key）作为默认的；
Freefall 与 Steelman 走系统/云 ASR。端上 ASR 直接消掉了 ASR 的美元成本与隐私问题。

## 5. 平台

| 项目 | macOS | Windows | Linux | 手机 |
| --- | --- | --- | --- | --- |
| Freefall | ✓ | preview | preview | — |
| MiniSkydive | ✓ | preview | — | **Android** |
| Valen-Team open-skydive | ✓ | ✓ | ✓ | — |
| NanoSkydive | ✓ | — | ✓ | 机器人（MuJoCo） |
| Steelman | ✓ | — | — | — |

## 6. 结论：如果要在这个方向继续做开发

1. **底座抄 Freefall 的工程分层**（媒体/权限/平台壳），它把 macOS 的坑都趟过一遍，MIT 许可，社区最大。
2. **协议抄 NanoSkydive 的解析纪律**（别名、越界校验、散文拒收、网格换算），它的 `parse()` 是被
   "模型乱吐格式"训练出来的。
3. **语音抄 MiniSkydive**：SenseVoice-Small 端上，省掉 ASR 成本和延迟。
4. **定位纪律用本仓库 harness 的 `guarded_click_from_model`**：模型只在确定性候选里选，
   坐标必须落在已发现的 bbox 内——这是把 ScreenSpot-Pro 那 57.6%–92.7% 的不确定性挡在点击之前。
5. **别自己写 VLA**（Steelman 那条路）除非你要做的是"动作质量"本身；它需要单独训练/部署一个模型。

一句话：**这个赛道 2026 年底已经收敛成"工程壳 + 便宜定位 + 前沿规划"三段式，差别只在每段用谁。**
