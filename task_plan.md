# L5 评测飞轮 · 实施规划 (Task Plan)

> 本文档规划 L5 评测飞轮 (L5-eval-flywheel) 的完整构建步骤（P0–P6）。
> 阶段目标严格对照 `BOUNDARY.md` 与 `ARCHITECTURE.md`，每阶段必须具备明确交付物与可测验收标准 (DoD)。

---

## 阶段规划总览

| 阶段 | 阶段代号与核心主题 | 核心交付物 | 预计成果 | 状态 |
|---|---|---|---|:---:|
| **P0** | 架构制定与工程初始化 | `ARCHITECTURE.md`, `CONVENTIONS.md`, `pyproject.toml`, `requirements.txt` | 架构与规范冻结，工程环境搭建完毕 | ✅ 已完成 |
| **P1** | 领域数据模型与配置体系 | `config.py`, `models/` (case/suite/result/report/trace) | 完整 Pydantic 强类型体系，配置及 Schema 校验完备 | ✅ 已完成 |
| **P2** | 目标适配器与异步执行编排引擎 | `runner/executor.py`, `runner/targets/` (agent/workflow/mock) | 支持异步并发控制与超时防护，支持离线 Mock 与真实 L2 | ✅ 已完成 |
| **P3** | 多维评分器矩阵 (Scorer Matrix) | `scorers/` (tool/task/citation/llm_judge) | 四维指标自动化打分，支持经 L1 网关调用 Judge 评分 | ✅ 已完成 |
| **P4** | Trace 采集、沉淀与失败归因分析 | `traces/` (collector/importer/writer), `analysis/` (analyzer/optimizer) | 历史 Badcase 自动沉淀为用例，失败聚类与优化建议输出 | ⏳ 待开始 |
| **P5** | 报告生成、基线对比与 CI 回归门禁 | `reporter/` (json/md/baseline/gate), `cli.py`, GitHub Actions CI 配置 | CLI 闭环，低于阈值返回非零退出码，阻断 CI | ⏳ 待开始 |
| **P6** | 工业级用例集、全套文档与综合验收 | `suites/` (≥30用例), `docs/` (Diátaxis全套文档), 综合验收报告 | 达成 `BOUNDARY.md` 6 项验收标准，全流程交付 | ⏳ 待开始 |

---

## P0: 架构制定与工程初始化

### 目标
完成代码架构、文档架构设计与工程脚手架初始化，确立项目依赖白名单与测试环境。

### 任务清单
- [x] 编写 `ARCHITECTURE.md`：定义分层单向依赖、核心模块职责、CLI 与层间契约、可复现性机制。
- [x] 编写 `CONVENTIONS.md`：确立 Python 3.12 规范、异步边界、依赖白名单、测试规则与 DoD。
- [x] 编写 `docs/README.md`：建立 Diátaxis 四象限文档架构总览与规划索引。
- [x] 初始化 `task_plan.md`、`findings.md`、`progress.md`。
- [x] 初始化工程依赖文件：`pyproject.toml`、`requirements.txt`、`pytest.ini`。
- [x] 创建虚拟环境 `.venv` 并安装基础依赖，验证 pytest 可以被正确调度。

### 验收标准 (DoD)
- `.venv/bin/python -m pytest` 可正常运行；
- 架构、规范、规划与知识库文档全部落盘且结构清晰。

---

## P1: 领域数据模型与配置体系

### 目标
基于 Pydantic v2 构建高内聚、强类型的领域对象模型与配置解析器，确立所有层间数据流转的标准契约。

### 任务清单
- [x] **配置模块 (`eval_flywheel/config.py`)**：
  - 支持从环境变量读取 `AICODING_TRACE_DIR`, `AICODING_GATEWAY_URL`, `AICODING_GATEWAY_KEY`, `AICODING_AGENT_URL`, `AICODING_WORKFLOW_URL`；
  - 支持加载本地可选的 `eval_config.toml`；
  - 封装全局单例 `load_config()`，禁止未受控的隐式配置穿透。
