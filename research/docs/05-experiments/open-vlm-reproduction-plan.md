# 05-2. 基于开源多模态底座（Qwen3.5 / Qwen4）的 Skydive 机制复现实验方案

> 本篇面向希望在**真实预训练开源多模态大模型**上验证 Skydive 核心推理与控制机制的研究者，系统论证为何 **Qwen3.5（0.8B / 4B / 9B）** 与 **Qwen4-35B-A3B** 在底层结构上与 Skydive 高度同源，并设计 **4 套互不混淆、由浅入深的递进复现实验**。

---

## 1. 为什么 Qwen3.5 / Qwen4 是复现 Skydive 机制的理想开源底座？

经直接核验 HuggingFace 官方仓库 \`config.json\` [[P2-29]](../REFERENCES.md#p2-29)[[P2-30]](../REFERENCES.md#p2-30)，Qwen3.5 稠密系列与 Qwen4-35B-A3B MoE 系列在三个关键底层维度上与 Skydive 实现了结构级对齐（同时需正视一处模态缺口）：

| 对比维度 | Skydive 实证特征 \`[O1]\` | \`Qwen3.5-4B\` 官方 \`config.json\` [[P2-29]](../REFERENCES.md#p2-29) | \`Qwen4-35B-A3B\` 官方 \`config.json\` [[P2-30]](../REFERENCES.md#p2-30) | 对复现实验的直接意义 |
| :--- | :--- | :--- | :--- | :--- |
| **视觉空间步长** | **\`32 × 32 px/token\`** | \`patch_size=16\`, \`spatial_merge_size=2\` → **\`32×32\`** | \`patch_size=16\`, \`spatial_merge_size=2\` → **\`32×32\`** | [TileBudgetScaler](../04-clean-room-replication/reference-algorithms.md#1-通用双档视觉网格缩放器swift) 的 \`768 / 2,048\` 预算缩放器可**零改动直接复用** |
| **长视频流缓存架构** | 512K 持久活 KV-Cache（纯 Attention 成本极高） | 32 层 = **24 层 \`linear_attention\` + 8 层 \`full_attention\`**（\`3:1\` Gated DeltaNet [[P2-25]](../REFERENCES.md#p2-25)） | 40 层 = **30 层 \`linear_attention\` + 10 层 \`full_attention\`**（\`3:1\` Gated DeltaNet） | 75% 层仅维护固定大小循环状态 $S_t$ 且支持 Delta 规则覆写旧界面，长帧流显存直降约 75% |
| **低延迟输出加速** | 极简行式 DSL + 投机解码 | 原生 \`mtp_num_hidden_layers = 1\` [[P2-26]](../REFERENCES.md#p2-26) | \`256\` 专家激活 \`8\`（~3B 激活）+ 原生 \`mtp_num_hidden_layers = 1\` | 天然验证“行式 DSL + MTP 投机解码”能否把单步延迟压进百毫秒级 |
| **音频模态缺口** | 原生单向上行音频 Token 流 | 仅原生支持 Text + Image + Video | 仅原生支持 Text + Image + Video | 实验 1–3 可用流式分段文本模拟边说边动；实验 4 专项验证音频投影对齐或白盒对照 |

---

## 2. 四套递进式机制复现实验设计

为避免把“显存缓存问题”“输出速度问题”“全双工策略涌现问题”和“原生音频对齐问题”混在一起，建议拆为 **4 套独立可量化的实验**（可在单张 24 GB 级 GPU 如 L4 / RTX 4090 上完成 Exp 1、3、4，在 80–96 GB 级 GPU 如 A100 / H100 / Blackwell G4 上完成 Exp 2 的 MoE-FP8 压测）：

---

### 实验 1（地基必跑）：Append-Only 活 \`HybridCache\` 原地帧注入与 3D M-RoPE 连续性验证

- **核心科学问题**：不微调模型权重，能否在真实预训练混合架构多模态模型（\`Qwen3.5-4B\` / \`9B\`）上跑通 Skydive 式的**只追加（Append-Only）持久缓存原地帧注入**？当连续注入 60–100 帧（每帧 \`≤ 768\` 视觉 Token）时，延迟、显存与空间定位是否稳定？
- **实验对照**：
 - **Baseline A（传统半双工）**：每步重新拼接历史与最新帧做全量 Prefill；
 - **Exp B（活 \`HybridCache\` 原地注入）**：维护单一长驻混合缓存（24 层 Gated DeltaNet 状态 $S_t$ + 8 层 Full Attention KV），每步仅对最新 1 帧（\`≤ 768\` tokens）与帧元数据计算严格单调递增的 3D M-RoPE \`position_ids\` [[P2-27]](../REFERENCES.md#p2-27)[[P2-28]](../REFERENCES.md#p2-28) 并执行增量前向。
- **核心量化指标**：
 1. **单步注入到首 Token 延迟（TTFT）曲线**（随帧序号 $t = 1 \dots 60$ 变化，检验是否稳定在百毫秒级而不随长度线性恶化）；
 2. **显存增长斜率**（实测 75% 线性注意力层相比纯 Full-Attention 节省的显存比例）；
 3. **长流空间定位漂移率**：到第 30、60 帧时，移动目标坐标定位精度是否被早期历史画面残余状态拉偏，检验 Gated DeltaNet 的 Delta 覆写规则在真实多帧桌面画面上的有效性。

---

### 实验 2（速度极限压测）：行式 DSL × 原生 MTP 投机解码 × 思考开关吞吐对照

- **核心科学问题**：Skydive 坚持纯文本输出而不改异构 Action Head，这套 **「极简行式 DSL + 投机解码 + 关闭深度思考」** 组合拳在开源底座上到底能把单步动作压到多快？
- **实验对照矩阵**（在 \`Qwen3.5-4B/9B\` 或 \`Qwen4-35B-A3B-FP8\` 上跑同一批 GUI 帧）：
 - **格式轴**：标准 \`JSON Tool Call\` vs. \`Skydive 风格极简行式 DSL\`（如 \`move 820,410 300\nclick\`）；
 - **推理深度轴**：开启思考（\`thinking=True\`）vs. 直觉反射（\`thinking=False\`）；
 - **解码加速轴**：关闭 vs. 开启原生 **MTP 投机解码**（配合 vLLM / SGLang [[P2-14]](../REFERENCES.md#p2-14)[[P2-15]](../REFERENCES.md#p2-15) 测单步平均接受 Token 长度）。
- **核心量化指标**：单步输出 Token 压缩比、TTFT、单步总生成延迟（评估能否进入 \`100–250 ms\` 即 \`4–10 Hz\` 区间）、以及流式解析器在吐出前 2 个 Token 即启动动作带来的尾延迟收益。

---

### 实验 3（核心行为涌现）：2D 动态桌面沙盒闭环 — Zero-Shot vs. 轻量 LoRA 微调

- **核心科学问题**：通用预训练 VLM 即使推理很快，在 Zero-Shot 下通常习惯“一问一答、爱写解释”，往往不会“半句话抢跑”、不会在看不清小字时主动发 \`inspect\`、收到 \`NACK\` 物理打断后容易因惯性继续执行旧计划。**需要多小规模的合成流式轨迹微调，就能让模型稳定涌现 Skydive 式的全双工控制行为？**
- **动态 2D 无头沙盒环境设计**：
 1. **连续视觉伺服区**：含移动目标与延迟展开的下拉菜单（验证动画未播完即预判落点）；
 2. **双档 \`inspect\` 触发区**：含 \`8–10 px\` 密集小字按钮（常规 \`≤ 768\` 视觉 Token 模糊难辨，验证模型是否学会先输出 \`inspect\` 拉取 \`≤ 2,048\` 高清帧后再精准点击）；
 3. **抢跑与 \`NACK\` 打断区**：指令按时间分片流入，动作执行途中随机注入模拟人类抢鼠标事件 \`NACK user-input\` + 新方向指令；
 4. **长程 Compaction 触发区**：达到步数阈值时强制写入 VFS 笔记、清空缓存重置窗口，验证仅凭笔记续跑完成率。
- **对照实验**：
 - **Stage A（Zero-Shot 基线）**：直接用 \`Qwen3.5-4B / 9B\` 在闭环沙盒评测，量化记录各类翻车模式（漏发 \`inspect\`、忽略 \`NACK\`、\`NOOP\` 幻觉啰嗦）；
 - **Stage B（轻量合成 LoRA 微调）**：程序化生成 \`2,000–3,000\` 条严格防时间泄漏的流式对齐轨迹（融入 10% 随机光标抖动防曝光偏差 + 非静默加权 Loss + 显式 \`inspect / NACK / wait\` 样本），在单卡 24 GB GPU 上对 \`Qwen3.5-0.8B / 4B\` 做 15–30 分钟 LoRA 微调，对比微调前后的闭环成功率、打断响应延迟（Tick 数）与 \`inspect\` 触发准确率。

---

### 实验 4（补齐原生音频流）：音频-视觉-动作联合流最小验证

由于 Qwen3.5 / Qwen4 原生不含音频编码器，实验 4 提供两条轻量级互补路线验证**无 ASR 前置模块的原生声-视-动联合输入**：

- **方案 4A（给 \`Qwen3.5-0.8B\` 挂载极简 Audio Projector）**：接入冻结的轻量流式音频编码器（如 Kyutai **Mimi** 12.5 Hz 编码器 [[P2-1]](../REFERENCES.md#p2-1) 或流式 Whisper Encoder 切片），仅训练一层线性投影 + 局部 LoRA，在合成沙盒中用 10–20 条短语音指令（如“点红的”“停，改点蓝的”）验证无 ASR 边听边动与即时打断。
- **方案 4B（纯白盒最小全双工 Transformer 基线）**：直接按 [minimal-algorithm-unit.md](minimal-algorithm-unit.md) 实现 ~5M 参数的纯 PyTorch 原型（RoPE + 帧内 Block-Causal Mask + 音频流 + 5 项因果反事实单元测试），在完全无预训练先验干扰的环境下验证全双工数学机制本身。

---

## 3. 推荐推进顺序与硬件分层建议

| 阶段 | 推荐算力配置 | 执行实验 | 关键验收里程碑 |
| :--- | :--- | :--- | :--- |
| **第一站** | 单卡 24 GB（如 L4 / RTX 4090） | **实验 1**（\`Qwen3.5-0.8B / 4B\` 活 \`HybridCache\` 原地注入） | 跑通 60 帧不重算 Prefill 的连续注入，拿到真实 TTFT、显存曲线与长流坐标漂移结论 |
| **第二站** | 同上（单卡 24 GB） | **实验 3**（2D 动态沙盒 Zero-Shot vs. LoRA） | 量化验证小规模合成流式轨迹微调能否涌现 \`inspect\` 切高清与 \`NACK\` 1–2 步急停 |
| **第三站** | 单卡 80–96 GB（如 A100 / H100 / Blackwell G4） | **实验 2**（\`Qwen4-35B-A3B-FP8\` 行式 DSL × 原生 MTP） | 摸清开源 MoE + MTP 架构下纯文本行式 DSL 的真实单步动作帧率天花板 |
| **第四站（并行可选）** | 单卡 16–24 GB | **实验 4A / 4B**（Audio Projector / 白盒 5 项因果测试） | 补齐原生无 ASR 语音流与严格反事实因果数学验证 |
