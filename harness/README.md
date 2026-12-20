# harness —— 确定性优先的桌面执行壳

这条壳的顺序是固定的，也是它存在的理由：

```
observe()   无障碍树（osascript）  →  失败则截图 + tesseract OCR
resolve()   精确 / 前缀 / 模糊，代码与 AX 命中永远压过模型
act()       osascript 点击 / 输入；默认 dry-run
verify()    截图哈希变化，或期望文字出现
escalate()  失败两次即停，交回人类
```

模型只做两件事：给出"下一步要动哪个东西"的描述，以及在候选有歧义时**从已有候选里挑一个**。
坐标永远来自 `Element` 的 bbox，模型自报的点只要不在候选框内就被丢弃
（`harness.loop.guarded_click_from_model`）。

```bash
python3 -m harness.cli --task "click save" --steps "Save,Email"   # dry-run
python3 -m harness.cli --task probe --observe-only                # 看当前屏幕能识别到什么
python3 -m harness.cli --task "click save" --live                 # 真的点
python3 -m unittest discover -s harness/tests -t . -v             # 25 个测试
```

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