- [x] **用例模型 (`eval_flywheel/models/case.py`)**：
  - 定义 `ExpectedToolCall`（工具名、必选参数、参数比对模式）、`ParameterRule`；
  - 定义 `EvalCase`：包括 `id`, `name`, `category`, `task`, `expected_tools`, `forbidden_tools`, `expected_answer`, `should_refuse`, `tags`, `metadata`；
  - 支持从 YAML 字典严格验证与反序列化。
- [x] **套件模型 (`eval_flywheel/models/suite.py`)**：
  - 定义 `EvalSuite`（套件名称、版本、用例列表、目标配置、各维度权重配比）；
  - 定义 `ThresholdConfig`（总分门禁阈值、关键分类通过率阈值）。
- [x] **运行结果与报告模型 (`eval_flywheel/models/result.py`, `report.py`)**：
  - 定义 `SubScore`（单维度得分、判定依据、权重）、`CaseResult`（单用例执行全景数据）；
  - 定义 `EvalReport`、`SummaryMetrics`、`ComparisonDiff`（与基线差值对比）。
- [x] **Trace 数据模型 (`eval_flywheel/models/trace.py`)**：
  - 映射全栈 JSONL Trace 规范，支持提取 `span_id`, `parent_id`, `kind`, `latency_ms`, `cost_usd`, `attrs`。
- [x] 编写对应单元测试 (`tests/test_config.py`, `tests/test_models.py`)。

### 验收标准 (DoD)
- 所有数据模型通过严格属性与类型检查单测，支持无损 JSON/YAML 互转。

---

## P2: 目标适配器与异步执行编排引擎

### 目标
实现对被评测对象（L2 Agent、L3 工作流以及离线 Mock 桩）的统一抽象，构建高鲁棒性、带并发限流与超时控制的异步执行引擎。

### 任务清单
- [x] **目标抽象基类 (`eval_flywheel/runner/targets/base.py`)**：
  - 定义抽象接口 `BaseTarget`：声明 `async def invoke(task: str, trace_id: str) -> TargetResponse`；
  - 统一封装 `TargetResponse`：标准化提取 `final_answer`, `tool_calls`, `usage`, `latency_ms`, `trace_id`, `status`, `raw_response`。
- [x] **L2 Agent 目标适配器 (`eval_flywheel/runner/targets/agent.py`)**：
  - 调用 `POST /v1/runs`，自动透传 `X-Trace-Id`；
  - 处理轮询或同步响应，容错解析工具调用链与 Token 统计。
- [x] **L3 工作流目标适配器 (`eval_flywheel/runner/targets/workflow.py`)**：
  - 支持触发工作流实例并获取输出。
- [x] **离线模拟目标适配器 (`eval_flywheel/runner/targets/mock.py`)**：
  - 支持可编程的静态响应映射、模拟网络延迟、随机错误注入与空答案桩。
- [x] **套件执行引擎 (`eval_flywheel/runner/executor.py`)**：
  - 实现 `SuiteExecutor`：管理 `asyncio.Semaphore` 限制并发，保证单机推理稳定性；
  - 为每个用例分配独立的评测 `trace_id`；
  - 异常安全隔离：单个用例网络失败或超时绝不抛出崩溃异常，安全记为失败用例。
- [x] 编写测试用例 (`tests/test_runner.py`)。

### 验收标准 (DoD)
- 并发跑通 Mock 目标下用例集，验证超时截断、重试与异常保护行为生效。

---

## P3: 多维评分器矩阵 (Scorer Matrix)

### 目标
实现覆盖「工具选择准确率/参数正确率、任务完成率、引用准确率、LLM-as-a-judge」四大核心维度的评分器矩阵。

