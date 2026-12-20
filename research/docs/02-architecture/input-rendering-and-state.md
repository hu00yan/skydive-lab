# 02-4. 人机共驾输入层、33 类命令执行状态机、屏上渲染与持久化架构

> 本篇深入拆解 Skydive 在 macOS 客户端侧的“执行与渲染下半场”：`[O1]` 反向虚拟焦点路由、4 种指针注入后端与运动学、33 类动作原语与双流隔离执行机、双层屏上叠加层，以及 Server-Sealed 本地持久层架构。

---

## 1. 反向虚拟焦点路由：如何实现“人边打字，AI 边操控前景 App”？

在 macOS 上，`CGEventPost` 默认将键盘事件投递给当前持有 OS 真实焦点的窗口。如果用户唤起 AI 悬浮输入框并把焦点切到 AI 窗口，AI 发送的所有按键就会全打进它自己的输入框里。

Skydive 的解法与直觉**完全相反** `[O1]`[[P2-24]](../REFERENCES.md#p2-24)：

```text
【常规态（目标 App 未开启 Secure Input）】
  真实 OS 键盘焦点 ──────► 始终留在前景目标 App（如浏览器 / IDE / Photoshop）
                              ▲
                              │ AI 合成键鼠事件（带私有 eventSourceUserData 标记）
                              │ 直接命中目标 App
  人类物理键盘键入 ──► 全局 CGEventTap 实时拦截并吞噬 ──► 虚拟路由至非激活态 LauncherPanel

【降级保护态（密码框等开启 macOS Secure Input，系统禁止 EventTap 监听物理键盘）】
  监测到 Secure Input 激活 ──► 临时借用真实焦点给输入面板，并对非敏感目标改用 CGEventPostToPid 定向投递
```

---

## 2. 4 种指针后端、独立光标运动学与物理打断保护

### 2.1 多后端指针注入（覆盖普通 App、Blender 3D 与游戏）`[O1]`[[P2-24]](../REFERENCES.md#p2-24)
- 支持 4 种相对/绝对指针注入后端：`cgEvent`、`cgEventPointerLock`、`ioHIDPostEvent`、`ioHIDManager`；
- 读取系统指针加速曲线（`table / linear / parametric`）进行逆向补偿，从而能够稳定驱动依赖原始相对 HID 位移的 3D 建模软件（如 Blender 视角旋转）和游戏。

### 2.2 独立视觉光标与运动学模型 `[P1-1][O1]`
- 默认停泊用户真实物理鼠标，使用独立视觉光标渲染 AI 轨迹，实现“云端模型推理速度”与“本地光标移动速度”解耦；
- 本地速度档位：`balanced = 5,200 pt/s`、`deliberate = 2,600 pt/s`（按 `600 pt` 距离做对数时间校准，兼顾短距清晰可见与长距不拖沓）、`fast` 瞬移；
- 显式带速度参数的移动按 `distance / speed` 线性插值（普通移动超过 `5,200 pt/s` 瞬移）；直线拖拽在客户端拆解为 `hold → 线性插值 move → release` 平滑执行。

### 2.3 三通道物理打断与选择性按键释放 `[P1-1][O1]`
- **人机事件隔离**：AI 注入的全部事件均在 `CGEvent` 的 `eventSourceUserData` 写入私有魔数，全局 `CGEventTap` 见非魔数事件即判定真实人类输入；
- **三通道独立追踪**：分别维护 `pointer / keyboard / click` 三类通道的打断边界与静默冷却期（Quiet Period）；
- **选择性释放 + `NACK` + 新鲜度守卫**：
  1. 一旦发生物理打断，**仅释放模型当前按住的键鼠**（绝不破坏用户自己正按着的修饰键状态）；
  2. 立刻中止当前指令批处理、流式打字与待确认浮窗，向服务端上发带单调时间戳范围的 `NACK` 信号与当前未松开修饰键列表；
  3. 后续到达的在途命令若其绑定的观察帧时间戳（`input_video_capture_ntp_ms`）早于最近打断边界，本地直接拒绝并回报 `skipped / stale_context`；
  4. 支持双击 `Escape` 键瞬时全局急停。

---

## 3. 33 类命令原语与双流隔离执行状态机

### 3.1 完整 33 类命令原语分类 `[O1]`

| 类别 | 数量 | 核心原语与关键约束 |
| :--- | :--- | :--- |
| **1. 键鼠与流控** | **17 种** | `move`, `angle([-360,360])`, `click`, `drag`, `scroll`, `press`, `hold`, `hotkey`, `text`, `release`, `sleep`, `wait`, `confirm`, `cancelConfirmation`, `stop`, `hangup`, `inspect`。<br>• `text / hotkey / confirm` 前禁止存在未释放的按住按键；<br>• `sleep` 支持 `elapsed_credit` 模式（自动扣除网络传输与推理已耗时间）；<br>• 内置 34 项系统符号热键（如工作区左右切换 `space_left / space_right`） |
| **2. 矢量、玻璃卡与画布** | **12 种** | `box`, `fill`, `rect`, `line`, `circle`, `arc`, `polyline`, `label`（11 级排版 + 内嵌 SF Symbols 语法）, `platter`（可拖拽 macOS 原生 Liquid Glass 毛玻璃卡片）, `canvas`, `canvasList`, `clearAnnotations`（最多 32 个独立叠加画布窗口，坐标单位均为 picture px） |
| **3. 光栅墨水 `ink`** | **1 种**（11 工具 × 10 手势） | 工具：`pen`～`pen7`、`bg`、`eraser`、`selection`、`text1`；手势：`stroke`, `hold`, `lift`, `move`, `down`, `on`, `off`, `copy`, `cut`, `paste`。基于压感笔刷引擎按 `CVDisplayLink` 默认 `4×` 速度平滑回放，支持目标窗口跟随追踪 |
| **4. 轻量任务控制** | **3 种** | `activate`, `dismiss`, `finish`（完整的任务管理、支持 `*** Begin Patch` 语法的 VFS 文件读写与历史检索均在服务端执行，再通过密文增量同步至客户端） |

### 3.2 双流隔离队列与零等待流式执行机 `[O1]`
- **`actions` 与 `writes` 双流隔离**：
  - `actions` 队列严格校验 `batch_seq` 递增并顺序驱动键鼠与屏上绘图；
  - `writes` 队列异步处理任务/VFS/附件的 SQLite 落盘，绝不阻塞实时交互。
- **单活流式打字（`LiveTyping`）**：同一时刻仅允许存在一个活跃流式打字会话——`begin` 建态 → `delta(append)` 按 `0.25 ms` 节拍实时敲入 UTF-8 文本 → `ready` 收尾；禁止重叠或穿插其他命令，遇物理打断立即停键。
- **流式标注与墨水预览**：`delta` 事件直接向画布增量追加 `label` 文字或 `ink` 路径点，做到模型边生成、屏幕边落笔；若下发 `cancelled` 则即刻擦除撤销。
- **高危点击缓冲确认（`ClickPacing`）**：`confirm` 原语在目标落点弹出倒计时浮窗并进入 `reviewing` 态，用户按 `Tab` 进入 `continued`（刷新画面继续），超时进入 `elapsed`，或由打断/取消返回 `review_cancelled`。

---

## 4. 双层屏上叠加层与 Metal 渲染 `[P1-1][O1]`[[P2-24]](../REFERENCES.md#p2-24)

- **全屏鼠标穿透叠加层（Click-through `NSPanel`）**：所有矢量图形、玻璃提示卡片与光栅墨水层均绘制在全屏鼠标穿透窗口中，不影响用户或 AI 点击底层应用，同时在每块画布提供可点击的独立玻璃关闭钮；
- **多套定制 Metal 着色器**：客户端利用 Metal 驱动实时声纹流体折射光效、高帧率快门运动模糊与交互式笔迹渲染，保持原生 60/120 Hz 流畅度。

---

## 5. Server-Sealed 客户端持久层（无状态网关架构）`[O1]`

Skydive 客户端使用 SQLite WAL 模式持久化本地任务、虚拟文件（VFS）、历史条目、多媒体附件与 WebRTC 预留票据（**不含 FTS5 全文索引**），并在安全边界上严格拆为**两个独立加密域**：

| 加密域 | 数据表 / 字段 | 密钥持有方与读写模式 | 架构收益 |
| :--- | :--- | :--- | :--- |
| **1. 服务端密文托管域**（Server-Sealed Opaque Storage） | `tasks`、`files`（密文）、`history_items`、`history_blobs`（单块 `≤ 8 MiB` 密封块，JPEG/WAV） | **云端服务端持有密钥**，加密后下发客户端按 `revision` 乐观锁落盘；客户端自身不解密读取 | 既让云端推理网关保持近似无状态以利水平扩展，又避免用户本机磁盘留存敏感上下文明文 |
| **2. 客户端本地加密域** | `rtc_reservation`（0-RTT DTLS 私钥票据） | **客户端自身**通过 `macOS Keychain + HKDF-SHA256 + AES-GCM` 加解密 | 保护本机预热 WebRTC 会话密钥不以明文落盘 |

**断线重连与懒加载协议**：客户端重连时附带轻量状态检查点（`state_checkpoint`）或不超过 `7 MiB` 的全量状态快照（`state_snapshot`）；超出首包预算的条目自动标记为延迟项（`deferred_tasks / deferred_files`），由服务端在需要时经 DataChannel 按页或按附件 ID 分片懒加载回拉。

> **Clean-Room 边界提醒**：原版客户端在极少数系统外观细节（如系统级隐藏光标、借焦失焦通知抑制等）使用了动态私有符号解析；开源复刻在 [04-clean-room-replication/system-blueprint.md](../04-clean-room-replication/system-blueprint.md) 中已完全给出纯公开 Apple API 替代方案，无需且不应触碰任何私有 SPI。
