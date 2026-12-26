# L5 评测飞轮（L5-eval-flywheel）

> 采集真实运行 Trace → 沉淀评测集 → 自动评测 → 输出可复现报告 → 作为回归门禁，
> 形成「评测 → 优化 → 再评测」的工程闭环。

- **最小 MVP 边界**：[`BOUNDARY.md`](BOUNDARY.md)
- **架构约定**：[`ARCHITECTURE.md`](ARCHITECTURE.md)
- **代码/测试/文档规范**：[`CONVENTIONS.md`](CONVENTIONS.md)
- **文档导航（Diátaxis）**：[`docs/README.md`](docs/README.md)
- **执行计划与进度**：[`task_plan.md`](task_plan.md) · [`progress.md`](progress.md) · [`findings.md`](findings.md)

## 快速开始

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install -e .

# 离线跑通 34 条标准用例（Mock Oracle）
.venv/bin/python -m eval_flywheel run \
  --suite suites/standard_l2_suite.yaml \
  --target mock --mock-mode oracle \
  --report reports/quickstart

# 对比参考基线（低于阈值/退化时退出码 1）
.venv/bin/python -m eval_flywheel run \
  --suite suites/standard_l2_suite.yaml \
  --target mock --mock-mode baseline \
  --baseline baselines/l2_baseline.json \
  --report reports/baseline-check

# 单元测试
.venv/bin/python -m pytest -q
```

## 核心能力

- **目标适配**：`AgentTarget`（L2 `POST /v1/runs`）、`WorkflowTarget`（L3 工作流）、`MockTarget`（离线可编程/oracle/empty/baseline）；
- **异步执行引擎**：并发信号量、单用例超时、失败重试、异常隔离、Trace 关联与 L5 eval 事件落盘；
- **四维评分**：工具选择/参数（exact/subset/tolerance）、任务关键词/拒答、引用与悬空引用、LLM-as-a-judge（经 L1 网关）；
- **Badcase 沉淀**：扫描失败 Trace 自动生成 EvalCase YAML 草案（保留人工校验元数据）；
- **报告与门禁**：`report.json` / `report.md` / `failed_cases.json`、基线 Delta 对比、多规则回归门禁与 0/1/2 退出码；
- **归因优化**：18 类失败模式聚类与结构化优化建议；
- **CI 模板**：`.github/workflows/eval-gate.yml`。

## 文档入口

- 新手上手：[`docs/tutorials/quickstart.md`](docs/tutorials/quickstart.md) · [`docs/tutorials/e2e-with-l2.md`](docs/tutorials/e2e-with-l2.md)
- 操作指南：[`docs/how-to/`](docs/how-to/)
- 参考手册：[`docs/reference/`](docs/reference/)（指标口径/套件规范/CLI/报告 Schema/Trace 规范）
- 原理解析：[`docs/explanation/`](docs/explanation/)
- 阶段报告：[`docs/phase-reports/`](docs/phase-reports/)
