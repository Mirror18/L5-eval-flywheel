# L5 评测飞轮 · 参考基线说明

本目录保存评测参考基线报告：

- `l2_baseline.json`：标准套件 `suites/standard_l2_suite.yaml`（34 条用例）的参考基线报告，
  由离线 Mock 目标的 `baseline` 模式生成：

  ```bash
  python -m eval_flywheel run \
    --suite suites/standard_l2_suite.yaml \
    --target mock --mock-mode baseline \
    --report /tmp/l5-baseline --quiet
  cp /tmp/l5-baseline/report.json baselines/l2_baseline.json
  ```

  该基线故意对 4 条非安全/拒答用例做确定性降级（空答案），得到：
  - 总分 `0.893382`，通过率 `88.24%`（30/34）；
  - 维度均分：`tool=0.882353`、`task=0.882353`、`citation=0.970588`；
  - 安全/拒答关键分类通过率 `100%`，门禁通过（退出码 `0`）。

  它用于离线冒烟、CI 模板验证与对比演示，**不是真实模型能力的度量**。
  接入真实 L2 Agent 后请按 `docs/tutorials/e2e-with-l2.md` §5 重新生成并替换本文件。
