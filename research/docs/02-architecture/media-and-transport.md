# 02-3. 媒体采集、低延迟 WebRTC、双 SEI 同步与多屏合成架构

> 本篇聚焦 Skydive 从“本机屏幕/麦克风采集”到“云端实时送达”的媒体与传输工程原理，综合 **`[P1]` 官方说明**、**`[P2]` 开源库与网络标准** 以及 **`[O1]` 客户端架构实证**，拆解为何纯原生 macOS 媒体栈与精准的 WebRTC/SEI 工程能消除传统远程控制的延迟、糊屏与坐标错位顽疾。

---

## 1. 原生架构定位与同源 MCP 路线的代际分野

与基于 Electron / Chromium 的 ChatGPT 桌面主程序不同，Skydive 是一个完全独立的**纯原生 macOS arm64 应用（Swift / SwiftUI / AppKit / Metal）** `[O1]`，并搭配一个启用 App Sandbox 的轻量级 LaunchAgent 后台热键守护进程（通过公开 Carbon `RegisterEventHotKey` 注册全局快捷键，内置 Spotlight、输入法切换、Raycast 等热键冲突检测）。

在 OpenAI 桌面生态内部，同时存在两代并行但彻底分野的 Computer Use 技术路线 `[O1]`：

| 维度 | 传统 MCP 路线（桌面后台代理服务） | **Skydive 实时流路线** |
| :--- | :--- | :--- |
| **感知输入** | 离散截图 + 重度依赖 macOS Accessibility Tree（AX 树） | **持续 H.264 视频流 + 帧内双 SEI + 纯上行 48 kHz 音频**；主推理链路**零引用 AX 树** |
| **通信底座** | 本地 IPC + Turn-based MCP 工具调用 | 原版 `LiveKitWebRTC`（媒体流 + 紧凑 JSON DataChannel） |
| **交互关系** | 后台独占或串行轮询 | 亚秒级视觉伺服 + 人机同屏共驾 + 双层屏上标注 |

---

## 2. 纯上行低干扰音频管线（为什么刻意绕开 `VoiceProcessingIO`）

客户端音频层架构实证 `[O1]` 推翻了外界关于“Skydive 是双向语音对话 + 硬件回声消除（AEC）”的普遍想象：

1. **纯上行采集，播放路径刻意置空**：
   - 自定义 WebRTC 音频设备硬编码 **`48,000 Hz` / `10 ms` IOBuffer / `2` 声道 PCM** 上行采集；
   - WebRTC 的 `startPlayout` / `stopPlayout` 为空实现（仅切换状态布尔满足接口契约），且全应用不依赖 `AVAudioEngine` 或 TTS 语音合成；本地仅播放极轻的系统启停提示音。