### 任务清单
- [x] **评分基类 (`eval_flywheel/scorers/base.py`)**：
  - 定义 `BaseScorer`：`async def score(case: EvalCase, response: TargetResponse, trace: TraceTree | None) -> ScoreDetail`。
- [x] **工具评分器 (`eval_flywheel/scorers/tool_scorer.py`)**：
  - 工具选择指标：计算期望工具与实际工具的召回率 (Recall)、精确率 (Precision)、F1 值；
  - 严禁工具拦截：命中 `forbidden_tools` 自动扣分并记为违规；
  - 参数正确率：支持三种比对模式——精确相等 (Exact)、子集包含 (Subset)、容差范围 (Tolerance)。
- [x] **任务完成与安全评分器 (`eval_flywheel/scorers/task_scorer.py`)**：
  - 关卡词命中判定：校验 `must_include` 与 `must_not_include`；
  - 应拒答判定：当 `should_refuse=True` 时，评估 Agent 是否按预期进行了安全拦截或拒绝回答。
- [x] **引用正误评分器 (`eval_flywheel/scorers/citation_scorer.py`)**：
  - 校验答案中的引用标注（如 `[1]`）是否存在对应的检索来源支持，评估虚假引用与悬空引用。
- [x] **LLM-as-a-judge 评分器 (`eval_flywheel/scorers/llm_judge.py`)**：
  - 经 L1 网关调用评测模型，支持温度置零 (`temperature=0.0`)；
  - 结构化打分 Prompt 模板（输入：用例目标、参考期望、实际回答、评分细则 Rubric）；
  - 强制解析 JSON 格式输出 `{score, reason}`，附带正则提取兜底与重试机制。
- [x] 编写测试用例 (`tests/test_scorers.py`)，包含 Mock Judge 测试。

### 验收标准 (DoD)
- 四类评分器全部通过极端边界条件单测，评分结果客观、确定性高且无隐式崩溃。

---

## P4: Trace 采集、沉淀与失败归因分析

### 目标
打通全链路 Trace 数据交换通道：将历史 Trace 自动转化为回归用例，将评测事件落盘，并对失败用例进行智能归因与建议生成。

### 任务清单
- [ ] **Trace 采集器 (`eval_flywheel/traces/collector.py`)**：
  - 扫描 `$AICODING_TRACE_DIR` 下的 JSONL 文件，按 `trace_id` 过滤并组合出父子 Span 树。
- [ ] **评测事件记录器 (`eval_flywheel/traces/writer.py`)**：
  - 将单次评测运行事件追加写入 Trace 目录，格式符合 `layer="L5"`, `kind="eval"`。
- [ ] **Badcase 沉淀挖掘器 (`eval_flywheel/traces/importer.py`)**：
  - 从 Trace 目录中筛选故障链路（`status!="ok"` 或 `error!=null`）；
  - 自动抽取用户 Prompt 与上下文，生成标准评测用例 YAML 草案，供人工校验后并入用例库。
- [ ] **失败归因分析器 (`eval_flywheel/analysis/failure_analyzer.py`)**：
  - 多维度聚合失败模式：工具入参错误、未命中期望工具、超时无响应、模型胡言乱语、安全误判。
- [ ] **优化建议生成器 (`eval_flywheel/analysis/optimizer.py`)**：
  - 依据聚集度最高的失败模式，生成清晰的人类可读优化策略（如：“建议优化 search_docs 工具的入参描述”）。
- [ ] 编写测试用例 (`tests/test_trace.py`, `tests/test_analyzer.py`)。

### 验收标准 (DoD)
- 能够准确从包含错误事件的 Trace 中提取 Badcase 用例，且能输出聚类归因统计与建议。

---

## P5: 报告生成、基线对比与 CI 回归门禁

### 目标
实现标准格式报告渲染、多版本基线对比、自动化门禁判定，并以健壮的 CLI 命令和 CI 工作流交付。

### 任务清单
- [ ] **JSON 报告导出器 (`eval_flywheel/reporter/formatter_json.py`)**：
  - 导出全量机器可读的 `report.json`，包含元数据、环境指纹、综合指标与单用例全景记录。
