# 03. 全双工多模态 Transformer 技术全景与范式横评（2026）

> 本篇基于 **\`[P2]\` 公开学术论文与开源仓库一手源**，将 OpenAI Skydive 放回 2026 年全双工多模态大模型的演进坐标系中，横评五大主流底层 Transformer 范式，剖析从“视听聊天”迈向“高频桌面 Action”的三大硬瓶颈，并论证为何 **3:1 混合线性注意力（Gated DeltaNet + Full Attention）** 是开源复刻连续视频流最具潜力的底座突破口。

---

## 1. 成熟度版图：全双工多模态交互的四级梯队

截至 2026 年底，全双工（Full-Duplex）在纯语音与“音视频对话 + 离散 API 调用”上已经进入拼工程与成本的成熟期，但在“高清桌面连续视频流 + 高频 OS 键鼠闭环”赛道，Skydive 仍是首个正式消费级产品：

| 赛道梯队 | 输入 / 输出模态 | 代表模型与开源框架 | 成熟度与核心特征 |
| :--- | :--- | :--- | :--- |
| **1. 纯语音全双工** | 双向音频流 | **Moshi** [[P2-1]](../REFERENCES.md#p2-1) | 高度成熟。固定时钟并行多流解码、随时插话（Barge-in）与语气附和已实现百毫秒级落地 |
| **2. 音视频对话 + 离散 Tool Call** | 连续视频流 + 音频流 → 语音/文本 + 异步工具调用 | **MiniCPM-o 4.5** [[P2-2]](../REFERENCES.md#p2-2)、**Aero Realtime** [[P2-3]](../REFERENCES.md#p2-3)、**DuplexSLA** [[P2-4]](../REFERENCES.md#p2-4)、**Gander** [[P2-5]](../REFERENCES.md#p2-5)、**Qwen2.5 / Qwen3-Omni** [[P2-6]](../REFERENCES.md#p2-6)[[P2-7]](../REFERENCES.md#p2-7) | 快速普及。主流采用 TDM 时间片、80–160 ms 对齐网格或 Thinker–Talker / 快慢解耦 |
| **3. 高清桌面视频 + 音频 + 高频 OS Action** | 连续桌面视频 + 单向音频 → 高频键鼠流 + 屏幕叠加层 | **OpenAI Skydive** [[P1-1]](../REFERENCES.md#p1-1) | 首个商业化标杆。放弃截屏轮询与 AX 树，以 \`768 / 2,048\` 双档 \`32×32\` 视觉预算 + 活 KV-Cache 帧注入驱动实时视觉伺服 |
| **4. 专用 GUI 定位、混合线性注意力与全双工引擎** | 注意力动作头 / 混合状态缓存 / 全双工服务引擎 | **GUI-Actor** [[P2-10]](../REFERENCES.md#p2-10)、**UI-TARS / UI-TARS-2** [[P2-11]](../REFERENCES.md#p2-11)[[P2-12]](../REFERENCES.md#p2-12)、**Qwen3.5 / Qwen4** [[P2-29]](../REFERENCES.md#p2-29)[[P2-30]](../REFERENCES.md#p2-30)、**vLLM-Omni** [[P2-14]](../REFERENCES.md#p2-14)、**SGLang** [[P2-15]](../REFERENCES.md#p2-15) | 为开源社区提供复刻积木：免坐标指针头、3:1 Gated DeltaNet 混合缓存、原生 MTP 与持久全双工推理基础设施 |

---

## 2. 五大底层全双工 Transformer 架构范式横评

| 架构范式 | 代表工作 | 时间粒度 | 核心机制 | 优势 | 迁移至高频 GUI Agent 的局限 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **A. 并行多流架构** (Parallel Multi-Stream) | **Moshi** [[P2-1]](../REFERENCES.md#p2-1) | \`80 ms\` (12.5 Hz) | Temporal Transformer 沿时间轴建模，Depth Transformer 建模单帧多码本通道 + Inner Monologue | 原生语音插话与重叠说话最自然，零外部 VAD | 强依赖固定帧率同步，难复用成熟 VLM 权重；单步融合向量极难保留桌面 \`10 px\` 空间定位 |
| **B. 时分复用交错流** (TDM / Chunked Interleaving) | **MiniCPM-o 4.5** [[P2-2]](../REFERENCES.md#p2-2)、**VideoLLM-online** [[P2-8]](../REFERENCES.md#p2-8) | \`200 – 1000 ms\` | 保持标准因果 Transformer 不变，按周期性时间片交错拼接输入与输出 Token，靠控制位决定是否输出 | 100% 复用开源 VLM 权重与 KV-Cache 生态，天然保留 2D 视觉空间 Patch | 原始 \`1000 ms\` 时间片过粗；交错序列长程膨胀快 |
| **C. 细粒度对齐流与独立动作通道** (Aligned Grid & SLA) | **Aero Realtime** [[P2-3]](../REFERENCES.md#p2-3)、**DuplexSLA** [[P2-4]](../REFERENCES.md#p2-4) | \`80 ms\` (Aero) \`160 ms\` (SLA) | 共享细粒度时间网格，单自回归目标每槽预测词元或静默位 \`[P]\`（Aero）；或同步时钟联合生成语音流与文本 Action 通道（DuplexSLA） | 无需微回合轮询，原生学习响应时机（Timing）与无打断工具调用 | 现有开源形态主要针对低清视听对话与离散 API 调用，尚未专项优化高清密集 GUI 定位 |
| **D. 认知—表达 / 快慢双系统解耦** (Thinker–Talker / Fast–Slow) | **Qwen2.5/3-Omni** [[P2-6]](../REFERENCES.md#p2-6)[[P2-7]](../REFERENCES.md#p2-7)、**Gander** [[P2-5]](../REFERENCES.md#p2-5) | 异步解耦 | Thinker 管理解决策，轻量 Talker 实时合成语音；或高频前端“小脑”处理即时交互，异步后台“大脑”处理长程规划 | 兼顾大模型智商与百毫秒级首字响应 | 跨模块状态同步与打断回滚协议复杂；前端强压缩画面会丢失细小 GUI 文字 |
| **E. 活 KV-Cache 轮询帧注入 + 行式 DSL** (Append-Only Frame-Injected KV) | **OpenAI Skydive** \`[P1-1][O1]\` | 动态注入边界 | 环形缓冲接 30 fps 流，引擎仅在注入边界对最新帧跑 ViT（常规 \`≤ 768\` / \`inspect ≤ 2,048\` tokens）原地注入 512K 活缓存；输出紧凑行式 DSL + 流式解析 | 兼顾整屏可读性、亚秒级动作响应与纯自回归文本大模型统一性，且高度契合投机解码 | 纯 Attention 架构下持续视觉流 KV-Cache 依然昂贵；需服务端定制活缓存注入引擎与主动 Compaction |

---

## 3. 从「视听聊天」迈向「高频桌面 Action」的三大结构瓶颈

### 3.1 分辨率 × 持续注入 vs. 显存与 KV-Cache 膨胀

以标准 32 层纯 Full-Attention Transformer（8 KV Heads、Head Dim 128、BF16 KV Cache）做理论显存估算（不含模型权重与输出）：

| 持续视觉流配置 | 每秒输入视觉 Token | 持续 10 分钟累计 Token | 仅 KV-Cache 理论显存 |
| :--- | :--- | :--- | :--- |
| 轻量对话级：4 FPS × 64 tokens/帧（+ 12.5 音频位） | ~268.5 tok/s | ~161,100 | **~19.7 GiB**（32K 窗口 2 分钟填满） |
| Skydive 巡航级：2 FPS × 768 tokens/帧 | ~1,536 tok/s | ~921,600 | **~112 GiB**（超单卡显存，必须依赖抽帧与 Compaction） |
| 高清直喂级：4 FPS × 2,048 tokens/帧 | ~8,192 tok/s | ~4,915,200 | **>600 GiB**（无压缩机制完全不可持续） |

**底层因果约束 \`[I1]\`**：标准单向因果 Transformer **不能就地修改或覆写历史 KV-Cache 中间的旧视频帧**（会破坏后续所有时间步的 Attention 依赖）。目前业界与学界演化出四条破局路径：
1. **双档预算 + 注入边界按需编码 + 服务端滚动 Compaction（Skydive 路线 \`[O1]\`）**：常态压在 \`≤ 768\` tokens、按需 \`inspect\` 拉 \`≤ 2,048\` tokens，超窗口主动切 \`window_index\` 靠 VFS 恢复；
2. **外部化空间视觉记忆 + Cross-Attention（研究路线 \`[I1]\`）**：把追加式时序 KV-Cache 与可覆盖的外部高清 Spatial Visual Memory 分离，让 Action Head（如 **GUI-Actor** [[P2-10]](../REFERENCES.md#p2-10)）通过 Cross-Attention 直读最新高清画面；
3. **流式 KV-Cache 外存检索（ReKV 路线 [[P2-9]](../REFERENCES.md#p2-9)）**：短期保留完整高清帧 KV，中期池化或外存按需检索；
4. **混合线性注意力架构（Gated DeltaNet + Full Attention，开源新破局 \`[I1]\`）**：见下文第 4 节。

### 3.2 动作表示的时空精度与解码速度权衡
- **紧凑行式 DSL × 投机解码（Skydive 实证路线 \`[O1]\`[[P2-16]](../REFERENCES.md#p2-16)[[P2-26]](../REFERENCES.md#p2-26)）**：不改模型输出头，靠极简语法 + 高命中率投机解码（如原生 MTP 或 EAGLE-3 [[P2-17]](../REFERENCES.md#p2-17)）+ 流式解析器，把动作生成与执行重叠；
- **免坐标注意力动作头（GUI-Actor 路线 [[P2-10]](../REFERENCES.md#p2-10)）**：将动作拆解为
 $$P(a_t \mid h_t) = P(k_t \mid h_t)\, P(r_t \mid h_t, k_t)\, P(\delta_t \mid h_t, k_t, r_t)$$
 由 \` \` Token 对视觉 Patch 做注意力选区 $r_t$ 并回归局部偏移 $\delta_t$，\`TYPE\` 等变长内容仍由 Language Head 自回归生成。对中小参数开源模型在跨分辨率定位泛化上优势显著。

### 3.3 动作不可逆与同步风控延迟矛盾
语音说错可随时打断重说，但高频桌面操作一秒可触发多次不可逆点击，要求安全审核必须与生成流同步执行（如 Skydive 的两级同步安全栈 + 本地 \`ClickPacing\` [[P1-2]](../REFERENCES.md#p1-2)）。

---

## 4. 新架构破局点：为什么「3:1 Gated DeltaNet 混合架构」天然契合连续桌面视频流？\`[I1]\`

2025–2026 年，以 **Gated DeltaNet** [[P2-25]](../REFERENCES.md#p2-25) 为代表的门控线性注意力混合架构（如实证核验的开源多模态模型 **Qwen3.5** [[P2-29]](../REFERENCES.md#p2-29) 与 **Qwen4-35B-A3B** [[P2-30]](../REFERENCES.md#p2-30)）在底层结构上直击了纯 Attention 架构做连续桌面视频流的最大痛点：

1. **75% 线性注意力层将长视频显存压成 $O(1)$ 常数**：在 \`3:1\` 混合架构（每 3 层 \`linear_attention\` 接 1 层 \`full_attention\`）中，75% 的网络层**不存储随帧数线性增长的 KV-Cache**，仅维护固定大小的循环状态矩阵 $S_t$，使得持续注入数十上百帧桌面画面时的显存膨胀速率直降为纯 Attention 模型的 **1/4**。
2. **Delta Rule 天然支持“用新帧覆写过时画面”**：相比经典线性注意力只能不断累加导致状态拥挤，Gated DeltaNet 结合了**门控遗忘**与 **Delta 精准覆写规则** [[P2-25]](../REFERENCES.md#p2-25)——当窗口切换或菜单刷新时，新视觉特征在数学上具备选择性抹除旧界面残余状态的能力；同时保留的 25% Full Attention 层则继续提供精确的跨帧 2D 空间回溯与长程检索。
3. **视觉步长与投机解码的双重对齐**：经官方 \`config.json\` 核验，\`Qwen3.5\` 与 \`Qwen4-35B-A3B\` 均采用 \`patch_size = 16\` + \`spatial_merge_size = 2\`（正好是精确 **\`32×32 px/token\`**）并内置原生 **\`mtp_num_hidden_layers = 1\`**（Multi-Token Prediction [[P2-26]](../REFERENCES.md#p2-26)），使其成为验证 Skydive 活缓存帧注入、双档视觉缩放与行式 DSL 加速机制的理想开源实验平台（具体实验设计见 [docs/05-experiments/open-vlm-reproduction-plan.md](../05-experiments/open-vlm-reproduction-plan.md)）。

---

## 5. 生产级全双工推理基础设施

搭建可投入实用的全双工多模态代理，无法依赖离线回合制的 \`model.generate()\`：
- **vLLM-Omni Unified Full-Duplex Framework** [[P2-14]](../REFERENCES.md#p2-14)：原生提供持久全双工会话管理、增量输入注入、可恢复请求、Barge-in 打断取消与多阶段跨卡部署能力；
- **SGLang** [[P2-15]](../REFERENCES.md#p2-15)：提供 RadixAttention 树状前缀缓存复用与 EAGLE-3 / MTP 低延迟投机解码支撑，非常适合 Tier 2 自托管高速 GUI 动作后端。
