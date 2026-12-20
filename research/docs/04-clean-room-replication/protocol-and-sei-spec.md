# 04-2. Clean-Room 线协议、双 Annex-B SEI 与状态契约规范

> 本规范为面向开源复刻的 **Clean-Room 独立协议设计**（不含任何闭源服务端端点或专有 UUID 常量），严格遵循标准 IETF WebRTC [[P2-21]](../REFERENCES.md#p2-21) 与 H.264 RTP/SEI 规范 [[P2-22]](../REFERENCES.md#p2-22)，定义从信令引导、双 SEI 字节布局到 DataChannel 流式命令与新鲜度打断的完整端云契约。

---

## 1. 传输配额与边界约束建议

为防止单帧膨胀阻塞 SCTP DataChannel 或首包信令超时，建议在网关与客户端实施对称硬配额：

| 通道 / 载荷 | 建议硬上限 | 说明 |
| :--- | :--- | :--- |
| 单次 HTTP SDP + Bootstrap Offer | `≤ 10 MiB`（Bootstrap `≤ 8 MiB`） | 允许首包携带增量状态快照实现秒级恢复 |
| 初始 `state_snapshot` | `≤ 7 MiB` | 超出部分标记为 `deferred_tasks / deferred_files` 懒加载 |
| 文本 `context` | `≤ 32 KiB` | 轻量环境提示与显式坐标换算声明 |
| 单条 DataChannel / 历史分片帧 | `≤ 64 KiB`（`65,536 B`） | 契合 SCTP DataChannel 安全消息上限，大更新自动拆片 |
| 单次 `input.text.append` | `≤ 8 KiB` | 防止用户输入阻塞流式控制通道 |
| 单个多媒体附件块 | 本地库 `≤ 8 MiB` / 协议 `≤ 32 MiB` | 按 `64 KiB` 分片回传 |
| 独立叠加画布数量 | `≤ 32` | 避免过多透明金属窗口拖垮合成器 |

---

## 2. 双独立 H.264 Annex-B SEI NALU 字节规范

在每一帧 H.264 编码输出前插入**两条独立的 Annex-B SEI NALU**（各含起始码 `00 00 00 01 06`、标准 `payloadType = 0x05` User Data Unregistered、RBSP 防竞争转义 `00 00 00..03 → 00 00 03 xx` 及尾字节 `0x80`），使用开源项目自定义的 16 字节 UUID（如 RFC 4122 v4/v5 独立生成）：

### NALU #1：帧时序元数据（`42 B` 未转义 RBSP）
| 字节偏移 | 长度 | 类型（Big-Endian） | 字段含义 |
| :--- | :--- | :--- | :--- |
| `0..1` | 2 B | `u8, u8` | `0x05`（User Data Unregistered）, `0x28`（负载长度 40 B） |
| `2..17` | 16 B | `bytes` | 自定义时序 UUID（例如 `CUSTOM_TIME_SEI_UUID`） |
| `18..25` | 8 B | `u64` | **`ntp_pts`**：基于系统 `CLOCK_REALTIME` 与帧 `pts - hostNow` 换算的 64-bit NTP 时间戳（高 32 位秒 + 低 32 位小数） |
| `26..33` | 8 B | `u64` | **`submit_mono_us`**：相对进程单调时钟原点 `baseHostTime` 的提交微秒数 |
| `34..41` | 8 B | `i64` | **`display_time_us`**：来自屏幕采集框架的实际显示时间戳（相对 `baseHostTime` 微秒；缺失时写入哨兵 `Int64.min = 0x8000_0000_0000_0000`） |

### NALU #2：视口与光标快照（`28 B` 未转义 RBSP，有视口快照时追加）
| 字节偏移 | 长度 | 类型（Big-Endian） | 字段含义 |
| :--- | :--- | :--- | :--- |
| `0..1` | 2 B | `u8, u8` | `0x05`, `0x1A`（负载长度 26 B） |
| `2..17` | 16 B | `bytes` | 自定义视口 UUID（例如 `CUSTOM_VIEW_SEI_UUID`） |
| `18` | 1 B | `u8` | **`view`**：`1..255`，1-based 当前主视图活动显示器索引 |
| `19` | 1 B | `u8` | **`cursor`**：光标命中的显示器索引 `1..255`；若光标未命中任何屏或越界，则字节 `19..27` 全部填 `0x00` |
| `20..23` | 4 B | `i32` | **`cursor_x`**：经屏幕边界钳制的全局桌面逻辑点 `x`（可为负） |
| `24..27` | 4 B | `i32` | **`cursor_y`**：经屏幕边界钳制的全局桌面逻辑点 `y`（可为负） |

---

## 3. 会话引导结构（Clean-Room Bootstrap Schema）

客户端完成非 Trickle ICE 收集（`20 ms` 周期轮询至 `.complete`）后，通过单次 HTTPS POST 向自建网关交换 SDP Answer：

```jsonc
{
  "session": {
    "protocol_version": "cleanroom-duplex-v1",
    "model": "<optional-tier-or-slug>",
    "context": "<= 32 KiB 初始上下文与双坐标换算声明>",
    "frame_telemetry": true,
    "submission_id": "<uuid>",
    "history": {
      "id": "<uuid>",
      "number": 1,
      "resume": true,
      "retention_days": 30,
      "last_item_sequence": 42
    },
    "state_checkpoint": { "revision": 12, "last_update_id": "<uuid>" },
    "state_snapshot": {
      "version": 1,
      "revision": 12,
      "next_task_id": 5,
      "tasks": [],
      "files": [],
      "items": [],
      "deferred_tasks": { "ids": [], "wire_bytes": 0 },
      "deferred_files": []
    },
    "computer": {
      "platform": "macos",
      "reasoning_effort": "none|xlow|low|medium|high|xhigh|2xhigh|3xhigh|max",
      "command_extensions": ["confirm", "hangup"],
      "timing": {
        "sleep_mode": "elapsed_credit",
        "client_monotonic": true,
        "client_action_freshness": true
      },
      "keyboard": {
        "keys": ["f1", "...", "f20", "help"],
        "symbolic_hotkeys": ["space_left", "space_right"]
      },
      "drawing": {
        "supported": ["canvas", "canvas.list", "ink", "annotations.clear"]
      },
      "previews": ["label_text"],
      "inspect": true
    }
  },
  "transport": {
    "type": "offer",
    "sdp": "<full non-trickle SDP offer>"
  }
}
```

---

## 4. DataChannel 双向事件契约

### 4.1 Gateway → Client
| 事件 `type` | 核心字段 | 状态机职责 |
| :--- | :--- | :--- |
| `session.created` | `session_id`, `state_revision`, `window_index` | 确认会话建立；`window_index` 递增标识服务端触发新一轮 Compaction 窗口 |
| `input.accepted` | `client_event_id`, `submission_id` | 确认用户文本/语音提交已进入推理输入管线 |
| `computer.commands` | 严增 `batch_seq`, `updates: [{op: "begin"|"delta"|"ready"|"cancelled", command_id, input_video_capture_ntp_ms?, command?, command_type?, append?, points?, preview?}]` | 驱动客户端 `actions` 队列顺序执行、流式 `LiveTyping` 与 `ink/label` 增量渲染 |
| `computer.inspect.started` | `input_video_capture_ntp_ms` | 通知客户端按 `≤ 2,048` tiles 规划并发送高分辨率视察帧 |
| `computer.safety.started` / `finished` | `check_id`, `outcome: allowed|blocked|cancelled|unavailable`, `explanation?` | 同步/异步安全审查结果回调，驱动前端安全确认/覆盖卡片 |
| `telemetry.frame` | `frame_id`, `input_video_capture_ntp_ms`, `metrics: {service, engine}` | 端到端时延全链路打点，用于性能监控与背压诊断 |
| `memory.update` | `TaskStateMutation`（乐观锁 `base_revision`）或 `64 KiB` 分片 `chunk` | 驱动客户端 `writes` 队列异步更新本地 SQLite 密文镜像 |
| `memory.history.request` / `memory.attachment.*` | 分页或附件 ID 请求 | 懒加载超出首包快照预算的历史条目与密封附件 |

### 4.2 Client → Gateway
| 事件 `type` | 核心字段 | 状态机职责 |
| :--- | :--- | :--- |
| `input.text.append` | `client_event_id`, `text`（`≤ 8 KiB`） | 会话内实时追加用户文字引导/纠偏 |
| `computer.command.results` | `results: [{command_id, status, timestamp?, code?("stale_context"|"review_cancelled"|...), output?}]`, `held_modifiers?` | 回传每条指令执行结果、客户端单调完成时刻与当前模型按住的修饰键 |
| `computer.input.nack` | `nack: "NACK user-input scope=<pointer|keyboard|all> since=<ts> latest=<ts>"`, `held_modifiers?` | 物理用户打断即时通知；网关收到后立即 `CancelInFlight` 中止在途生成并推进新鲜度边界 |
| `audio_clear` | `{"type": "audio_clear"}` | 原子丢弃网关侧尚未消费的陈旧上行音频缓冲 |
| `telemetry.report` | `records: [{type: "startup"|"first_accepted_token"|"command"|"guardian", observed_at_ntp_ms, data}]` | 上报客户端侧实测延迟闭环指标 |
| `memory.history.page` / `memory.attachment.chunk` | 分页记录或 `64 KiB` 密文分片 | 响应网关懒加载回拉请求 |

---

## 5. 新鲜度校验与 `elapsed_credit` 时序一致性契约

1. **动作新鲜度防过期（`stale_context`）**：每条下发动作携带其决策所依赖的画面帧捕获时间戳 `input_video_capture_ntp_ms`。若客户端在该时刻之后发生了物理用户打断或切屏（`DisplayFrameFence`），客户端直接拒绝执行该动作并回报 `status: skipped, code: stale_context`，杜绝“打断后仍点到旧界面”。
2. **睡眠耗时自动抵扣（`elapsed_credit`）**：当模型因等待网页加载输出 `sleep 500ms` 时，若该指令从画面捕获到抵达客户端已历经 `220 ms` 端到端传输与推理延迟，客户端在 `elapsed_credit` 模式下仅实际休眠剩余的 `280 ms`，避免叠加无谓等待。
