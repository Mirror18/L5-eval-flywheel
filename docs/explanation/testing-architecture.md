# L5 评测飞轮 · 测试设计文档

> 说明 L5 测试设计、目录架构、隔离方式与扩展规范。
> 入口：`cd L5-eval-flywheel && .venv/bin/python -m pytest -q`（或根目录 `./scripts/test-all.sh`）。

## 1. 设计原则

1. **全离线、确定性优先**：
   - 目标服务用 `MockTarget`（oracle/buggy/partial/timeout 等模式）或 `httpx.MockTransport` 替身，不访问真实网络；
   - LLM-as-judge 用 `MockTransport` 校验请求契约与解析/重试/降级路径，不依赖真实模型；
   - 标准套件使用固定种子/固定用例与随仓库维护的基线报告，保证回归门禁可重复。
2. **以评测流水线阶段切分测试**：
   `models/config → suite 解析 → targets → runner/scorers → reporter/gate 分析 → trace/badcase → CLI`；
   每个阶段独立可测，再通过 CLI 端到端串联。
3. **文件即存储**：L5 不使用数据库；套件 YAML、报告、基线、Trace JSONL 全部写到 pytest `tmp_path`，不污染仓库和 `traces/`。
4. **环境隔离**：`tests/conftest.py` 的 autouse fixture 清除所有 `AICODING_*` 环境变量并重置配置单例缓存，
   避免开发机 `.env` / shell 环境影响评测配置测试。
5. **错误路径与边界优先**：gate 阈值边界/多原因、runner 超时/重试/异常隔离、judge 解析失败降级、报告空分支、
   trace I/O 失败降级、CLI 参数错误退出码 2 等都必须有覆盖。

## 2. 测试分层

| 层级 | 目标 | 文件 |
|---|---|---|
| 单元测试 | 领域模型/Schema 校验、配置解析与单例、评分器（工具/任务/引用/judge）、门禁规则、报告渲染、分析/优化建议、Trace 解析/导入、MockTarget | `test_models.py`、`test_config.py`、`test_scorers.py`、`test_gate.py`、`test_reporter.py`、`test_analyzer.py`、`test_trace.py`、`test_targets.py`、`test_package.py` |
| 集成测试 | 异步执行器并发/超时/重试/评分聚合/Trace 写、目标适配器轮询契约、报告+基线对比、Trace 写读闭环 | `test_runner.py`、`test_targets.py`、`test_reporter.py`、`test_trace.py` |
| 端到端（CLI） | Click CLI：run/gate/baseline/judge flags/import-badcase/compare/report、标准套件回归门禁 | `test_cli.py`、`test_standard_suite.py` |

`pytest.ini` 设 `pythonpath = .`、`asyncio_mode = auto`、`testpaths = tests`。

## 3. 测试目录架构

```text
L5-eval-flywheel/
├── pytest.ini
├── suites/                            # 标准评测套件 YAML（被 test_standard_suite 校验）
├── baselines/                         # 基线 JSON（被门禁/标准套件测试引用）
└── tests/
    ├── conftest.py                    # autouse：清理 AICODING_* 环境变量 + reset_config_cache() 前后重置
    ├── test_package.py                # 包版本导出、核心依赖可导入
    ├── test_models.py                 # EvalCase/EvalSuite/TaskCategory 简写解析与严格校验、ExpectedTool、结果/汇总/报告模型、Trace 模型
    ├── test_config.py                 # 默认值/judge 可用性、环境变量覆盖与单例、TOML 加载与优先级、非法 TOML/URL/数值范围、refresh
    ├── test_targets.py                # AgentTarget 同步/轮询/失败/超时/health、WorkflowTarget 触发/轮询/终态补拉/限制、MockTarget 行为与错误率、响应辅助
    ├── test_runner.py                 # SuiteExecutor 参数校验、评分权重/归一化、并发上限、超时/重试、异常隔离、Trace 写入与降级、进度回调容错
    ├── test_scorers.py                # 工具选择/参数模式/禁用与错误、任务关键词/拒答、引用校验（response/trace 来源）、LLM judge 请求契约/解析/重试/降级
    ├── test_gate.py                   # 回归门禁：总阈值、维度/关键类别规则、基线下降、多原因、空规则、可关闭规则
    ├── test_reporter.py               # JSON/Markdown 报告渲染与写入、空分支、基线加载/对比/错误处理
    ├── test_analyzer.py               # 失败归因聚类/示例/模式目录、优化建议优先级与动态文案
    ├── test_trace.py                  # TraceCollector 扫描/建树、TraceWriter 追加与往返、写失败降级、BadcaseImporter 提取/导出/合并
    ├── test_cli.py                    # CliRunner：run 离线 oracle/门禁失败/基线对比与 judge flags/错误退出码 2/import-badcase/compare/report/version/help
    └── test_standard_suite.py         # 标准套件满足 BOUNDARY 要求、参考基线报告有效、标准套件 oracle 通过 + 空输出被门禁拦截
```

### 关键夹具与替身

- `tests/conftest.py`
  - `_isolated_eval_env`（autouse）：删除 `AICODING_*` 环境变量，前后调用 `reset_config_cache()`；
  - 用例内临时目录：`tmp_path` 存放 suite YAML、报告 `report.json`/`report.md`、基线、Trace JSONL。
- 测试内替身（按文件就近定义，避免跨层共享耦合）：
  - `test_runner.py`：`StaticTarget`、`SlowTarget`、`FlakyTarget`、`FixedScorer`、`ExplodingScorer`；
  - `test_standard_suite.py`/`test_cli.py`：CLI 使用 `click.testing.CliRunner`，mock target / oracle 模式；
  - `test_scorers.py`/`test_targets.py`：`httpx.MockTransport` 捕获请求 URL/头/体并返回固定响应；
  - `test_trace.py`：写入受控 trace 文件并构造多棵 trace 树。

## 4. 覆盖重点

- **评测正确性**：工具选择 Precision/Recall/F1、参数匹配模式、任务完成/拒答判定、引用准确率、
  LLM-judge 输出解析（JSON/围栏/正则/低分标签）与失败重试/降级；
- **执行可靠性**：并发信号量、超时取消、失败重试、目标/评分器异常隔离不拖垮整轮评测、进度回调异常不影响结果；
- **门禁**：多维度规则与边界值、基线对比阈值、关键类别/关键用例强制失败、多原因聚合；
- **可复现性**：标准套件/基线一致性、固定错误率 MockTarget、配置单例重置；
- **Trace/沉淀**：统一 Trace JSONL 读写、trace 树构建、从失败 trace 提取确定性 badcase YAML 并去重合并；
- **CLI 契约**：全子命令参数、输出文件布局、退出码 0（通过）/1（门禁失败）/2（用法或运行错误）。

## 5. 扩展规范

- 新增评分器：实现 `BaseScorer` 后，在 `test_scorers.py` 覆盖满分/部分分/不满足/异常输入，并同步 `test_models.py` 的配置 Schema；
- 新增门禁规则：在 `test_gate.py` 覆盖触发/不触发/边界/与多规则组合；
- 新增 Target 适配器：在 `test_targets.py` 用 MockTransport 验证请求/轮询/终态/超时/错误映射，不连真实服务；
- 任何文件格式（suite/baseline/report/trace）变化：同步更新 `test_models.py`、`test_reporter.py`、`test_cli.py` 与 `docs/reference/`。
