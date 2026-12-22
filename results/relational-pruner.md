# 实验 4：确定性关系剪枝——"两个红按钮点较小的"到底是谁的问题

2026-12-23 · 24 道无模型关系题 + 14 格对手基准回放 + 15 次真实免费模型调用 ·
**$0**

```bash
python3 experiments/relational_pruner.py --budget-seconds 900          # 全部
python3 experiments/relational_pruner.py --only coverage              # 不联网
python3 experiments/relational_pruner.py --only replay                # 不联网
```

代码：`harness/prune.py`（新增）、`harness/tests/test_prune.py`（32 个测试）、
`harness/loop.py` 里新增的 `prune=` 开关（默认关闭）。
数据：`results/relational-pruner.json`。

---

## 一、先量尺子：上一轮的 0/14 里，"较小"是谁定的

上一轮免费模型基准的结论是"关系型选择 14 次 0 次点对，误差等于两个按钮间距，全部点了大的那个"。
这次先把 `scene_d` 的像素量了一遍：

| 按钮 | 位置 | 尺寸 | 面积 | 谁更小 |
| --- | --- | --- | ---: | --- |
| 被标成 "small" 的 | (198,200) | 98×96 | **9,408 px²** | 宽度更小、**面积更大** |
| 被标成 "big" 的 | (898,598) | 150×50 | 7,500 px² | 宽度更大、**面积更小** |

也就是说：**这两个红方块没有一个维度上是同时小的**，98×96 更窄但更高。按面积算，
"较小"的是基准图里标成 "big" 的那一个；按宽度算，是标成 "small" 的那一个。
指令 "click the smaller of the two red buttons" 在这张图上没有唯一解。

把基准自己的 14 格（14 次有回答案的调用）拿来和老实的坐标比：

| 对照点 | 落在 40 px 内的次数 | 中位误差 |
| --- | ---: | ---: |
| 基准图标的"答案" (247,248)，即面积较大的那个 | **0/14** | 约 750 px |
| 剪枝器的答案 (973,623)，即面积较小的那个 | **13/14** | 8.5 px |

2048 预算下 4 个模型点到的是 (973,620)/(972,622)/(972,626)/(973,624)——离那个按钮中心
**1–4 px**。模型不是"没定位到"，它们**准确地定位了另一个按钮**。

所以上一轮的 0/14 不能当作"免费模型不会比较"的证据：那一格没有定义好的答案，
模型一致地选了面积更小的那个，是标签选了另一个。这一条同时解释了为什么加预算治不好——
它本来就不是能力问题。

剪枝器对这种情况的处理方式是：**给出答案，但把不确定性写在脸上**。

```
certain / assumed -> 按面积取较小 = (973,623)
note: area picks 150x50, but 98x96 is narrower and taller: "smaller" has two readings here
```

`confidence="assumed"` 就是给调用方看的：要么接受面积语义，要么升级到模型/人。

## 二、剪枝器能力：24 道关系题，零模型调用

| 类别 | 题数 | 判对 | 判错 | 正确拒绝 |
| --- | ---: | ---: | ---: | ---: |
| 比较级（smaller/larger、左/右/上/下、最近的） | 8 | 8 | 0 | — |
| 最高级（最小、最宽、标签最长、第二小） | 4 | 4 | 0 | — |
| 否定（不是 Cancel、不是较小那个） | 2 | 2 | 0 | — |
| 计数（第三个、左起第二个、最后一个） | 3 | 3 | 0 | — |
| 单选题（只有一个红按钮） | 1 | 1 | 0 | — |
| **本来就说不清的** | 6 | — | 0 | **6** |
| 合计 | **24** | **18** | **0** | **6** |

6 道"正确拒绝"分别是：两个红按钮只说 "click the red button"、三个红按钮同样说法、
两个一样大的按钮问"较小"、树上没有蓝色按钮、树里根本没有颜色却要求"不是红色的那个"、
以及"除了 Approve 任意一个"（剩两个，仍然没说是哪个）。

