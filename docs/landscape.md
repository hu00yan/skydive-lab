# 同类方案地图：Skydive 复刻生态（2026-12-20）

> 星数为搜索快照，只用来判断活跃度。结论来自三类证据：仓库自述、我读过的源码结构、
> 以及 `results/frame-accuracy.md` 里 27 次真实调用。

## 1. 三家真正"能装"的开源复刻

| 项目 | 平台 | 架构取向 | 关键数字 |
| --- | --- | --- | --- |
| [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) ≈34k | macOS；Windows/Linux preview | 屏幕+语音持续流，**快决策模型**处理即时判断、大模型只做规划；任意模型（OpenAI/Anthropic/Gemini/OpenRouter/本地） | 约 21k 行 Python + Swift；v0.3.0（12-17） |
| [Steelman-Labs/open-skydive](https://github.com/Steelman-Labs/open-skydive) ≈188 | macOS | 本地 ASR → 规划 LLM → **Dexter-1 0.8B VLA 执行鼠标** | 小动作模型专管"手"，LLM 专管"脑" |
| [nafisfaysal/OpenSkydive](https://github.com/nafisfaysal/OpenSkydive) ≈177 | macOS | 本地 ASR + Apple Vision OCR，系统原语点击，免费起步 | 从文字确认到改动完成中位 **88 ms** |
| [TianyuCodings/NanoSkydive](https://github.com/TianyuCodings/NanoSkydive) ≈158 | macOS/Linux | 极简：两个现成视觉模型 + 一个循环 | 核心约 900 行 |
| [MiG-NJU/MiniSkydive](https://github.com/MiG-NJU/MiniSkydive) | macOS/Windows/Android + MCP | 实时流 + 快/深双档 + 端上 SenseVoice-Small ASR | 唯一把 Android 手机算进来的 |
| [Valen-Team/open-skydive](https://github.com/Valen-Team/open-skydive) ≈427 | macOS/Win/Linux | 桌面端发行版路线 | 有 release 渠道 |
| [LambdaHumanoid/Awesome-skydive-robotics](https://github.com/LambdaHumanoid/Awesome-skydive-robotics) ≈214 | — | 把 Skydive 思路搬到机器人/具身 | 清单类 |

上游事实与逆向拆解仍然看 [leezhuuuuu/Skydive-Research](https://github.com/leezhuuuuu/Skydive-Research)（本仓库 `research/` 有镜像）。

## 2. 三种技术路线，差别不在框架而在"谁来点"

| 路线 | 谁输出坐标 | 实测中位误差 | 代价 |
| --- | --- | --- | --- |
| A 通用多模态直接吐坐标 | 旧代（Qwen3-VL 8B/30B）：183–397 px；**当代便宜档（deepseek-v4.1-flash）：1.4 px @2048 token** | 看代际，不能一概而论 | 便宜、好接；关系型任务（比大小/数第几个）会崩到 600 px 级 |
| B GUI 专用模型 / 小动作模型 | UI-TARS 7B、Dexter-1 0.8B VLA | **4–19 px** | 要专门模型；VLA 还要单独部署 |
| C 系统原语 + OCR/无障碍树 | 不靠模型定位，模型只出意图 | 取决于 OS（OCR 命中即精确） | 平台适配重，但延迟最低（88 ms 级） |

这三个不是"选一个"，成熟的实现是 **C 兜底 + B 精修 + A 只做语义理解**：先用无障碍/OCR 拿可点元素，
拿不到才让 GUI 模型看图定位；通用大模型只负责"下一步干什么"。

## 3. 框架层（只解决语音编排，不解决桌面动作）

pipecat ≈18k / livekit/agents ≈16k / TEN Framework / qwen-audio-agent ≈3k / openai-realtime-agents ≈7k。
它们能给你 STT→LLM→TTS 的流水线、打断、指标；**采集、缩放、动作执行、回执确认一个都不给**，
那正好是 Skydive 那 85% 的工程量。

## 4. 清单类（找同类实现时先看）

- [whobot-ai/awesome-voice-agents](https://github.com/whobot-ai/awesome-voice-agents)：语音 agent 全景，带中文注释。
- [lg-li/awesome-streaming-agents](https://github.com/lg-li/awesome-streaming-agents)：流式多模态/主动交互/低延迟服务论文清单。
- [multimodal-realtime-agents/code](https://github.com/multimodal-realtime-agents/code)：《Building Live Voice Agents》配套代码，同一需求多框架实现对照。

## 5. 本仓库的实测结论（详见 results/）

- 旧代通用模型（Qwen3-VL 8B/30B）：371 → 183 → 191 px，加分辨率白加。
- 当代便宜主力（deepseek-v4.1-flash，$0.03/M）：13 px @768 → **1.4 px @2048**，分辨率真的有用。
- GUI 专用 7B（UI-TARS）：9 px @256、**4 px @768**、19 px @2048，小图反而最划算。
- omni/实时向（qwen3.8-omni-flash）：187 px、TTFT 2.7 s，最差组合——实时模型不是用来点准的。
- 组合实验：纯文本路由器 3 题判错 1 题（恰好是唯一难的那道），且便宜模型在"选较小的按钮"上崩到 628 px。
  结论：路由必须由**看图**的快模型做，或靠"动作校验失败再升级"，文本分类器路由等于没路由。
- 重复实验（`results/stability.md`，每格 3 次）：deepseek-v4.1-flash 单目标 0–2 px 稳定，
  但两个按钮选小的连错三次（818 px）；mistral-5-nano 同样 807 px 连错；UI-TARS 四场景 11/11 命中。
  **能确定性地选出目标（OCR / AX 树 / 代码）就别让模型选。**
