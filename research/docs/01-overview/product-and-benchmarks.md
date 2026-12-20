# 01. Skydive 产品概览、基准测试与边界定义

> 本篇内容严格锚定 **`[P1]` OpenAI 官方一手公开资料**，系统整理 Skydive 的发布背景、收购谱系、核心交互形态、官方性能基准、底座模型定位、订阅额度与隐私限制。

---

## 1.1 发布背景与产品谱系

- **发布时间与载体**：OpenAI 于 **2026 年 12 月 14 日**正式发布 **Skydive**，作为新一代实时桌面操作交互界面集成于 **ChatGPT macOS 桌面应用**中 [[P1-1]](../REFERENCES.md#p1-1)。
- **团队与技术谱系（Sky → Skydive）**：2025 年 10 月 23 日，OpenAI 宣布收购 macOS 原生自然语言桌面助手 **Sky** 的开发商 **Software Applications Incorporated**（由 Apple *Shortcuts* 前身 *Workflow* 的联合创始人 Ari Weinstein 等人创办），并宣布将 Sky 的深度 macOS 系统集成能力融入 ChatGPT [[P1-6]](../REFERENCES.md#p1-6)。Skydive 正是该团队在 OpenAI 内部面向“实时桌面交互”推出的新一代形态。
- **代际范式转移**：旧版 Computer Use 采用“模型请求截屏 → 上传静态图 → 思考输出 1 个动作 → 执行 → 再次截屏确认”的回合制轮询；Skydive 从推理栈到客户端全面重写，改为**持续桌面实时视频流 + 原生音频 Token 流**驱动计算机操控 [[P1-1]](../REFERENCES.md#p1-1)。

---

## 1.2 核心交互特性

根据官方发布说明与 macOS 帮助文档 [[P1-1]](../REFERENCES.md#p1-1)[[P1-5]](../REFERENCES.md#p1-5)：

- **多种唤起方式**：首次通过 ChatGPT macOS 客户端左下角（个人资料右侧）入口激活，之后可通过侧边栏图标、macOS Dock 图标或全局键盘快捷键随时启动。
- **边说边做 + 会话内无缝切换**：支持语音或文字输入，并在同一会话内自由切换；模型经常在用户尚未把整句话说完时即开始执行前半段意图。
- **屏上可视化叠加层（Screen Overlay）**：Skydive 不仅直接代劳键鼠操作，还可在任意 macOS 应用顶层叠加文字、简图与标注（例如教学照片编辑软件的图层蒙版时直接圈出应点击的按钮）。官方明确指出：**通过屏上文字回应可实现比回合制语音更快的迭代节奏**，且用户可口头要求自定义叠加文字的背景色与字体颜色 [[P1-1]](../REFERENCES.md#p1-1)。
- **模型速度与鼠标速度解耦**：云端推理提供 `Default` / `Fastest` 两档速度；本地光标移动速度可独立放慢（方便人类肉眼追踪移动与点击）或加快 [[P1-1]](../REFERENCES.md#p1-1)。
- **人类优先控制与即时急停**：用户移动鼠标即可随时夺回控制权；点击屏幕停止按钮、双击 `Esc` 键或再次按下启动快捷键均可瞬间中止会话；执行发送消息、永久删除文件等高危动作前会强制暂停数秒请求人类复核 [[P1-1]](../REFERENCES.md#p1-1)。

---

## 1.3 官方性能与任务基准

### 响应速度（Perception-to-Click Latency）

OpenAI 测量了“模型看到屏幕新信息 → 基于该画面发出点击”的端到端响应时间，与使用同一底座模型（**GPT-6.1 Terra**，Fast 档）的既有 ChatGPT Computer Use 对比 [[P1-1]](../REFERENCES.md#p1-1)：

| 运行档位 | 相对既有 Computer Use（GPT-6.1 Terra Fast）的提速倍数 |
| :--- | :--- |
| 既有 ChatGPT Computer Use（截图轮询） | `1×`（基准） |
| **Skydive — Default 档** | **`17×` 更快** |
| **Skydive — Fastest 档** | **`26×` 更快** |

### OSWorld 2.1 真实桌面任务基准

在桌面多步骤真实操作评测基准 **OSWorld 2.1**（原 OSWorld 基准体系演进版 [[P2-13]](../REFERENCES.md#p2-13)）上，官方披露的端到端对比如下 [[P1-1]](../REFERENCES.md#p1-1)：

| 执行方式 | 准确率表现 | 平均单任务耗时 | 相对提速 |
| :--- | :--- | :--- | :--- |
| 人类（报告中位数） | 人类基准 | 约 **1.6 小时**（96 分钟） | — |
| 既有 ChatGPT Computer Use（GPT-6.1 Terra） | 基线 | 约 **11 分钟** | `1×` |
| **Skydive（GPT-6.1 Terra）** | **与旧版基本持平** | 约 **2 分钟** | **超过 `5×` 更快** |

> **关键信号**：准确率持平而耗时压缩超过 5 倍，表明 Skydive 的代际跃迁主要来自**连续视听感知与低延迟流式执行架构革命**，而非单靠堆大参数规模。

---

## 1.4 底座模型（GPT-6.1 Terra）定位与 API 现状

Skydive 由 **GPT-6.1 Terra** 驱动 [[P1-1]](../REFERENCES.md#p1-1)[[P1-2]](../REFERENCES.md#p1-2)。在 GPT-6 家族中，GPT-6.1 Terra 定位于高吞吐、低成本的日常视觉推理与计算机操作主力 [[P1-4]](../REFERENCES.md#p1-4)：

- **核心基准表现**：
  - *Agents' Last Exam*（中等推理强度）：比 GPT-5.6 Terra 高 15 个百分点（成本仅约 1/3），表现与旗舰 GPT-6 Astra 持平（单 Token 价格仅约 1/10），且任务完成速度快于 GPT-6 Astra 与 GPT-6.1 Sol 超过 3 倍；
  - *MMMU-Pro*（视觉推理）：全档位超越 GPT-5.6 Terra，接近 GPT-6 Astra / GPT-6.1 Sol；
  - *Terminal-Bench 4.0*（最高推理强度）：解决率 **50.3%**（较 GPT-5.6 Terra 的 21.5% 翻倍以上）；
  - *内部幻觉基准*：低推理强度下错误率由 53.6% 降至 16.7%，最高强度降至 4.3% [[P1-4]](../REFERENCES.md#p1-4)。
- **公开 API 价格与边界**：开发者可通过标准 API 调用 `gpt-6.1-terra`（`$1` / 百万输入 Token、`$0.05` / 百万缓存输入 Token、`$5` / 百万输出 Token）[[P1-4]](../REFERENCES.md#p1-4)，但 **Skydive 专属的实时桌面视频/音频流管线与叠加层界面截至发布日暂未开放为独立公开 API**。

---

## 1.5 订阅可用性、算力额度与隐私边界

### 平台、地区与套餐可用性 [[P1-1]](../REFERENCES.md#p1-1)[[P1-5]](../REFERENCES.md#p1-5)

- **操作系统**：首发仅支持 **macOS**（ChatGPT 桌面端），Windows 版本正在推进中。
- **地区与订阅**：
  - **ChatGPT Pro**（Pro 100 / Pro 200 / Pro 500）：覆盖除欧洲经济区（EEA）、英国与瑞士以外的支持地区；
  - **ChatGPT Business Premium**：全球可用（包含 EEA、英国与瑞士）；
  - Free / Go / Plus / Business Standard 暂不可用。

### 每周共享算力额度

持续向云端流式输入桌面视频与实时音频消耗极大。Skydive 与现有 ChatGPT / Codex 共享每周额度，且**无论是执行动作还是仅开启监听状态均会计入消耗**。若将整周额度全部用于 Skydive，官方给出的估算时长如下 [[P1-1]](../REFERENCES.md#p1-1)：

| 订阅方案 | 模型速度档位 | 全部周额度用于 Skydive 的估算时长 | 单位时间消耗倍率估算 |
| :--- | :--- | :--- | :--- |
| ChatGPT Pro 100 | Default | 约 **5 小时 / 周** | `1×` |
| ChatGPT Pro 200 | Default | 约 **10 小时 / 周** | `1×` |
| ChatGPT Pro 500 | Default | 约 **25 小时 / 周** | `1×` |
| ChatGPT Pro 500 | **Fastest（专属）** | 约 **2.7 小时 / 周** | **约 `9.3×` Default 消耗** |
| Business Premium | Default | 约 **5 小时 / 周** | `1×` |

### 隐私与数据留存承诺 [[P1-1]](../REFERENCES.md#p1-1)[[P1-5]](../REFERENCES.md#p1-5)

- **不留存音视频原始流**：OpenAI 声明在任何情况下均**不存储或保留** Skydive 应用采集的屏幕图片、桌面视频流或麦克风音频。
- **安全触发例外**：仅当实时安全护栏标记存在潜在风险时，系统可能保留用户的文本提示/语音转录、屏幕内容的文本摘要以及 Skydive 的动作记录。

### 官方明确的当前局限 [[P1-1]](../REFERENCES.md#p1-1)

- **受限于外部软件响应速度**：当网页加载缓慢、本地应用预览渲染耗时或目标软件限制交互频率时，Skydive 与人类一样必须等待，无法单方面突破第三方软件自身的速度上限。
