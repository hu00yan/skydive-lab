# harness —— 确定性优先的桌面执行壳

这条壳的顺序是固定的，也是它存在的理由：

```
observe()   无障碍树（osascript）  →  失败则截图 + tesseract OCR
resolve()   精确 / 前缀 / 模糊，代码与 AX 命中永远压过模型
prune()     关系型指令（较小的 / 左边那个 / 第二个）在树里算；说不清就交回模型
act()       osascript 点击 / 输入；默认 dry-run
verify()    截图哈希变化，或期望文字出现
escalate()  失败两次即停，交回人类
```

模型只做两件事：给出"下一步要动哪个东西"的描述，以及在候选有歧义时**从已有候选里挑一个**。
`prune()` 不是模型层：`harness/prune.py` 用 bbox 和标签把"较小的 / 最左边的 / 第二个 /
不是 Cancel 的那个"算成一个元素（`AgentLoop(..., prune=True)` 打开，默认关闭），
算不出唯一解时返回 `resolved=False` 和理由，这时才轮到模型。
证据见 `results/relational-pruner.md`。
坐标永远来自 `Element` 的 bbox，模型自报的点只要不在候选框内就被丢弃
（`harness.loop.guarded_click_from_model`）。

```bash
python3 -m harness.cli --doctor                                    # 这台机器此刻能做什么
python3 -m harness.cli --task "click save" --steps "Save,Email"    # dry-run
python3 -m harness.cli --task probe --observe-only                 # 看当前屏幕能识别到什么
python3 -m harness.cli --window Calculator --observe-only          # 只读一个窗口，不抢焦点
python3 -m harness.cli --foreground --task "click save" --live     # 真的点（需显式开启）
python3 -m unittest discover -s harness/tests -t . -v              # 57 个测试，无 GUI
```

## 驱动（driver）

`harness/driver.py` 是平台缝：`capabilities / capture / elements / act`，
`act` 的动词是 `click | press | focus | type | key | scroll | open`。

- `driver_macos.py`：只用 `ctypes`。AXUIElement 读树，CGEvent 发点击与按键，
  `screencapture -l` 单窗口截图，`AXPress` 走无障碍动作（不碰指针，后台窗口也行）。
- `driver_windows.py`：同一接口。`SendInput` 写了但没在 Windows 上跑过，
  UI Automation 只有计划，`capabilities()` 直接报 `verified: False`。
- `FakeDriver`：测试用的无头后端，`harness/tests/test_driver.py` 全靠它。

默认 `allow_foreground=False`：读树、抓窗口随时可以，移动指针和打字必须显式
`--foreground` 打开，否则 `capabilities().input` 是 `False`，动词直接拒绝。
细节与已验/未验清单见 `docs/drivers.md`。

## 权限

- `observe` 的无障碍分支需要「辅助功能」权限；`ocr` 分支需要「屏幕录制」权限。
- 两者都没有时元素列表为空，`--observe-only` 会如实返回 `elements: []`——这不是 bug，
  是这台机器当前的状态。
- `--live` 会真的移动鼠标，默认关闭。

## 外部对照组

`planners.McpPlanner` + `simular.SimularClient` 接的是 `relay.simular.cloud/mcp`
（Simular 的 CUA，工具面见 `docs/simular-surface.md`）。先 `opencode mcp auth box` 做一次
OAuth，token 二选一：`simular.token_from_opencode_db()`（直接读库，必须带 WAL）或
`SIMULAR_MCP_TOKEN`。没有 token 时明确报错，而不是假装模型失败。

它不接受"一步一 tick"：`plan(steps)` 一次跑完整份无障碍树计划，`observe()` 拿一次观察。
`simular.parse_observation()` 把它的观察报告转成我们的 `Element` 列表，于是同一个
`target.resolve()` 可以同时吃两边的观察——对照的是**定位**，不是两套坐标系。

## 采集与变化检测（`skyfall_capture`）

`harness/skyfall_capture.py` 驱动 `harness/skyfall_capture.swift`（ScreenCaptureKit `SCStream`，
32 px tile luma diff），首次使用时用 `swiftc` 编译到 `~/.capy/work/skyfall-capture/bin/`。
它输出带 epoch 时间戳、bbox 和 tile 计数的变化事件，供决策层订阅而不是轮询。

```python
from harness.skyfall_capture import CaptureStream
with CaptureStream(fps=60, min_ratio=0.02) as stream:
    for event in stream.events():
        print(event.t_wall, event.bbox, event.changed_tiles)
```

```bash
python3 -m harness.skyfall_capture --fps 60 --max-seconds 10          # 只打印事件
python3 -m unittest harness.tests.test_skyfall_capture -v             # 假 helper，无需权限
```

实测（M1 Pro 3024×1964，2026-12-25，详见 `results/capture-bench.md`）：capture p50 0.1–0.26 ms，
diff p50 0.6 ms / p95 2.6–3.2 ms，60 fps 流上翻转→事件反应 p50 18.8 ms / p95 24.7 ms，
事件速率上限 48.2/s（受实际 54 fps 帧率限制），CPU：60 fps 静止 7.3%、4 fps 静止 1.5%。
静止屏幕上 `min_ratio=0` 仍会有菜单栏时钟等单 tile 抖动（~2–3 事件/s），决策层应用 `min_ratio>=0.02` 去抖。

## 视觉兜底（`skyfall_vision`）

树里没有带标签的元素（画布、图片预览、游戏）且策略拒绝时，`VisionFallback` 截目标窗口、
问视觉定位器要一个点，再把点包成 `Element` 交给 `SkyfallLoop`——门控、act、verify 仍是循环的。
树里有标签的拒绝原样放行，不送视觉。免费路线是端侧 Gemma 4 E2B（litert venv 的视觉后端），
无需 API key、0 token；`StubGrounder` / `StubGrabber` 供测试和无视觉模型的机器使用。

```bash
python3 -m harness.skyfall_vision --selftest                 # 离线 stub，无屏无模型
~/.capy/work/skyfall-eval/venv-litert/bin/python -m harness.skyfall_vision \
    --measure --app TextEdit --target "the word Save" --repeats 5   # 活体计时（需持 screen.lock）
python3 -m unittest harness.tests.test_skyfall_vision -v      # 22 个测试
```

实测（2026-12-25，详见 `results/vision-fallback.md`）：引擎加载 9.5 s 一次性；每步兜底
capture p50 193 ms + ground call 稳态 p50 1303 ms ≈ **1.50 s/步**（首次调用 2.68 s）；
窗口截图与 AX frame 的尺度不符（缩略图）会被 `WindowGrabber` 拒绝而不是拿去定位。
