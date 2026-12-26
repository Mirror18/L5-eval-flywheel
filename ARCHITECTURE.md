# L5 评测飞轮 · 架构约定与设计规范

> 本文是 **L5 评测飞轮 (L5-eval-flywheel)** 的代码与模块结构约束，目标范围严格遵守 `BOUNDARY.md`，层间契约遵循父仓库 `docs/integration.md`。
> 任何新增模块必须能对应到下表的一格，并遵守依赖方向与可复现性原则。

---

## 1. 架构全景与分层依赖

L5 评测飞轮的核心使命是：**采集真实运行 Trace → 沉淀评测集 → 自动评测打分 → 输出可复现报告 → 回归门禁与优化建议**，形成「评测 → 优化 → 再评测」的工程闭环。

```
                     eval_flywheel/__main__.py / cli.py
                        (CLI 入口: run / import-badcase / compare / report)
                                        │
                                        ▼
                     eval_flywheel/config.py (配置与环境变量注入)
                                        │
         ┌──────────────────────────────┼──────────────────────────────┐
         ▼                              ▼                              ▼
eval_flywheel/traces/          eval_flywheel/runner/          eval_flywheel/analysis/
  collector.py (Trace采集)       executor.py (并发执行编排)      failure_analyzer.py (归因聚类)
  importer.py  (Badcase转用例)    targets/ (适配 L2/L3/Mock)     optimizer.py (优化建议生成)
  writer.py    (写kind=eval)            │                              ▲
                                        ▼                              │
                               eval_flywheel/scorers/ ─────────────────┘
                                 base.py (评分器接口)
                                 tool_scorer.py (工具选择与参数)
                                 task_scorer.py (完成率与拒答)
                                 citation_scorer.py (引用准确率)
                                 llm_judge.py (LLM-as-a-judge 经 L1)
                                        │
                                        ▼
                               eval_flywheel/reporter/
                                 formatter_json.py (JSON报告导出)
                                 formatter_md.py (Markdown报告排版)
                                 baseline.py (基线比对与 Delta 差值)
                                 gate.py (回归门禁判定与退出码控制)
                                        │
                                        ▼
                               eval_flywheel/models/
                                 case.py / suite.py / result.py / report.py / trace.py
```

### 依赖方向与单向约束规则

1. **单向自顶向下，严禁逆向与环形依赖**：
   - `cli.py` 是唯一命令派发入口，组装各层服务；
   - `runner`（执行器）仅负责用例分发与调用 `targets/`，不直接耦合具体的评分判定；
   - `scorers/`（评分矩阵）只接收执行产物（actual answer, tool calls, trace），计算得分与评估详情，不直接发起 Agent 执行；
   - `reporter/` 依赖 `models/` 组装输出，并结合 `baseline.py` 与 `gate.py` 做断言判定；
   - `models/` 是跨层数据协议的唯一真相源，不依赖任何业务逻辑模块。
2. **目标适配隔离（Target Decoupling）**：
   - 被测目标抽象为 `BaseTarget`，L2（`agent_target.py`）、L3（`workflow_target.py`）以及离线桩（`mock_target.py`）遵循统一协议；
   - 目标适配器只负责 HTTP/RPC 调用与结果抽取，不包含业务打分逻辑。
3. **Trace 读写隔离**：
   - `collector.py` 负责从 `$AICODING_TRACE_DIR` 只读解析 JSONL 链路树；
   - `writer.py` 负责将自身评测运行过程以 `kind=eval` 的标准 JSONL 事件追加写入 `$AICODING_TRACE_DIR`；
   - 严禁对既有业务 Trace 文件进行原地覆写或篡改。

---

## 2. 模块职责与公开接口清单

