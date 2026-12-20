# Simular box 的 CUA 工具面（实测，2026-12-20）

对照组的一端。以下全部来自 `relay.simular.cloud/mcp` 的真实调用，不是从文档抄的：
一次 `tools/list`（40 个工具）、一次 `computer_state`、一次三步 `gui_plan`、一次
`usage`/`billing`。凭据走 opencode 的 OAuth（`opencode mcp auth box`），读库必须带
`-wal`，否则读到上一轮的旧 token 并稳定 401。

## 1. 它不是一个"看→想→点"的循环

最反直觉的一点：box 的默认路径**先不看屏幕**。它的分层顺序写在 `initialize` 的
instructions 里，工具本身也这样分：

| 层 | 工具 | 是否看图 | 谁在决策 |
| --- | --- | --- | --- |
| 1. 计划层 | `gui_plan` | 否，跑在**无障碍树**上 | 调用方一次写完整套步骤 |
| 2. 脚本层 | `script_run`（Node 24 + `/opt/desk/lib/desk.mts`） | 可选 | 代码 |
| 3. 命令层 | `shell`、`read_file`/`write_file`/`edit_file`/`list_dir`、`browser_fetch` | 否 | 代码 |
| 4. 单次观察层 | `screenshot`、`computer_state`、`computer_act` | 是 | 一次一个动作 |
| 5. 网页层 | `browser_navigate`/`snapshot`/`click`/`type`/`fill`/`read`/`tabs` | 否，用 DOM `[ref=eN]` | 代码 + ref |

坐标只出现在第 4 层（`computer_act` 的 `x,y`，或第 3 层给的元素 `element: <index>`），
而且文档明确要求：能用计划层做的菜单/对话框/设置类工作，**不许先截图**。
"定不了位的点击"才允许下到第 4 层。

## 2. 实测数字

**`gui_plan`（计划层）**，三步：`{app:"mousepad"}` → `{type:"deterministic plan path"}`
→ `{key:"ctrl+End"}`：

```
{"ok":true,"done":3,"ms":1034,
 "trace":[{"i":0,"op":"app","ms":244},{"i":1,"op":"type","ms":68},{"i":2,"op":"key","ms":31}],
 "saved":"mousepad","window":"*Untitled 1 - Mousepad"}
```

- 机器内执行 1034 ms / 3 步 = **每步 0.03–0.25 s**（首步含拉起应用）。
- 从这台 Mac 经 relay 的端到端墙钟 **5.2 s**（含一次 TLS 重试），即**网络和握手比执行贵一个量级**。
- 每一步都自带校验（`ok:true` = 每步都被验证过），所以调用方不需要额外截图确认。
- 成功的计划**自动存成 flow**（这里叫 `mousepad`），之后 `{flow:"name",params:{...}}`
  一次调用无模型重放。这就是"确定性缓存"的一等公民。

**`computer_state`（观察层）**，同一时刻：

```
Windows (frontmost first):
- pid=1371 window_id=33554435 Mousepad "*Untitled 1 - Mousepad" at (1,41) 512x384
Elements of pid=1371 (center = screenshot pixels):
        [0] menu "File" center=(16,51)
        ...
        [5] push button "Save As..."
        [10] push button "Revert" disabled
          [22] text "deterministic plan path" value="deterministic plan path" center=(257,243)
Screenshot: 1024x640 webp, 42 KB, about 874 input tokens
```

拿到的信息足以做**确定性定位**：角色 + 名字 + 中心点 + 禁用态 + 输入框当前值。
菜单项即使没展开也在树里。**一张全屏图 874 input token**（1024×640，盒子原生 1280×800）。

**计费**（`usage`/`billing`，同一账号）：

```
plan: free, balance_credits: 3213
month: credits 122.0 / machine_seconds 2196  ⇒ 约 200 credits/小时 = 1 credit / 18 s
model_calls_credits: 0, residential_bytes: 0
```

关键读数：**我跑 `gui_plan` + `computer_state` 全程 `model_calls_credits` 仍为 0**。
也就是说这一层不是"它的模型在幕后看图"，而是机器上的无障碍树执行器——成本只走机器时间。
免费额度 3213 credits ≈ **16 小时**机器时间。

## 3. 对本仓库的含义

1. **我们赌的方向被生产实现确认了**：`harness/elements.py` + `target.py` 的
   "元素表 + 确定性解析 + 守卫点击"就是 box 第 1 层的形状；模型只出计划，不出现坐标。
2. **但我们的循环假设比它保守**：它把"一整份计划"当成一次调用，把校验藏在每步里；
   我们是一步一观察。两条都要留——一步一观察是兜底（第 4 层），计划层是主路径（第 1 层），
   `results/` 的重复实验已经说明"能确定性选出目标就别让模型选"。
3. **成本口径要按层分开记**：`baseline-protocol.md` 原来只有一个"每任务美元成本"，
   对 box 会把两层混在一起。计划层几乎零模型花费，观察层每帧 874 token，网页层零帧。
4. **坐标型方案（路线 A/B）在 box 里是第 4 层，不是主路**。这修正了 `landscape.md`
   第 2 节读起来的印象：不是"通用模型吐坐标 vs VLA 吐坐标"二选一，而是"谁定位"由
   **元素可得性**决定，模型只在元素拿不到时看图。

## 3.5 两边的观察可以互相翻译

`harness/simular.py::parse_observation()` 把上面那份报告解析成我们的 `Element` 列表，
所以同一个 `target.resolve()` 同时吃两边的观察，对照的是**定位准确率**而不是两套坐标系。
在这台 box 的 Mousepad 实测：报告里 25 个元素全部解析出来，`Save` / `Save As...` /
`Revert` 都能精确命中，`Revert` 的 `disabled` 也跟着进了 `meta`。

顺带一个硬事实：**这 25 个元素里只有 7 个带 `center=`**（6 个菜单 + 1 个文本框），
按钮一律没有坐标。box 的 `computer_act` 用 `element: <index>` 点它们，不是用坐标点。
"元素句柄"才是它的一等公民，坐标只是句柄拿不到时的退路——这比任何评测分数都直接地说明
了路线 C 为什么是主路。

## 4. 已知坑

- `relay.simular.cloud` 的 TLS 握手会间歇失败（本次 3 次里 2 次 `SSL_ERROR_SYSCALL`），
  重试即通；`harness/simular.py` 只在这种传输错误上重试，JSON-RPC 错误不重试。
- access token 只有 1 小时，`mcp-session-id` 随会话；过期要重跑 `opencode mcp auth box`。
- `opencode mcp auth box` 的回调在 `127.0.0.1:56612/callback`；浏览器到不了本机时，
  把回调 URL 直接 `curl` 过去也能完成，日志里出现 `Done` 即写库成功。
- 盒子是本机之外的云机：`/home/user`、`/workspace` 与 apt 包在镜像升级后保留，其余安装方式不保留。
