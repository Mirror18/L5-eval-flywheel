# L5 评测飞轮 · 任务进度跟踪 (Progress)

> 本文档实时记录 L5 评测飞轮的研发推进状态与里程碑更新。

---

## 阶段进展总览

- **当前阶段**：P5 已完成，进入 P6
- **整体状态**：进行中
- **更新时间**：2026-12-27

---

## 阶段明细记录

### P0: 架构制定与工程初始化
- [x] 分析 `BOUNDARY.md` 与父仓库 `docs/integration.md`，明确 L5 输入输出与层间契约。
- [x] 制定并编写 `ARCHITECTURE.md`（系统全景图、单向依赖约束、模块划分、时序流与退出码约定）。
- [x] 制定并编写 `CONVENTIONS.md`（代码风格、类型标注要求、异步边界、测试替身规范与 DoD 标准）。
- [x] 制定并编写 `docs/README.md`（Diátaxis 四象限全景导航与规划清单）。
- [x] 建立 `task_plan.md`（P0–P6 详细实施计划）、`findings.md`（调研发现）与 `progress.md`。
- [x] 初始化工程文件 (`pyproject.toml`, `requirements.txt`, `pytest.ini`) 并配置环境。

### P0 完成记录 (2026-12-27)
- 创建 `.venv`（Python 3.12.16）并安装依赖；`pytest` 冒烟 `2 passed`；
- 阶段报告：`docs/phase-reports/P0-架构与工程初始化.md`。


### P1: 领域数据模型与配置体系
- [x] `config.py`：pydantic-settings + 可选 `eval_config.toml`，环境变量优先，`load_config()` 受控单例与 `reset_config_cache()`；
- [x] `models/`：case / suite / result / report / trace 五组强类型模型全部落地；
- [x] `tests/test_config.py`、`tests/test_models.py` 共 21 项测试全绿；
- [x] 阶段报告：`docs/phase-reports/P1-领域数据模型与配置体系.md`。


### P2: 目标适配器与异步执行编排引擎
- [x] `runner/targets/`：`BaseTarget` + `AgentTarget` + `WorkflowTarget` + `MockTarget`（含 oracle/empty/baseline 套件模拟）；
- [x] `runner/executor.py`：`SuiteExecutor` 并发限流、超时重试、异常隔离、有效权重归一化、Trace 读写回调；
- [x] `tests/test_targets.py`、`tests/test_runner.py` 共 41 项测试全绿；
- [x] 阶段报告：`docs/phase-reports/P2-目标适配器与异步编排引擎.md`。


### P3: 多维评分器矩阵 (Scorer Matrix)
- [x] `scorers/`：`BaseScorer` + `ToolScorer` + `TaskScorer` + `CitationScorer` + `LLMJudgeScorer`；
- [x] 参数比对支持 exact/subset/tolerance 与单参数规则覆盖；禁止工具直接置 0；拒答与引用规则完备；
- [x] Judge 经 L1 网关（temperature=0.0、seed=42），JSON→代码块→内嵌→正则兜底 + 重试 + 降级；
- [x] `tests/test_scorers.py` 22 项，全量 60 项测试全绿；
- [x] 阶段报告：`docs/phase-reports/P3-多维评分器矩阵.md`。


### P4: Trace 采集、沉淀与失败归因分析
- [x] `traces/collector.py`：JSONL 扫描、坏行跳过、按 trace_id 分组建树；
- [x] `traces/writer.py`：`layer=L5, kind=eval` 事件追加写入 `trace.jsonl`；
- [x] `traces/importer.py`：故障链路提取 EvalCase 草案、YAML 新建/追加去重并保留既有元数据；
- [x] `analysis/failure_analyzer.py` + `analysis/optimizer.py`：18 类失败模式归因聚类与结构化建议；
- [x] `tests/test_trace.py`、`tests/test_analyzer.py` 共 71 项测试全绿；
- [x] 阶段报告：`docs/phase-reports/P4-Trace采集沉淀与失败归因.md`。


### P5: 报告生成、基线对比与 CI 回归门禁
- [x] `reporter/`：`JsonReporter`、`MarkdownReporter`、`BaselineComparator`、`RegressionGate`；
- [x] `cli.py` + `__main__.py`：`eval run / import-badcase / compare / report` 全命令与 0/1/2 退出码；
- [x] `.github/workflows/eval-gate.yml`：pytest + 离线 Mock 门禁 smoke（含真实 L2 接入注释示例）；
- [x] `tests/test_reporter.py`、`tests/test_gate.py`、`tests/test_cli.py`，全量 89 项测试全绿；
- [x] 阶段报告：`docs/phase-reports/P5-报告基线与CI回归门禁.md`。