最后两条是刻意设计的：**能删的只有正向条件，否定条件验证不了就必须拒绝**——
把"不是红色的那个"当成没说过，就等于点了人家明确排除的那个。

## 三、门禁前后：同一个模型、同一张图

`group/test`（Magpie 网关自带的零成本视觉端点）是这次唯一还有额度的免费视觉模型，
四个场景 × 三档预算，两臂用同一张图、同一句 prompt、同一个 40 px 判据：

| 场景 | 指令 | 模型单独 | 门禁后 | 门禁后模型调用 |
| --- | --- | --- | --- | ---: |
| scene_a（非关系，对照） | Click the red button. | 2/3 | **3/3**（0.0 px） | 0 |
| scene_e（可判定的两按钮） | …the smaller of the two red buttons | 2/3 | **3/3**（0.0 px） | 0 |
| scene_f（三按钮数第二个） | the second red button from the left | 3/3 | **3/3**（0.0 px） | 0 |
| scene_g（说不清的三按钮） | Click the red button. | — | 剪枝器拒绝 | **3/3 都问了模型** |

- 模型单独那一臂的两次失手都在 256 预算：scene_a 77.5 px、scene_e 44.4 px（判据 40 px）。
  768/2048 下是 0–6 px，和上一轮的单目标结论一致。
- 门禁后 9/9 全对、**0 次模型调用**、误差 0.0 px——因为坐标不再是猜的，是从树里算的。
- scene_g 那一行是这张表里最重要的一行：剪枝器不知道选哪个，**门禁照样把模型叫了出来**，
  三次都叫了，模型的点也都落进了三个按钮之一。门禁不是"拒绝干活"。

## 四、免费的额度今天用完了（记录，不是结论）

这次本来要跑 5 个免费视觉模型 × 3 档预算。运行中 51/75 格返回
`HTTP 429 Too Many Requests`，先当成模型不行是错的——那是测量故障。加退避重跑后确认了原因：

| 模型 | 现在的结果 |
| --- | --- |
| `group/test` | 正常，本实验第三部分就是它 |
| `opencode-zen-free/deepseek-v4.1-flash-free` | `Free usage limit reached`（今日额度已用完，上午那轮 86 次调用用掉的） |
| `opencode-zen-free/subq-savant-1.4-free` | 同上 |
| `opencode-zen-free/mimo-v2.6-flash-free` | 同上 |
| `opencode-zen-free/hy4-flash-free` | 同上 |
| `PrimeIntellect/INTELLECT-4-free` | 无视觉：`can't see images`（只能进规划环） |

所以第三部分的样本是 n=3×3（不是 5 模型 × 3 档 × 3 场景），额度恢复后
`--models` 换个列表就能补齐，命令不变。

## 五、怎么用

```python
from harness import prune

pruned = prune.rank("Click the smaller of the two red buttons.", elements)
if pruned.resolved:
    click(pruned.target.cx, pruned.target.cy)
else:
    model.choose(pruned.reason)          # 只在剪枝器说不清时才问
```

回路里已经接好，默认关闭：

```python
AgentLoop(observe, planner, prune=True)               # 树先决定，模型只在拒绝时被问
AgentLoop(observe, planner, prune=True,
          prune_min_confidence="certain")             # 连 assumed 也不要
```

## 六、局限

- 24 道题是我写的合成树，覆盖的是四类关系，不是真实界面的分布；
  真实 AX 树里 role 词形（`AXButton`、`menu item`）和标签噪声会多得多。
- **面积是"较小/较大"的语义选择**。这是文档化的约定，不是唯一正确的读法；
  两条轴不一致时 `confidence=assumed` 就是用来暴露这件事的。
- 颜色只在树里带 `meta["color"/"fill"/"bg"]` 时才是事实。真实 AX 树通常没有颜色，
  这时正向颜色条件会被丢掉并标记 `assumed`，但否定颜色条件直接拒绝——这是有意的。
- "第几个"按阅读顺序（先按行分桶，再按 x），桶的容差是 `min(h)/2`。两列表单里合理，
  自由画布上会失真。
- 每个格子 n=1，只能回答"这一类行不行"，不能排名。