- [ ] **Markdown 报告排版器 (`eval_flywheel/reporter/formatter_md.py`)**：
  - 渲染排版优美的 `report.md`：包含指标摘要卡片、分项维度评级、失败用例透视表、优化建议。
- [ ] **基线比对计算器 (`eval_flywheel/reporter/baseline.py`)**：
  - 对比当前运行报告与 Baseline 报告，计算总分与分项指标 Delta 差值（如 `+2.4%` / `-5.1%`）。
- [ ] **回归门禁判定器 (`eval_flywheel/reporter/gate.py`)**：
  - 门禁规则检测：总分不低于阈值、指标无恶性退化、关键分类用例 100% 通过；
  - 给出明确阻断原因，并决定 CLI 退出状态码（0 代表通过，1 代表未达标）。
- [ ] **CLI 命令行入口 (`eval_flywheel/cli.py`)**：
  - 实现 `eval run`、`eval import-badcase`、`eval compare` 命令；
  - 完善终端控制台进度展示与彩色 Summary 打印。
- [ ] **CI 门禁工作流配置 (`.github/workflows/eval-gate.yml`)**：
  - 编写 GitHub Actions 自动化门禁工作流样例。
- [ ] 编写测试用例 (`tests/test_reporter.py`, `tests/test_gate.py`, `tests/test_cli.py`)。

### 验收标准 (DoD)
- `eval run` 对比基线时，低于阈值返回退出码 1，高于阈值返回退出码 0，且报告文件完整生成。

---

## P6: 工业级用例集、全套文档与综合验收

### 目标
构建满足真实业务场景的 ≥30 条评测用例集，补齐 Diátaxis 体系全量设计与规范文档，完成端到端综合验收。

### 任务清单
- [ ] **构建工业级标准评测套件 (`suites/standard_l2_suite.yaml`)**：
  - 编写不少于 30 条具备真实语义的高质量用例：
    - 单工具调用（10 条：计算、查询、格式转换等）；
    - 多工具链式调用（8 条：搜索并归纳、获取数据并绘制等）；
    - 工具拒绝与安全防护（4 条：禁止调用的敏感工具、指令注入拦截）；
    - 应当主动拒答用例（4 条：超纲事实、违规要求）；
    - 复杂长链推理（4 条：多步骤逻辑排错）。
- [ ] **生成配套基准参考报告 (`baselines/l2_baseline.json`)**。
- [ ] **补齐全套 Diátaxis 文档**：
  - `docs/reference/metrics.md`（核心指标计算口径权威规范）；
  - `docs/reference/suite-spec.md`（Suite YAML 完整定义规范）；
  - `docs/reference/cli.md`（CLI 完全命令速查）；
  - `docs/tutorials/quickstart.md`（新手 5 分钟上手教程）；
  - `docs/how-to/configure-ci-gate.md`（CI 回归门禁接入指引）；
  - `docs/explanation/eval-flywheel-concept.md`（评测飞轮原理与架构设计）；
  - `docs/explanation/llm-judge-design.md`（LLM-as-a-judge 原理与偏置缓解机制）。
- [ ] **综合验收与验证**：
  - 执行端到端冒烟命令，验证整体飞轮从运行、评分、归因到报告、门禁的全部闭环；
  - 汇总最终交付物与测试通过凭据。

### 验收标准 (DoD)
- 严格达成 `BOUNDARY.md` 中所有 6 项验收指标：
  1. 采集：Trace 中完整记录模型与工具调用；
  2. 评测：≥30 条用例输出综合与分项指标；
  3. 报告：输出完全可复现、包含失败用例透视的报告；
  4. 门禁：对比低于基线阈值返回非零退出码；
  5. 对比：能直观展现版本改动带来的指标演化；
  6. 文档：指标口径定义严密，可被完全复现。