| 模块路径 | 核心类/公开函数 | 职责说明 | 依赖项 |
|---|---|---|---|
| `eval_flywheel/__main__.py` / `cli.py` | `main()`, `run`, `import-badcase`, `compare`, `report` | CLI 命令注册与参数解析（支持 `--suite`, `--target`, `--target-kind`, `--workflow-id`, `--baseline`, `--report`, `--threshold`, `--concurrency`, `--timeout`, `--no-judge`, `--mock-mode`, `--quiet`） | `click`, `runner`, `reporter`, `traces`, `analysis` |
| `eval_flywheel/config.py` | `EvalConfig`, `load_config()` | 环境变量与 TOML 配置文件加载，校验网关与 Trace 路径 | `pydantic-settings`, 标准库 `os` |
| `eval_flywheel/models/case.py` | `EvalCase`, `ExpectedToolCall`, `TaskCategory` | 评测用例强类型定义（任务输入、期望工具、参数匹配规则、应拒答标志） | `pydantic` |
| `eval_flywheel/models/suite.py` | `EvalSuite`, `TargetConfig`, `ScoringWeights`, `ThresholdConfig` | 评测套件定义（用例列表、目标配置、权重配置、门禁阈值要求） | `pydantic` |
| `eval_flywheel/models/result.py` | `CaseResult`, `ScoreDetail`, `SubScore`, `ToolCall`, `TokenUsage` | 单用例评测执行结果（实际输出、各维度得分、耗时、成本、归因标签） | `pydantic` |
| `eval_flywheel/models/report.py` | `EvalReport`, `SummaryMetrics`, `ComparisonDiff`, `FailureCluster`, `OptimizationAdvice`, `GateResult` | 整体评测报告（指标汇总统揽、分项明细、失败用例透视、优化建议、门禁与可复现元数据） | `pydantic` |
| `eval_flywheel/models/trace.py` | `TraceEvent`, `TraceSpan`, `TraceTree` | JSONL Trace 规范映射与 Span 调用树构建 | `pydantic` |
| `eval_flywheel/runner/executor.py` | `SuiteExecutor.execute_suite()` | 评测套件异步执行调度，管理并发度、超时控制、进度汇报与评测事件落盘 | `httpx`, `models`, `targets`, `scorers` |
| `eval_flywheel/runner/targets/base.py` | `BaseTarget`, `TargetResponse` | 被评测目标抽象协议，定义 `invoke(task, trace_id)` 契约 | `abc`, `pydantic` |
| `eval_flywheel/runner/targets/agent.py` | `AgentTarget` | 对接 L2 Agent 运行时（`POST /v1/runs`），透传 `trace_id` 并收集结果 | `httpx`, `base` |
| `eval_flywheel/runner/targets/workflow.py` | `WorkflowTarget` | 对接 L3 工作流引擎（`POST /v1/workflows/{id}/runs`） | `httpx`, `base` |
| `eval_flywheel/runner/targets/mock.py` | `MockTarget` | 离线可编程模拟目标，用于快速单测与端到端无网验证 | `base` |
| `eval_flywheel/scorers/base.py` | `BaseScorer`, `ScorerOutput` | 评分器抽象基类，定义 `score(case, response, trace_tree)` | `abc`, `models` |
| `eval_flywheel/scorers/tool_scorer.py` | `ToolScorer` | 评估工具选择准确率（Precision/Recall/F1）与参数正确率（精确/模糊匹配） | `base` |
| `eval_flywheel/scorers/task_scorer.py` | `TaskScorer` | 评估任务完成率、关卡必含关键词、以及 `should_refuse` 安全拦截有效性 | `base` |
| `eval_flywheel/scorers/citation_scorer.py` | `CitationScorer` | 评估回答中的引用真实性与关联性（若包含文档/来源引用） | `base` |
| `eval_flywheel/scorers/llm_judge.py` | `LLMJudgeScorer` | LLM-as-a-judge 评分器，经 L1 模型网关调用指定 judge 模型，结构化输出打分与理由 | `httpx`, `base` |
| `eval_flywheel/traces/collector.py` | `TraceCollector.load_trace()` | 按 `trace_id` 扫描 `$AICODING_TRACE_DIR`，还原完整调用的 Span 树结构 | `json`, `pathlib` |
| `eval_flywheel/traces/writer.py` | `TraceWriter.record_eval_event()` | 将评测自身事件写入 Trace 目录，格式符合 `kind="eval"` | `json`, `pathlib` |
| `eval_flywheel/traces/importer.py` | `BadcaseImporter.extract_cases()/export_yaml()` | 从历史运行 Trace 中过滤错误/超时链路，沉淀为标准 YAML 用例文件（追加去重并保留既有元数据） | `yaml`, `collector` |
| `eval_flywheel/analysis/failure_analyzer.py` | `FailureAnalyzer.analyze()` | 按失败标签聚类失败用例（工具错误、参数错误、拒答失败、引用悬空等 18 类模式 + unclassified 兜底） | `models` |
| `eval_flywheel/analysis/optimizer.py` | `Optimizer.generate_advice()` | 基于聚合故障模式输出结构化改进策略（按 high/medium/low 排序，工具类建议提取 top 工具名） | `models` |
| `eval_flywheel/reporter/formatter_json.py` | `JsonReporter.export()` | 生成规范结构化 `report.json`（UTF-8 非转义，支持目录/文件路径） | `json` |
| `eval_flywheel/reporter/formatter_md.py` | `MarkdownReporter.render()` | 渲染人类友好的 Markdown 评测报告，包含指标卡、雷达分布与失败详情 | 标准库 |
| `eval_flywheel/reporter/baseline.py` | `BaselineComparator.compare()` | 计算当前评测与基准报告各维度的 Delta 差值及统计学显著性 | `models` |
| `eval_flywheel/reporter/gate.py` | `RegressionGate.evaluate()` | 依据门禁规则（总分阈值、核心用例退化、关键指标滑坡）判定门禁通过性，决定退出码 | `models` |

