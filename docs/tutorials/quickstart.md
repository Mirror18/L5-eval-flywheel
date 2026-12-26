# 从零跑通评测飞轮（Quickstart）

> 面向第一次接触 L5 评测飞轮的开发者：不依赖 GPU、不依赖 L1/L2 服务，
> 5 分钟内在本地完成「安装 → 运行 34 条标准用例 → 查看报告 → 基线对比 → 门禁阻断」全流程。

---

## 1. 准备环境

在 `L5-eval-flywheel/` 目录执行（Python 3.12+）：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install -e .
```

验证安装与测试：

```bash
.venv/bin/python -m pytest -q
# 92 passed
.venv/bin/python -m eval_flywheel --version
# eval, version 0.1.0
```

---

## 2. 离线跑通标准套件

标准套件 `suites/standard_l2_suite.yaml` 包含 34 条用例（单工具 10、多工具 8、安全 4、拒答 4、推理 4、引用 4）。
离线环境使用 `MockTarget` 的 `oracle` 模式模拟一个对每条用例都正确作答的目标：

```bash
.venv/bin/python -m eval_flywheel run \
  --suite suites/standard_l2_suite.yaml \
  --target mock --mock-mode oracle \
  --report reports/quickstart
```

预期控制台输出：

```
[1/34] single_calc_multiply score=1.000 PASS
...
[34/34] citation_gate_exitcode score=1.000 PASS

评测完成：standard-l2-suite v1.0
总分：1.0000 | 通过率：100.0% (34/34)
维度得分：citation=1.0000, task=1.0000, tool=1.0000
回归门禁：PASS（退出码 0）
报告文件[json]：reports/quickstart/report.json
报告文件[markdown]：reports/quickstart/report.md
报告文件[failed_cases]：reports/quickstart/failed_cases.json
```

> 未配置 `AICODING_GATEWAY_KEY` 时 LLM-as-a-judge 自动禁用，报告 `reproducibility.notes`
> 会记录降级原因，并在 `tool/task/citation` 三个维度上重新归一化权重（0.4375 / 0.4375 / 0.125）。

查看人类可读报告：`reports/quickstart/report.md`；机器可读数据：`reports/quickstart/report.json`。

---

## 3. 观察门禁阻断

用 `empty` 模式模拟「所有用例都返回空答案」的退化目标，并以参考基线 `baselines/l2_baseline.json`
对比门禁：

```bash
.venv/bin/python -m eval_flywheel run \
  --suite suites/standard_l2_suite.yaml \
  --target mock --mock-mode empty \
  --baseline baselines/l2_baseline.json \
  --report reports/degraded
echo "exit code = $?"
```

预期结果：总分显著低于 0.80 且相对基线退化，控制台打印 `回归门禁：BLOCK（退出码 1）` 与阻断规则，
Shell 退出码为 `1`（可直接阻断 CI）。三份报告仍会写出，便于排查。

再对比 `oracle` 与 `baseline` 两份报告：

```bash
.venv/bin/python -m eval_flywheel run \
  --suite suites/standard_l2_suite.yaml --target mock --mock-mode oracle \
  --baseline baselines/l2_baseline.json --report reports/against-baseline --quiet
# 总分 1.0000 > 基线 0.8934，退出码 0

.venv/bin/python -m eval_flywheel compare \
  --current reports/against-baseline/report.json \
  --baseline baselines/l2_baseline.json \
  --output reports/diff.json
```

---

## 4. 离线调整与复现

- 修改 `suites/standard_l2_suite.yaml` 中的阈值/权重（字段说明见 `docs/reference/suite-spec.md`）；
- 重复执行同一命令，`MockTarget` 输出与评分完全确定，报告中的分数、失败标签与门禁结果应保持一致
  （`generated_at` 与 `environment.git_commit` 等环境字段除外，见 `docs/explanation/reproducibility.md`）；
- 每次运行的每个用例都会在 `$AICODING_TRACE_DIR`（默认 `./traces`）追加一条
  `layer=L5, kind=eval` 的 Trace 事件。

---

## 5. 下一步

- 接入真实 L2 Agent 评测：见 `docs/tutorials/e2e-with-l2.md`
- 从历史 Badcase 沉淀用例：见 `docs/how-to/import-badcases.md`
- 配置 GitHub Actions 门禁：见 `docs/how-to/configure-ci-gate.md`
- 查阅全部命令行参数：见 `docs/reference/cli.md`