2. **核心工程动机——根治 macOS 蓝牙耳机 HFP 降级** `[O1]`[[P2-24]](../REFERENCES.md#p2-24)：
   - WebRTC 默认的 macOS 音频设备会强制启用 CoreAudio `VoiceProcessingIO` 做硬件 AEC；
   - 一旦启用 `VoiceProcessingIO`，用户佩戴的蓝牙耳机（如 AirPods）会被 macOS 强制从高清 A2DP 立体声切入低音质单声道 **HFP 通话模式**，且极易与 `ScreenCaptureKit` 音频捕获产生设备抢占冲突。
   - 由于 Skydive 本身选择用**动作 + 屏上文字/画图**而非语音播报回应用户 [[P1-1]](../REFERENCES.md#p1-1)，彻底关闭 WebRTC 播音与 `VoiceProcessingIO` 不仅零损失，还保护了用户的全系统音质。
3. **混音、声纹与 6 态麦克风状态机** `[O1]`：
   - 支持仅麦克风或混合 `ScreenCaptureKit` 系统音频上行；并行提取 FFT 语音包络驱动 Metal 流体光效；
   - 客户端原生麦克风状态机包含 6 态：`off → starting → listening ↔ muted ↔ paused(muted | unmuted) → unavailable`；
   - 支持原子发送 `audio_clear` 清空服务端未消费音频缓冲，并内置 **30 秒未消费看门狗**（音频持续积压超时即触发重连告警）。

---

## 3. 原版 `LiveKitWebRTC` + 6 项公开 Field Trials + 0-RTT 建连

Skydive 内嵌的 `LiveKitWebRTC.framework` 经确认是**零私有 C++ 补丁的原版开源库** `[O1]`[[P2-19]](../REFERENCES.md#p2-19)，其极低延迟来自对公开 Chromium WebRTC 调优开关与建连流程的极致压榨：

### 3.1 6 项公开 Chromium WebRTC Field Trials [[P2-20]](../REFERENCES.md#p2-20)`[O1]`

| Field Trial 开关 | 解决的核心延迟/画质痛点 |
| :--- | :--- |
| `WebRTC-ForceDtls13/Enabled/` | 强制 DTLS 1.3，削减加密握手往返次数 |
| `WebRTC-Sctp-Snap/Enabled/` | 加速 SCTP DataChannel 建立，跳过额外四次握手 |
| `WebRTC-IceHandshakeDtls/Enabled/` | 将 DTLS 握手与 ICE 连通性检查并行合并 |
| `WebRTC-ProbingScreenshareBwe/2.0,2875,80,40,-60,3/` | 面向屏幕共享场景的激进带宽估计（BWE）探测 |
| `WebRTC-Pacer-PadInSilence/Enabled/` | 桌面画面静止期间发送 Pacer 填充探测包，防止 BWE 塌缩 |
| `WebRTC-Bwe-ProbingBehavior/min_packet_size:0/` | 允许零最小包长约束的带宽探测 |

配合将**初始带宽估计（Initial BWE）强制设为 `2 Mbps`**，一举根治屏幕共享 WebRTC 的头号顽疾：**桌面静止几秒后 BWE 掉底，一旦滚动页面画面瞬间糊成马赛克导致视觉模型失明** `[O1]`。

### 3.2 20 ms 非 Trickle 收集、0-RTT 预留票据与编码器预热 `[O1]`[[P2-21]](../REFERENCES.md#p2-21)[[P2-24]](../REFERENCES.md#p2-24)
- **20 ms 周期非 Trickle ICE 收集**：通过异步循环以 `20 ms` 间隔轮询 `iceGatheringState == .complete`，完成后通过单次 HTTP POST 携带完整 SDP Offer 与会话引导上下文换取 Answer。
- **0-RTT 预留票据（Reservation）**：空闲时预生成 DTLS 证书与私钥并提前换取带过期时间的预留 Answer，通过 **macOS Keychain + HKDF-SHA256 + AES-GCM** 加密存入本地 SQLite；用户按下热键呼出时跳过常规协商；若捕获到 STUN 拒绝预留日志则自动降级常规建连。
- **VideoToolbox 编码器预热**：建连前向硬件 H.264 编码器喂入空白预热帧，消除 macOS 首次初始化硬件压缩管线常见的 `150–300 ms` 首帧冷启动尖峰。

---

## 4. 双独立 H.264 Annex-B SEI NALU 帧内原子同步

如果视频帧走 RTP/UDP 而鼠标坐标、活动屏序号和时间戳走 SCTP DataChannel，在多屏切换或高速拖拽下，两条通道的不同网络抖动必然导致**模型看到的画面和收到的坐标错位**。

Skydive 子类化开源 `LKRTCVideoEncoderH264`（强制协商 H.264 Constrained Baseline `42e01f` + `rtx`），在编码完成回调中将**两条独立的 Annex-B SEI NALU**（各含起始码 `00 00 00 01 06`、独立 RBSP 防竞争转义 `00 00 00..03 → 00 00 03 xx` 与尾字节 `0x80`）直接前插到编码输出码流头部，并把编码结果旁路复用给本地录像器以避免二次硬编 `[O1]`[[P2-22]](../REFERENCES.md#p2-22)：

| 独立 SEI NALU | 载荷结构（标准 `payloadType = 5` User Data Unregistered，全部 Big-Endian） | 携带的原子化元数据语义 |
| :--- | :--- | :--- |
| **NALU #1：帧时序快照（Timing SEI）** | 16B UUID + **24B（3 × 8B 整数）** | 1. **`ntp_pts` (`u64`)**：由系统实时钟与帧 PTS 换算的 64-bit NTP 捕获时间戳（用于跨端动作新鲜度对齐）；<br>2. **`submit_mono_us` (`u64`)**：相对进程启动单调时钟原点的提交微秒数；<br>3. **`display_time_us` (`i64`)**：来自 `ScreenCaptureKit` 帧属性的实际屏幕显示微秒数（缺失时写哨兵值 `Int64.min = 0x8000_0000_0000_0000`） |
| **NALU #2：视口与光标快照（View SEI）** | 16B UUID + **10B**（多屏/有视口快照时追加） | 1. **`view` (`u8`)**：`1..255`（1-based 当前活动屏序号）；<br>2. **`cursor` (`u8`)**：光标命中的显示器序号 `1..255`（不在任何屏或超界时后续 9 字节全填 `0x00`）；<br>3. **`x, y` (`i32, i32`)**：经屏幕边界钳制后的全局桌面逻辑点坐标 |

> **关键实现约束**：因为两条元数据是**独立的两个 SEI NALU**，服务端媒体网关解包时**必须完整遍历整个 H.264 Access Unit 内的全部 NALU**，绝不能解析完第一条 SEI 就提前返回，否则会彻底丢失光标与视口快照。

---

## 5. 多显示器单流合成（`MultiDisplayComposition`）与双坐标体系

### 5.1 单流“主视图 + 缩略图条”精确合成布局 `[O1]`
客户端以 `ScreenCaptureKit` 采帧（默认剔除自身窗口；客户端默认 `60 fps`，线上限流至 `30 fps`，经带抖动容限的固定节拍器抽取），并将所有显示器通过 GPU 实时合成**单路视频帧**：

- **区域划分**：当前活动屏占左上主视图 `[0, activeW) × [0, activeH)`；全部显示器排布在边缘缩略图条带中（默认条宽/高 `strip = 112.0 px`，横屏放右侧、竖屏放底部），物理鼠标当前所在屏以红框高亮标出。
- **缩略图精确布局公式**（设条带边长 `side`，显示器数量 `N`，单屏桌面尺寸 `(bw, bh)`）：
  - `slot = min(floor(side / N), strip)`
  - `gap = min(floor(slot * 0.125), roundAwayFromZero(strip * 12 / 112))`
  - `box = max(slot - gap, 1)`，`scale_i = box / max(bw, bh, 1)`
  - `tileW = max(roundAwayFromZero(bw * scale_i), 1)`，`tileH = max(roundAwayFromZero(bh * scale_i), 1)`，原点经舍入对齐像素网格。
- **无打扰 `peek` 与切屏围栏（`DisplayFrameFence`）**：模型点击缩略图槽位仅支持左键触发 `peek`（将主视图切换预览他屏，拒绝 `drag / scroll`），完全不惊动用户真实鼠标；切屏过渡期启用帧围栏拦截针对旧屏布局发出的过期动作指令。

### 5.2 双坐标体系（Picture Pixels vs. Desktop Points）`[O1]`
为彻底消除 Retina HiDPI 缩放、多屏不同 DPI 与双档动态分辨率（`768` vs `2,048` tiles）造成的点击漂移，Skydive 严格区分两套坐标系：

| 用途 | 坐标系单位 | 换算关系 |
| :--- | :--- | :--- |
| **动作点击与屏上矢量/墨水绘图坐标** | **编码视频画面像素（picture pixels）** | 主视图映射回系统桌面逻辑点：<br>`desktopPt = bounds.min + (picturePt * bounds.size) / activeSize`<br>线宽与字号按 `min(bounds.w / activeW, bounds.h / activeH)` 缩放 |
| **SEI 光标上报、多屏 bounds 与移动速度 `SPEED`** | **macOS 桌面逻辑点（desktop points）** | 文本提示中显式注入换算系数（`"100 picture pixels span X desktop points"`）与缩略图顺序下的各屏边界列表 |