---

## 3. 核心业务流程与时序

### 3.1 自动评测主链路 (Eval Run Flow)

```
[CLI: eval run]
      │
      ├─▶ 加载 EvalSuite (YAML) 与 Baseline (JSON)
      │
      ├─▶ 实例化 TargetAdapter (如 AgentTarget 指向 :8200)
      │
      ├─▶ [Runner.SuiteExecutor] 并发池调度 (默认 concurrency=3):
      │     For each EvalCase in Suite:
      │       1. 生成 trace_id (格式 tr_eval_<uuid>)
      │       2. 发送请求给 Target (POST /v1/runs)
      │       3. 轮询/获取执行结果 (answer, actual_tools, token_usage, latency)
      │       4. [TraceCollector] 依据 trace_id 读取底层完整 JSONL Trace
      │       5. 并行调用 Scorer Matrix:
      │            - ToolScorer (选择准确率 + 参数匹配率)
      │            - TaskScorer (任务完成度 + 拒答判定)
      │            - CitationScorer (引用检证)
      │            - LLMJudgeScorer (经过 L1 网关调用 Judge 评分)
      │       6. [TraceWriter] 写出 kind="eval" 事件至 $AICODING_TRACE_DIR
      │       7. 生成 CaseResult 汇入聚合池
      │
      ├─▶ [FailureAnalyzer] 针对失败用例聚合归因聚类
      ├─▶ [Optimizer] 输出优化建议
      ├─▶ [BaselineComparator] 与 Baseline 产生 Delta 对比
      ├─▶ [Reporter] 输出 report.json 与 report.md
      └─▶ [RegressionGate] 判定门禁状态：
            - 所有门禁条件满足 ──▶ Exit Code 0 (通过)
            - 任意阈值未达标   ──▶ Exit Code 1 (阻断)
```

### 3.2 Badcase 挖掘与用例沉淀链路 (Import Badcase Flow)

```
[CLI: eval import-badcase]
      │
      ├─▶ 扫描 $AICODING_TRACE_DIR 下的历史 JSONL 文件
      ├─▶ 过滤规则筛选：status != 'ok' OR error != null OR latency_ms > threshold
      ├─▶ 解析 Agent 顶层任务输入与期望预期
      ├─▶ 自动生成 Draft EvalCase (填充 task, input_context, 失败快照)
      └─▶ 追加写入或新建 target_suite.yaml，进入回归评测池
```

---

## 4. 层间契约与数据交换规范

### 4.1 CLI 命令行契约

