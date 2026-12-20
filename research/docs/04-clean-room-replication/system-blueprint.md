# 04-1. Clean-Room 开源复刻系统蓝图与落地路线

> 本篇给出一套 **100% Clean-Room（净室）** 的实时流式桌面 Agent 开源复刻总体蓝图。所有设计严格限定采用**公开 Apple 系统框架** [[P2-24]](../REFERENCES.md#p2-24)、**开源 WebRTC 栈** [[P2-19]](../REFERENCES.md#p2-19)[[P2-23]](../REFERENCES.md#p2-23) 与**公开标准协议** [[P2-21]](../REFERENCES.md#p2-21)[[P2-22]](../REFERENCES.md#p2-22)，与 [protocol-and-sei-spec.md](protocol-and-sei-spec.md)（线协议与双 SEI 规范）及 [reference-algorithms.md](reference-algorithms.md)（Swift/Go 核心算法参考实现）共同构成完整工程落盘手册。

---

## 1. 分层复刻策略：85% 工程底座 + 15% 可插拔模型层

复刻 Skydive 级别体验的核心策略是**彻底解耦媒体/执行底座与底层推理引擎** `[I1]`：
- **工程底座（约 85% 体感差距来源）**：原生 macOS 低延迟录屏、多屏单流合成、`768 / 2,048` 双档视觉网格缩放、双独立 Annex-B SEI 原子同步、无蓝牙降级单向上行音频、6 项公开 Field Trials WebRTC、反向虚拟焦点路由、双层屏上标注与边缘网关——**完全可以通过公开 API 1:1 高保真复刻**。
- **模型后端（约 15% 核心壁垒）**：在网关与推理层之间抽象统一的 `ModelSessionAdapter` 接口，按算力与周期从 **Tier 3（商业/通用多模态 API，1–2 周跑通）→ Tier 2（自托管 GUI VLM + 投机解码，300–700 ms/步）→ Tier 1（原生持久活缓存帧注入模型，亚秒级闭环）**渐进演进。

---

## 2. 端到端三层 Clean-Room 架构

```text
[Layer 1: macOS Native Client — Swift 6 / SwiftUI / AppKit / Metal (100% Public API)]
├── CapturePipeline      : SCStream(剔除自身UI) → MultiDisplayCompositor(112px缩略图条+peek)
│                          → TileBudgetScaler(常规≤768 / inspect≤2048 / 硬上限4096)
├── VideoEncoder         : 原版 LiveKitWebRTC + ExternalScreenEncoder(Warmup + 双独立 Annex-B SEI)
├── AudioUplink          : CoreAudio 48kHz/2ch/10ms → FFT 声纹 → Custom LKRTCAudioDevice(置空 Playout)
├── TransportSession     : HTTPS SDP 交换 + 20ms 非 Trickle 轮询 + 6 项 Field Trials + 2Mbps BWE + 0-RTT 票据
├── VirtualInputAndGuard : .nonactivatingPanel + CGEventTap(吞噬人键盘 + AGENT_MAGIC + IsSecureEventInputEnabled 降级)
│                          + CGEvent/IOHIDPostEvent 注入 + 选择性释放 + stale_context/NACK + ClickPacing
├── OverlayAndInk        : 全屏鼠标穿透 NSPanel + 矢量/毛玻璃标注 + Metal/CG 光栅压感墨水(流式回放)
└── LocalStateMirror     : SQLite WAL (Server-Sealed 任务/VFS/历史密文 + Keychain/HKDF/AES-GCM 0-RTT 票据)
                                       │
                                       ▼ (WebRTC: H.264+Dual SEI + Uplink Opus + JSON DataChannel)
[Layer 2: Realtime Edge Gateway — Go (pion/webrtc) 或 Rust (webrtc-rs)]
├── Signaling & WarmPool : HTTP SDP Offer/Answer + 0-RTT 预热连接池与 TTL 管理
├── MediaDemux           : 全 AU 遍历解析双 SEI (TimeSEI + ViewSEI) + 按 NTP 索引的 FrameRingBuffer
├── AudioIngest          : Uplink Opus 缓冲 + audio_clear 原子清零 + 30s 消费看门狗
├── ActionCoordinator    : 严格递增 batch_seq + Streaming DSL Parser(begin/delta/ready/cancelled) + NACK/新鲜度协调
├── SyncAsyncGuardian    : 轻量实时风险初筛 + 二级异步复核 + 人工确认阻断
└── StateAndCompaction   : 服务端 Task/VFS/History 状态机 + 乐观锁密文回写 + 水位线 Compaction 编排
                                       │
                                       ▼ (Unified ModelSessionAdapter Interface)
[Layer 3: Pluggable 3-Tier Model Layer]
├── Tier 3 : 通用/实时多模态 API + 基于 32x32 Tile 帧差与事件触发的自适应关键帧采样器
├── Tier 2 : 自托管 GUI VLM (UI-TARS / Qwen2.5-VL / Qwen3.5 / GUI-Actor) + 流式 ASR + vLLM-Omni/SGLang + MTP/EAGLE-3
└── Tier 1 : 原生持久活缓存帧注入引擎 (Append-Only HybridCache / KV-Cache + 投机解码 + 端到端轨迹 RL)
```

---

## 3. 三档可插拔模型后端演进对比

| 档位 | 目标模型方案 | 网关侧关键适配机制 | 预期单步延迟与定位 |
| :--- | :--- | :--- | :--- |
| **Tier 3**<br>（1–2 周快速 MVP） | 通用多模态 API 或实时多模态 API | **自适应关键帧采样器**：基于 `32×32` tile 像素帧差 + 动作回执后 150 ms 触发 + `NACK`/`peek` 触发 + 保底 1–2 fps 抽帧（静止期零消耗）；每轮将 `ViewSEI` 光标与多屏 bounds 注入提示词；网关自带 Streaming DSL Parser 拆出 `begin/delta/ready` | `0.8 s – 2.5 s`，零训练成本，快速跑通完整桌面人机共驾体验 |
| **Tier 2**<br>（自主可控生产版） | 开源 GUI 强定位 VLM（**UI-TARS / UI-TARS-2** [[P2-11]](../REFERENCES.md#p2-11)[[P2-12]](../REFERENCES.md#p2-12)、**Qwen2.5-VL / Qwen3.5 / Qwen4** [[P2-28]](../REFERENCES.md#p2-28)[[P2-29]](../REFERENCES.md#p2-29)[[P2-30]](../REFERENCES.md#p2-30) 或挂载 **GUI-Actor** [[P2-10]](../REFERENCES.md#p2-10) 注意力头）部署于 **vLLM-Omni** [[P2-14]](../REFERENCES.md#p2-14) / **SGLang** [[P2-15]](../REFERENCES.md#p2-15) + 独立流式 ASR | 开启 **RadixAttention 前缀缓存 + 原生 MTP / EAGLE-3 投机解码** [[P2-17]](../REFERENCES.md#p2-17)[[P2-26]](../REFERENCES.md#p2-26)；增量 DSL 解析器边吐边发 `begin/delta/ready`；上行 Opus 实时转写并响应 `audio_clear` 截断；常规 `≤ 768` tiles、`inspect` 按需拉 `≤ 2,048` tiles；慢思考与安全审查走旁路小模型 | `250 ms – 700 ms`，全栈可控，算力成本远低于云端持续视频流 |
| **Tier 1**<br>（终极原生流式对齐） | 自研或微调原生连续视频-音频-动作基础模型（`32×32` 网格 + 混合线性注意力 / 活 KV-Cache 原地帧注入） | 持久活缓存轮询帧注入推理引擎 + 投机解码 + 异步/同步双级风控；利用客户端录制飞轮采集“视频 + 语音 + HID 动作 + 墨水轨迹”按四阶段课程（静态定位 → 连续流适应 → 音视动 Timing Loss 对齐 → 闭环交互 RL）训练 | `150 ms – 300 ms` 亚秒级连续视觉伺服闭环 |

> **路线 1/2 训练防泄漏铁律**：训练全双工 Timing 决策（何时抢跑、何时发 `inspect`、何时静默等待、何时因 `NACK` 急停）时，必须严格保证时间步 $t$ 只能看到截至 $t$ 已到达的语音片段与画面帧，**严禁用完整句子的未来意图反推当前动作标签**。

---

## 4. 四阶段工程实施排期

1. **Phase 1（1–2 周：低延迟媒体与动作闭环骨架）**
   - 集成原版 `LiveKitWebRTC` [[P2-19]](../REFERENCES.md#p2-19) + `SCStream` + `ExternalScreenEncoder`（`WarmupPicture` + 双独立 Annex-B SEI）+ Go `pion/webrtc` [[P2-23]](../REFERENCES.md#p2-23) 网关全 AU 解析；
   - 打通核心键鼠原语（`AGENT_MAGIC` 打标 + 选择性释放 + `stale_context` + `NACK`）与 Tier 3 模型闭环。
2. **Phase 2（2–3 周：人机共驾与无损采麦）**
   - 落地自定义单向上行音频设备（48 kHz 置空 playout）+ FFT 声纹动效；
   - 落地反向虚拟输入路由（`.nonactivatingPanel` + `CGEventTap` 吞噬路由 + 公开 `IsSecureEventInputEnabled()` 降级与 `CGEventPostToPid`）；
   - 补齐独立视觉光标、本地 `ClickPacing` 倒计时确认浮窗与 `IOHIDPostEvent` 相对指针模式。
3. **Phase 3（2–3 周：多屏合成、双层标注与 0-RTT 优化）**
   - 落地多屏单流画中画（`112 px` 缩略图条 + `peek` + 切屏围栏）与 `768 / 2,048` 双档 `inspect` 切换；
   - 实现全屏鼠标穿透矢量/玻璃卡片层与压感墨水流式回放；
   - 开启 6 项公开 WebRTC Field Trials [[P2-20]](../REFERENCES.md#p2-20)、2 Mbps 初始 BWE、20 ms 轮询非 Trickle ICE 与加密 0-RTT 预留票据池。
4. **Phase 4（2–4 周：长程状态、双层风控与数据飞轮）**
   - 落地 SQLite WAL Server-Sealed 持久化、VFS `patch` 与 80–90% 水位线 Compaction 编排；
   - 接入云端异步安全审查 + 本地 `< 1 ms` 确定性高危快捷键拦截；
   - 上线本地同步录屏/语音/动作日志回放飞轮，向 Tier 2 / Tier 1 演进。

---

## 5. 五大必避核心工程深坑

1. **切勿直接启用 WebRTC 默认 macOS 音频设备**：默认设备会强制拉起 CoreAudio `VoiceProcessingIO`，导致蓝牙耳机（如 AirPods）瞬间掉进 16 kHz 单声道 HFP 电话音质并与 `SCStream` 冲突——务必自定义 `LKRTCAudioDevice` 且置空 playout。
2. **切勿忽视静态桌面 BWE 塌缩**：默认 WebRTC 拥塞控制在桌面静止数秒后会把带宽估计降到谷底，用户一滚动页面立刻糊成马赛克——务必配置 `ProbingScreenshareBwe`、`Pacer-PadInSilence`、`min_packet_size:0` 及 `2 Mbps` 初始 BWE。
3. **切勿把人机焦点逻辑做反**：悬浮输入框绝不能抢占前景应用真实 OS 焦点后再全局 `CGEventPost`；必须保持目标 App 持焦、用 `CGEventTap` 反向吞噬人类打字送往非激活态面板，且所有 AI 事件必须写入 `eventSourceUserData` 魔数防止自我打断死循环。
4. **切勿把时间戳/光标与视频帧拆通道传输，且网关须扫描全 AU**：必须通过 H.264 帧内 SEI 随视频帧原子到达；由于时间快照与视口快照是**两条独立 SEI NALU**，网关解析器必须遍历整个 Access Unit 的全部 NALU，绝不可读完第一条 SEI 就退出。
5. **切勿依赖任何 Apple Private SPI**：私有符号随 macOS 版本升级极易崩溃且无法通过公证，公开 API（Carbon HotKey、`IsSecureEventInputEnabled`、`NSWindow.collectionBehavior`、`CGEventPostToPid`、`IOHIDPostEvent`）已足以覆盖 95%+ 核心交互。
