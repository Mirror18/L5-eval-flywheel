# L5 评测飞轮 · 代码、文档与工程规范

> 架构约定见 `ARCHITECTURE.md`；最小边界见 `BOUNDARY.md`；层间契约见父仓库 `docs/integration.md`。

> **平台边界（2026-12-28）**：本规范仅约束本层原生契约与实现；外部统一入口、平台鉴权与入参/出参规范化由
> `api-gateway` 承担，内部地址与配置由 Nacos 下发。本层可整体替换为 GitHub 同类项目，替换约束见
> [`docs/layer-replacement-guide.md`](../docs/layer-replacement-guide.md)。

---

## 1. 代码规范

- **运行环境**：Python 3.12+，源码文件编码统一为 UTF-8，缩进为 4 个空格，单行长度限制 ≤ 100 字符。
- **Future Imports**：所有模块文件顶部强制声明：
  ```python
  from __future__ import annotations
  ```
- **类型标注 (Type Annotations)**：
  - 所有公共类、函数、方法必须具备 100% 的参数与返回值显式类型标注；
  - 严禁在公共契约中使用裸 `dict` 或无类型 `Any`，所有结构化数据必须封装为 `pydantic.BaseModel`。
- **模块 Docstring**：
  - 每个文件首行必须包含一行中文 Docstring，清晰定义该模块的唯一核心职责；
  - 公共类与方法需写明业务含义、输入参数、返回值及是否存在 I/O 或网络副作用。
- **命名规范**：
  - 模块与文件名：`snake_case.py`；
  - 类名：`PascalCase`；
  - 函数与变量名：`snake_case`；
  - 常量名：`UPPER_SNAKE_CASE`；
  - 内部私有方法与成员变量以单下划线 `_` 开头。
- **异步与并发边界 (Async Boundaries)**：
  - 网络 I/O（调用 L1 网关、L2 Agent、L3 工作流等）一律使用 `httpx.AsyncClient`；
  - 执行引擎 (`SuiteExecutor`) 采用 `asyncio.Semaphore` 进行并发限制（默认并发数 3–5）；
  - 本地文件 I/O（读取用例 YAML、读写 JSONL Trace、输出报告）在主流程中保持高效同步实现，避免过度异步包装；
  - CLI 入口作为最外层桥梁，通过 `asyncio.run()` 启动异步评估生命周期。
- **依赖白名单 (Dependency Whitelist)**：
  - 允许的核心依赖：`pydantic>=2.0`, `pydantic-settings`, `httpx>=0.27.0`, `pyyaml>=6.0`, `click>=8.1` / `typer`；
  - 测试依赖：`pytest`, `pytest-asyncio`；
  - **严禁引入高耦合外部重型评测框架**：禁止引入 Ragas, DeepEval, TruLens, LangSmith, Phoenix 等重型三方评测闭源或复杂 SDK；
  - 保持飞轮自研轻量、全透明、不带额外黑盒逻辑，所有指标算法与归因逻辑自主可控。
- **异常处理与优雅降级**：
  - 单个用例执行失败（如目标服务超时、返回 500）只记为当前用例 `passed=False` 并记录 `error` 详情，**绝对禁止中断全套件评测批处理**；
  - LLM-as-a-judge 结构化 JSON 解析异常时，自动回退进行正则抽取与 1 次自动重试，失败则按兜底分保全流水线；
  - 只有致命配置错误、被测服务完全不可达（无法通过健康检查）或严重 CLI 参数错误时才抛出进程级致命异常。
- **密钥与凭据安全**：
  - 严禁硬编码任何 API Token，所有 Key 均从环境变量（如 `AICODING_GATEWAY_KEY`）加载；
  - 生成并输出的评测报告、日志及 Trace 必须自动脱敏，杜绝包含用户凭据或敏感鉴权 Header。

---

## 2. 测试规范

- **测试套件框架**：使用 `pytest`，配置文件 `pytest.ini` 强制设定 `pythonpath = .` 与 `asyncio_mode = auto`。
- **测试目录布局**：
  ```
  tests/
  ├── conftest.py             # 共享 fixtures (临时目录、Mock Gateway/Agent、配置工厂)
  ├── stubs/                  # 网络测试替身 (MockTransport、离线数据模拟)
  ├── test_package.py         # 工程脚手架与依赖导入冒烟测试
  ├── test_config.py          # 配置与环境变量解析测试
  ├── test_models.py          # 用例、套件、报告 Pydantic 模型校验测试
  ├── test_trace.py           # Trace 采集与树构建测试
  ├── test_scorers.py         # 工具评分、任务评分、Judge 评分测试
  ├── test_targets.py         # AgentTarget / WorkflowTarget / MockTarget 适配测试
  ├── test_runner.py          # 异步执行引擎并发与超时测试
  ├── test_analyzer.py        # 失败归因聚类与优化建议测试
  ├── test_reporter.py        # Markdown/JSON 格式化与基线比对测试
  ├── test_gate.py            # 回归门禁判定与退出码控制测试
  ├── test_cli.py             # CLI 命令行参数解析与端到端跑通测试
  └── test_standard_suite.py  # 34 条标准套件与参考基线验收测试
  ```
- **测试替身原则 (Stubs & Mocks)**：
  - 单元测试与基础集成测试**严禁直连外部真实网络或 GPU 服务**；
  - 针对 L1 模型网关与 L2 Agent 的调用，一律使用 `httpx.MockTransport` 提供确定性响应桩；
  - 测试用例必须在纯离线环境具备 100% 确定性与秒级执行效率。

---

## 3. 文档架构规范 (Diátaxis 框架)

本项目文档统一遵循 **Diátaxis 四象限原则**，所有文档放置于 `docs/` 下：

1. **Tutorials (新手教程，`docs/tutorials/`)**：
   - 学习导向：面向第一次接触系统的开发者，一步步引导跑通「用例定义 → 执行评测 → 获得报告」的最简工作流。
2. **How-To Guides (操作指南，`docs/how-to/`)**：
   - 任务导向：面向有明确目标的开发者，提供解决特定问题的操作手册（如：从 Trace 批量沉淀 Badcase、在 GitHub Actions 中配置 PR 门禁、定制新指标评分器）。
3. **Reference (参考规范，`docs/reference/`)**：
   - 信息导向：技术事实清单，提供精确无解说的规范定义（如：指标公式定义口径、Suite YAML 规范、报告数据结构 Schema、CLI 命令速查）。
4. **Explanation (原理解析，`docs/explanation/`)**：
   - 理解导向：阐述架构决策背后的原理与心智模型（如：评测飞轮设计哲学、LLM-as-a-judge 的偏置缓解之道、失败归因算法权衡）。

---

## 4. 完成标准 (Definition of Done - DoD)

各研发阶段（P0–P6）必须满足以下硬性条件方可标记为完成：

1. **代码质量**：新写代码类型标注完整，通过 pytest 全部单测，测试覆盖率 ≥ 85%。
2. **可独立运行**：提供一条独立命令验证当前阶段交付物（如无需下层支撑的 Mock 验证）。
3. **可复现性验证**：同一评测用例集多次运行指标波动在设定容差范围之内（通常 ≤ 1%）。
4. **文档同步**：代码变更同步更新 `docs/` 对应章节与架构文档，确保文档非过期死文档。
5. **工作流审计记录**：完成阶段后在 `task_plan.md` 勾选任务，在 `progress.md` 沉淀进展，在 `findings.md` 记录技术考量。
