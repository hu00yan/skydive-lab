# 混合策略真机三臂对照（2026-12-23）

代码：`harness/policy.py`（三种后端的同一个契约）、`experiments/hybrid_live.py`
（八步真机脚本）、`harness/tests/test_policy.py`（14 个无模型测试）。
数据：`results/hybrid-live.json`（最后一次背靠背三臂跑，23:26）。
表格、预登记对照、排除的格子和没测的东西见 `docs/benchmarks.md` 同日同名小节。

八步脚本：`te_focus` / `te_type` / `te_second_checkbox` / `te_leftmost_checkbox` /
`te_smallest_button` / `finder_file` / `finder_share` / `finder_listview`。

一句话：几何 0.2 ms、0 px（剪枝器），语义 0.3 s、0 px（端侧模型），
混合在同一份脚本上落地 5/7（剪枝器单独 2/7、模型单独 3/7）；
两格漏在模型 51 个候选 id 的窗口外，一格因真值并列被排除。
