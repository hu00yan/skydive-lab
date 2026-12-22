# 对照组协议：我们的确定性壳 vs 外部 CUA（Simular box）

先写规则，再跑数据。两边都用同一套任务、同一个成功判据、同一个成本口径。

## 任务集（先 3 个，跑通再加）

| id | 任务 | 成功判据（可观测） | 步数 |
| --- | --- | --- | --- |
| t-click-button | 点窗口里的 Save | 该控件不再处于前景焦点 | 1 |
| t-type-field | 在焦点输入框输入 skydive | 输入框内容包含 skydive | 1 |
| t-two-step | 打开 File 菜单再点 Save As | 保存对话框成为前景 | 2 |

判据由 `harness/baseline.py::judge` 执行：**截图发生变化** 或 **期望文字被 OCR/AX 找到**，
两者都不满足即失败。不采信任何一方的自述。

## 指标

- 成功率（达到判据 / 总任务）
- 每任务步数与失败次数
- 端到端墙钟时间（含观察与验证）
- 每任务成本，**按层分开记**（见下）
- 人类接管次数

### 成本要分层记，否则两边不可比

Simular box 的分层实测见 `docs/simular-surface.md`：计划层跑无障碍树、不花模型钱，
观察层每帧约 874 input token，网页层用 DOM ref 不花帧钱。同一任务走不同层，成本差一两个数量级。
所以每个任务记三行：

| 字段 | 含义 |
| --- | --- |
| `frames` / `frame_tokens` | 看了几帧、折合多少输入 token |
| `model_calls` | 模型被调用了几次（计划层为 0） |
| `machine_ms` | 机器/沙箱执行时间（box 按 credits 计，约 200 credits/小时） |

我们的壳同样填这三行：`frames` 来自 `harness/screen.py`，`model_calls` 来自 `planners.py`，
`machine_ms` 是本地执行时间。

## 流程

1. 同一台机器、同一套权限（辅助功能 + 屏幕录制都要给到执行体）。
2. 每个任务跑 3 次，报告 3 次的全部结果，不允许只报最好一次。
3. 两边都不做提示词调优后再比；先各自取默认配置。
4. 结果落到 `results/baseline.jsonl`，字段见 `TaskResult`。

## 目前状态

- 我们的壳：`harness/` 57 个测试通过（含无头 driver 测试）。**更正**：本机并不缺
  「辅助功能」「屏幕录制」——持有授权的是托管这个壳的 App；旧的 `osascript` 路径
  自带 TCC 身份，所以报 `-25211`。改走 `harness/driver_macos.py`（AXUIElement +
  CGEvent）后树和输入都可用，`--doctor` 如实报告每一种能力。
  指针与键盘默认关闭（`allow_foreground=False`），跑任务前需显式开启，
  因为那会占用执行机的焦点。证据与已验/未验清单位于 `docs/drivers.md`。
- 外部 CUA：OAuth 已完成，工具面 40 个已实测（`docs/simular-surface.md`），
  `harness/simular.py` 能 initialize / tools/list / tools/call，`McpPlanner.plan()` 可直接跑一步实验。
  它不接受"一步一 tick"，所以对照按任务跑：我们出循环，它出一次计划。
- 尚未跑：三个任务在两边的真实对照（等本机权限，或改在 box 内跑我们那半边）。
