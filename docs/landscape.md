# 同类方案地图（实时语音 / 实时 Computer Use）

> 维护于 2026-12-20。星数取搜索快照，仅用于判断活跃度，不当作质量证明。

这份文档回答一个问题：**哪些现成东西能直接拿，哪些必须自己写。**
判断维度只看四个：传输是不是 WebRTC 级、要不要全双工模型、有没有内建「动作执行」、
能不能跨桌面与移动端。

## 1. 代码框架

| 项目 | 传输 / 形态 | 全双工 | 动作执行 | 适合的角色 |
| --- | --- | --- | --- | --- |
| [pipecat](https://github.com/pipecat-ai/pipecat) ≈18k | WebRTC / WebSocket / 电话 SIP，Python 编排 | 否（级联流水线为主） | 无，工具调用自己接 | **最像本文路线 B 的现成骨架**：STT→LLM→TTS 编排、打断、指标埋点都在 |
| [livekit/agents](https://github.com/livekit/agents) ≈16k | WebRTC（LiveKit 云或自建） | 否 | 无 | 要弱网、多端、NAT 穿透时的传输层首选；Skydive 自己就复用了 LiveKitWebRTC |
| [TEN Framework](https://github.com/TEN-framework/ten-framework) | WebRTC，C++/Go/TS 混合 | 部分（支持音视频双工扩展） | 无 | 需要原生多端一致性与音视频轨时 |
| [QwenAudio/qwen-audio-agent](https://github.com/QwenAudio/qwen-audio-agent) ≈3k | 自带语音前端 + 多家 realtime 后端 | 是（走各家 realtime API） | 无 | 想快速验证「全双工接进来什么效果」，成本见路线 A |
| [openai/openai-realtime-agents](https://github.com/openai/openai-realtime-agents) ≈7k | WebRTC + Realtime API | 是 | 无 | 只是 agentic 模式示例（handoff / 工具），不是产品骨架 |

## 2. 模型层

| 类别 | 代表 | 对你的意义 |
| --- | --- | --- |
| 全双工语音 | Moshi、MiniCPM-o 4.5、Qwen-Omni 系列 | 买到「插话」和「语气」，买不到「每步 300 ms」。桌面动作仍要外挂 |
| GUI 专用 VLM | UI-TARS / UI-TARS-2、Qwen3.5-VL、GUI-Actor 头 | 点击定位精度显著好于通用 VLM，是路线 C 的主力 |
| 通用多模态 | 各家 $1/M 档小模型 | 路线 B 起步够用，配合 tile 预算把图压到 600–768 token |
| 专用流式引擎 | vLLM-Omni、SGLang（RadixAttention + MTP/EAGLE-3） | 自托管时的延迟下限由它决定 |

## 3. 清单类仓库（找同类实现时先看这里）

- [whobot-ai/awesome-voice-agents](https://github.com/whobot-ai/awesome-voice-agents) — 语音 agent 全景：框架、VAD、话轮检测、STT、TTS、端到端语音模型，带官方链接与中文注释。
- [lg-li/awesome-streaming-agents](https://github.com/lg-li/awesome-streaming-agents) — **流式**智能体论文清单，按「流式多模态模型 / 主动交互 / 流式 VLA / 低延迟服务」分类，做全双工选型时比框架清单更有用。
- [multimodal-realtime-agents/code](https://github.com/multimodal-realtime-agents/code) — 《Building Live Voice Agents》配套代码，同一需求在多个框架下的实现对照，适合横向比工程量。

## 4. 结论映射

- 想要**立刻能跑**的语音编排：pipecat 或 livekit/agents，别自己写 VAD 与打断。
- 想要**桌面体感**：上面没有一个替你做，采集、缩放、动作执行、回执确认都得自己写——这正好是 Skydive 那 85% 的工程量。
- 想要**降本**：把视觉帧从「持续流」改成「变更驱动」，与本仓库 `agentpipeline/` 的做法一致。
- 想要**插话**：全双工模型或本地 VAD 二选一；后者便宜两个数量级，代价是语义打断要自己判。

## 5. 本机网络备注（2026-12-20）

TUN 模式 VPN 客户端接管默认路由后，若代理节点失效，所有被代理的域名会在 TLS 阶段失败
（`SSL: UNEXPECTED_EOF`），而直连规则内的域名正常。`tools/direct_egress.py` 提供了绕过
tun 的本地代理：绑定物理网卡 + 独立 DNS 解析真实 IP。

    python3 tools/direct_egress.py --port 8899 --iface en0 --dns 223.5.5.5 &
    export HTTPS_PROXY=http://127.0.0.1:8899

实测：同域名、同时刻，走 tun 失败，走该代理 200。
