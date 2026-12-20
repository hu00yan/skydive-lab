# 原始一手引用索引（Primary References Registry）

> 本文件汇总本仓库全部外部独立原始引用。所有链接均为直接指向官方站点、arXiv 原文、HuggingFace 官方仓库/模型配置、开源代码仓库、IETF RFC 或平台官方文档的一手 URL，已于 **2026-12-15 ～ 2026-12-16** 逐条实网核验可达性（HTTP 200）。严禁将二手媒体转述或未核验摘要作为主证据源。

---

## 一、\`[P1]\` OpenAI 官方一手资料

| ID | 标题 / 来源 | 发布 / 更新日期 | 独立原始链接 | 支撑核心内容 |
| :--- | :--- | :--- | :--- | :--- |
| **\`[P1-1]\`** | OpenAI — *Meet Skydive* | 2026-12-14 | https://openai.com/index/meet-skydive/ | Skydive 发布公告、17×/26× 响应速度、OSWorld 2.1（~2 分钟 vs ~11 分钟，人类 1.6 小时）、连续桌面视频与音频 Token 流、屏上文字/画图叠加层、订阅时长额度、隐私不留存承诺 |
| **\`[P1-2]\`** | OpenAI Deployment Safety Hub — *Addendum to GPT-6 Astra System Card: GPT-6.1 Terra (Appendix 10: Skydive)* | 2026-12-14 | https://deploymentsafety.openai.com/gpt-6-1-terra/skydive | Skydive 专项对齐与可监控性评测、Preparedness 定级（Cyber Critical / Bio High）、Table 14 模型安全对比、Table 15 两级同步安全护栏召回率、13 万 A100 GPU-h 自动红队（4,598 候选攻击）、18 人 400 小时人工红队（Table 16/17） |
| **\`[P1-3]\`** | OpenAI Deployment Safety Hub — *Addendum to GPT-6 Astra System Card: GPT-6.1 Terra* | 2026-10-26（2026-12-14 增补） | https://deploymentsafety.openai.com/gpt-6-1-terra | GPT-6.1 Terra 基座模型安全、幻觉、对齐与 Preparedness 主体系统卡 |
| **\`[P1-4]\`** | OpenAI — *Introducing GPT-6.1 Terra* | 2026-10 | https://openai.com/index/introducing-gpt-6-1-terra/ | GPT-6.1 Terra 定位、Agents' Last Exam / MMMU-Pro / OSWorld 2.1 / Terminal-Bench 4.0（50.3%）表现、标准 API 定价（\`$1/M\` 输入、\`$0.05/M\` 缓存输入、\`$5/M\` 输出） |
| **\`[P1-5]\`** | OpenAI Help Center — *Using Skydive on your Mac* | 2026-12 | https://help.openai.com/en/articles/20001745-using-skydive-on-your-mac | macOS 使用指南、系统权限要求（屏幕录制、辅助功能、麦克风）、地区与订阅可用性、额度共享说明 |
| **\`[P1-6]\`** | OpenAI — *OpenAI acquires Software Applications Incorporated, maker of Sky* | 2025-10-23 | https://openai.com/index/openai-acquires-software-applications-incorporated/ | OpenAI 收购 macOS 自然语言桌面接口 Sky 开发商 Software Applications Incorporated（Ari Weinstein 团队），为 Skydive 团队与 macOS 集成谱系源头 |

---

## 二、\`[P2]\` 学术论文、开源模型与框架、网络标准与平台文档

### 2.1 全双工多模态与流式视频语言模型

| ID | 标题 / 项目 | 独立原始链接 | 支撑核心内容 |
| :--- | :--- | :--- | :--- |
| **\`[P2-1]\`** | Kyutai Labs — *Moshi: a speech-text foundation model for real-time dialogue*（arXiv:2410.00037） | 论文：https://arxiv.org/abs/2410.00037 代码：https://github.com/kyutai-labs/moshi | 并行多流全双工语音架构（Temporal + Depth Transformer）、Inner Monologue、12.5 Hz Mimi 神经音频编解码器 |
| **\`[P2-2]\`** | OpenBMB — *MiniCPM-o 4.5: Towards Real-Time Full-Duplex Omni-Modal Interaction*（arXiv:2604.27393） | 论文：https://arxiv.org/abs/2604.27393 代码：https://github.com/OpenBMB/MiniCPM-V | 端侧 9B 全双工音视频模型、Omni-Flow 时分复用（TDM）时间片流式架构 |
| **\`[P2-3]\`** | Kaichen Zhang et al. — *Aero Realtime: Fully Aligned Input-Output Streams for Low-Latency Streaming Multimodal Generation*（arXiv:2608.08469） | 论文：https://arxiv.org/abs/2608.08469 | 80 ms 共享时间网格、统一自回归输入输出对齐流、显式静默槽位 \`[P]\` 机制 |
| **\`[P2-4]\`** | Haoyang Zhang et al. — *DuplexSLA: A Full-Duplex Spoken Language Model with Synchronized Speech, Language, and Action*（arXiv:2605.20755） | 论文：https://arxiv.org/abs/2605.20755 代码：https://github.com/hyzhang24/DuplexSLA | 160 ms 同步时钟下的 Speech–Language–Action 三通道模型、无外部 VAD 的语义驱动话轮与工具调用 |
| **\`[P2-5]\`** | *Gander: Multimodal Duplex Interaction Agent* | 项目主页：https://omni-interaction-gander.github.io/ | 快慢双系统解耦（高频视听交互前端 + 异步后台推理/工具协同）架构 |
| **\`[P2-6]\`** | Alibaba Qwen Team — *Qwen2.5-Omni Technical Report*（arXiv:2503.20215） | 论文：https://arxiv.org/abs/2503.20215 代码：https://github.com/QwenLM/Qwen2.5-Omni | Thinker–Talker 解耦全模态架构、TMRoPE 音视频时间对齐位置编码 |
| **\`[P2-7]\`** | Alibaba Qwen Team — *Qwen3-Omni Technical Report*（arXiv:2509.17765） | 论文：https://arxiv.org/abs/2509.17765 代码：https://github.com/QwenLM/Qwen3-Omni | 新一代 Thinker–Talker 低延迟全模态实时交互架构 |
| **\`[P2-8]\`** | Joya Chen et al. — *VideoLLM-online: Online Video Large Language Model for Streaming Video*（arXiv:2406.11816） | 论文：https://arxiv.org/abs/2406.11816 | 在线流式视频语言建模范式（LIVE 框架）、流式帧注入与静默响应判定 |
| **\`[P2-9]\`** | Shangzhe Di et al. — *Streaming Video Question-Answering with In-context Video KV-Cache Retrieval (ReKV)*（arXiv:2503.00540） | 论文：https://arxiv.org/abs/2503.00540 | 长时视频流的 KV-Cache 外部化与按需检索机制 |

### 2.2 GUI Agent、视觉定位与评测基准

| ID | 标题 / 项目 | 独立原始链接 | 支撑核心内容 |
| :--- | :--- | :--- | :--- |
| **\`[P2-10]\`** | Microsoft Research — *GUI-Actor: Coordinate-Free Visual Grounding for GUI Agents*（arXiv:2506.03143） | 论文：https://arxiv.org/abs/2506.03143 代码：https://github.com/microsoft/GUI-Actor | 免文本坐标生成的 \` \` 注意力动作头，直接对齐视觉 Patch 特征实现跨分辨率 GUI 定位 |
| **\`[P2-11]\`** | ByteDance Seed — *UI-TARS: Pioneering Automated GUI Interaction with Native Agents*（arXiv:2501.12326） | 论文：https://arxiv.org/abs/2501.12326 代码：https://github.com/bytedance/UI-TARS | 端到端原生视觉 GUI Agent 训练与动作建模基线 |
| **\`[P2-12]\`** | ByteDance Seed — *UI-TARS-2 Technical Report: Advancing GUI Agent with Multi-Turn Reinforcement Learning*（arXiv:2509.02544） | 论文：https://arxiv.org/abs/2509.02544 | 多轮强化学习与混合环境（GUI + 文件系统/终端）原生代理演进 |
| **\`[P2-13]\`** | Tianbao Xie et al. — *OSWorld: Benchmarking Multimodal Agents for Open-Ended Tasks in Real Computer Environments*（arXiv:2404.07972） | 论文：https://arxiv.org/abs/2404.07972 代码：https://github.com/xlang-ai/OSWorld | 真实桌面操作系统开放式多步骤任务评测基准体系 |

### 2.3 推理引擎、投机解码、位置编码与混合线性注意力

| ID | 标题 / 项目 | 独立原始链接 | 支撑核心内容 |
| :--- | :--- | :--- | :--- |
| **\`[P2-14]\`** | vLLM-Omni — *Unified Full-Duplex Framework* | 设计文档：https://docs.vllm.ai/projects/vllm-omni/en/latest/design/fullduplex/ 代码：https://github.com/vllm-project/vllm-omni | 生产级全双工持续会话推理引擎设计（增量输入、可恢复请求、打断取消、多阶段分离部署） |
| **\`[P2-15]\`** | SGLang — *Efficient Execution of Structured Language Model Programs* | 代码：https://github.com/sgl-project/sglang | RadixAttention 前缀 KV-Cache 复用、低延迟结构化输出与投机解码推理框架 |
| **\`[P2-16]\`** | Yaniv Leviathan et al. — *Fast Inference from Transformers via Speculative Decoding*（arXiv:2211.17192） | 论文：https://arxiv.org/abs/2211.17192 | 投机解码基础算法（高度契合规整的行式动作 DSL 与墨水坐标流） |
| **\`[P2-17]\`** | Yuhui Li et al. — *EAGLE-3: Scaling up Inference Acceleration of Large Language Models via Training-Time Test*（arXiv:2503.01840） | 论文：https://arxiv.org/abs/2503.01840 | 高接受率特征级投机解码加速方案 |
| **\`[P2-18]\`** | Jianlin Su et al. — *RoFormer: Enhanced Transformer with Rotary Position Embedding (RoPE)*（arXiv:2104.09864） | 论文：https://arxiv.org/abs/2104.09864 | 旋转位置编码基础原理 |
| **\`[P2-25]\`** | Songlin Yang et al. — *Gated Delta Networks: Improving Mamba2 with Delta Rule*（arXiv:2412.06464） | 论文：https://arxiv.org/abs/2412.06464 内核库：https://github.com/fla-org/flash-linear-attention | Gated DeltaNet 线性注意力机理：常驻固定大小状态矩阵 $S_t$ + 门控遗忘 + Delta 规则选择性覆写，解决长视频流 KV-Cache 线性膨胀痛点 |
| **\`[P2-26]\`** | Fabian Gloeckle et al. — *Better & Faster Large Language Models via Multi-token Prediction*（arXiv:2404.19737） | 论文：https://arxiv.org/abs/2404.19737 | 多 Token 预测（MTP）原理，支撑开源模型原生草稿投机解码加速行式 DSL 输出 |
| **\`[P2-27]\`** | Peng Wang et al. — *Qwen2-VL: Enhancing Vision-Language Model's Perception of the World at Any Resolution*（arXiv:2409.12191） | 论文：https://arxiv.org/abs/2409.12191 | 动态任意分辨率视觉编码与多模态 3D 旋转位置编码（M-RoPE：时间/高/宽三轴分解） |
| **\`[P2-28]\`** | Shuai Bai et al. — *Qwen2.5-VL Technical Report*（arXiv:2502.13923） | 论文：https://arxiv.org/abs/2502.13923 | 绝对时间对齐 M-RoPE、窗口注意力视觉编码器与原生 GUI 定位演进 |

### 2.4 开源多模态实验底座（经官方 \`config.json\` 实测核验）

| ID | 模型系列 | 独立原始链接 | 经官方 \`config.json\` 实证核验的结构对齐特征 |
| :--- | :--- | :--- | :--- |
| **\`[P2-29]\`** | Alibaba Qwen — *Qwen3.5* 开源原生多模态稠密系列（0.8B / 4B / 9B） | 0.8B：https://huggingface.co/Qwen/Qwen3.5-0.8B 4B：https://huggingface.co/Qwen/Qwen3.5-4B 9B：https://huggingface.co/Qwen/Qwen3.5-9B | 以 \`Qwen3.5-4B\` 官方 \`config.json\` 实证：\`patch_size=16\`, \`spatial_merge_size=2\`（精确 **\`32×32 px/token\`**）；32 层中 **24 层 \`linear_attention\` + 8 层 \`full_attention\`**（3:1 间隔）；原生 \`mtp_num_hidden_layers=1\` |
| **\`[P2-30]\`** | Alibaba Qwen — *Qwen4-35B-A3B* 开源稀疏 MoE 多模态系列（BF16 / FP8） | BF16：https://huggingface.co/Qwen/Qwen4-35B-A3B FP8：https://huggingface.co/Qwen/Qwen4-35B-A3B-FP8 | 官方 \`config.json\` 实证：\`patch_size=16\`, \`spatial_merge_size=2\`（精确 **\`32×32 px/token\`**）；40 层中 **30 层 \`linear_attention\` + 10 层 \`full_attention\`**（3:1 间隔）；\`256\` 专家激活 \`8\` 专家（~3B 激活）+ 原生 \`mtp_num_hidden_layers=1\` |

### 2.5 WebRTC、视频封装标准与 Apple 公开框架文档

| ID | 标题 / 标准 / 框架 | 独立原始链接 | 支撑核心内容 |
| :--- | :--- | :--- | :--- |
| **\`[P2-19]\`** | LiveKit — *LiveKitWebRTC XCFramework & Swift SDK* | WebRTC 封装：https://github.com/livekit/webrtc-xcframework Swift SDK：https://github.com/livekit/client-sdk-swift | macOS/iOS 原生 WebRTC 媒体栈封装（\`LKRTCVideoEncoderH264\`、\`LKRTCAudioDevice\`、\`LKRTCCertificate\`） |
| **\`[P2-20]\`** | Chromium / WebRTC — *Official Field Trials Registry (\`field_trials.py\`)* | 源码：https://webrtc.googlesource.com/src/+/refs/heads/main/experiments/field_trials.py | WebRTC 官方实验性调优开关登记表（DTLS 1.3、SCTP-SNAP、ICE-DTLS 合并握手、屏幕共享 BWE 探测与静默填充） |
| **\`[P2-21]\`** | IETF RFC 8825 — *Overview: Real-Time Protocols for Browser-Based Applications* | 规范：https://datatracker.ietf.org/doc/html/rfc8825 | WebRTC 传输栈（ICE/STUN/TURN、DTLS-SRTP、SCTP DataChannel）标准规范 |
| **\`[P2-22]\`** | IETF RFC 6184 — *RTP Payload Format for H.264 Video* | 规范：https://datatracker.ietf.org/doc/html/rfc6184 | H.264 NAL 单元（含 \`NAL type = 6\` SEI 补充增强信息、RBSP 防竞争转义与 RTP 打包规范） |
| **\`[P2-23]\`** | Pion WebRTC (Go) & WebRTC-rs (Rust) | Go：https://github.com/pion/webrtc Rust：https://github.com/webrtc-rs/webrtc | Clean-Room 服务端 WebRTC 边缘网关与 H.264 RTP/SEI 解包实现基础 |
| **\`[P2-24]\`** | Apple Developer Documentation — *macOS Public Media, Graphics & HID Frameworks* | ScreenCaptureKit：https://developer.apple.com/documentation/screencapturekit VideoToolbox：https://developer.apple.com/documentation/videotoolbox CoreAudio：https://developer.apple.com/documentation/coreaudio CGEvent：https://developer.apple.com/documentation/coregraphics/cgevent IOKit：https://developer.apple.com/documentation/iokit Metal：https://developer.apple.com/documentation/metal | 公开 macOS 零拷贝录屏、硬件编解码、无 AEC 直通音频采集、全局键鼠事件拦截/注入、底层 HID 相对移动与 GPU 叠加层渲染文档 |

---

## 三、\`[O1]\` 客户端架构观测说明

本仓库标注 \`[O1]\` 的条目来自对公开分发的 macOS ChatGPT