根据父仓库 `docs/integration.md` 与 `BOUNDARY.md`：
```bash
eval run \
  --suite suites/standard_l2_suite.yaml \
  --target http://127.0.0.1:8200 \
  --baseline baselines/l2_baseline.json \
  --report ./reports/latest \
  --threshold 0.85
```

- **参数约定**：
  - `--suite`：评测用例集定义文件路径（YAML 格式，必须包含 ≥30 条用例）；
  - `--target`：目标服务 URL（默认从 `AICODING_AGENT_URL` 读取，或显式传入）；
  - `--baseline`：可选，基准版本评分报告路径，用于 Delta 比对；
  - `--report`：评测报告导出目录（自动输出 `report.json`、`report.md`、`failed_cases.json`）；
  - `--threshold`：可选，总体及关键指标门禁最低阈值（默认 0.80）；
  - `--concurrency`：并发执行用例数（默认 3，避免压垮单机模型推理）。
- **退出码规范 (Exit Codes)**：
  - `0`：评测全量执行完成且通过回归门禁（未低于基线阈值）；
  - `1`：评测执行完成但指标未达标（低于基线或触发退化阻断）；
  - `2`：运行时严重故障（配置错误、目标服务不可达、数据解析异常）。

### 4.2 环境变量契约

| 环境变量名 | 必须 | 默认值 | 作用说明 |
|---|---|---|---|
| `AICODING_TRACE_DIR` | 否 | `./traces` | 评测读取被测 Trace 及写入自身 `kind=eval` Trace 的公共目录 |
| `AICODING_GATEWAY_URL` | 是 | `http://127.0.0.1:8100/v1` | L1 模型网关地址，用于 LLM-as-a-judge 评分推理 |
| `AICODING_GATEWAY_KEY` | 是 | 空 | 访问 L1 模型网关的 Bearer Token |
| `AICODING_AGENT_URL` | 否 | `http://127.0.0.1:8200` | L2 Agent 运行时默认服务地址 |
| `AICODING_WORKFLOW_URL` | 否 | `http://127.0.0.1:8300` | L3 工作流引擎默认服务地址 |

### 4.3 评测专用 Trace 事件格式 (`kind=eval`)

评测执行过程产生自身审计 Trace，遵循父仓库统一 JSONL 规范：
```json
{
  "ts": "2026-12-27T02:00:00Z",
  "trace_id": "tr_eval_019412345678",
  "span_id": "sp_eval_9876543210ab",
  "parent_id": "tr_target_run_id",
  "layer": "L5",
  "kind": "eval",
  "name": "case_evaluate",
  "model": "qwen2.5-72b-instruct",
  "input_tokens": 520,
  "output_tokens": 85,
  "cost_usd": 0.0012,
  "latency_ms": 320,
  "status": "ok",
  "error": null,
  "attrs": {
    "case_id": "case_tool_quote_001",
    "score": 0.95,
    "passed": true,
    "judge_model": "qwen2.5-72b-instruct"
  }
}
```

---

## 5. 可复现性与客观度保障机制

1. **确定性与随机性显式记录**：
   - LLM-as-a-judge 默认设置 `temperature=0.0`，显式指定 `seed=42`；
   - 每次评测在 `report.json` 中记录被测目标版本信息、Git Commit、评测环境参数与随机因子。
2. **结构化 Judge 偏置缓解（Bias Mitigation）**：
   - **Position Bias**：评测模板规范判定标准，明确扣分/得分细则（Rubric），避免主观模糊判定；
   - **Verbosity Bias**：打分 Prompt 显式约束字数与结构，要求先输出依据（CoT），最后强制输出标准 JSON 格式 `{ "score": float, "reason": str }`；
   - **格式鲁棒校验**：通过 Pydantic 校验 Judge 解析结果，解析失败时触发 1 次重试，保证格式一致性。
3. **离线隔离测试保障**：
   - 包含完整的 `MockTarget` 与 `MockJudge`，确保在无网络/无 GPU 宿主环境下，纯单元测试与端到端测试均可 100% 确定性运行并通过。
