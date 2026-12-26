# P4 阶段报告：Trace 采集、沉淀与失败归因分析

- **阶段**：P4（Trace 采集、沉淀与失败归因分析）
- **日期**：2026-12-27
- **状态**：✅ 已完成
- **测试结果**：`.venv/bin/python -m pytest -q` → `71 passed`

---

## 1. 目标

打通全链路 Trace 数据交换通道，将历史失败 Trace 沉淀为回归用例草案，并对评测失败用例进行聚类归因与优化建议生成：

1. `traces/collector.py`：扫描 `$AICODING_TRACE_DIR` 下 JSONL 文件，按 `trace_id` 构建 Span 调用树。
2. `traces/writer.py`：向同一目录追加 `layer="L5"`, `kind="eval"` 标准事件。
3. `traces/importer.py`：筛选故障链路并抽取为 `EvalCase` 草案，支持追加写入/新建 YAML。
4. `analysis/failure_analyzer.py`：按失败标签聚类并统计分类分布与样例。
5. `analysis/optimizer.py`：规则驱动生成结构化优化建议（含动态工具名定位）。
6. 测试：`tests/test_trace.py`、`tests/test_analyzer.py`。

---

## 2. 做了什么

### 2.1 新增文件

| 文件 | 职责 |
|---|---|
| `eval_flywheel/traces/collector.py` | `TraceCollector.load_events/load_trace/load_all_groups`；递归扫描 `*.jsonl`，跳过空行/坏 JSON/非对象/非法事件并统计 `skipped_lines` |
| `eval_flywheel/traces/writer.py` | `TraceWriter.record_eval_event()` 追加 `layer=L5, kind=eval` 事件到 `trace.jsonl`；线程锁 + 写失败仅告警 |
| `eval_flywheel/traces/importer.py` | `BadcaseImporter.extract_cases()` 按「status 非成功 / error 非空 / latency 超阈值」筛选并生成草案；`export_yaml()` 新建或追加、去重、保留既有套件字段 |
| `eval_flywheel/analysis/failure_analyzer.py` | `FailureAnalyzer.analyze()` 按 `failure_tags`（无标签归入 `unclassified`）聚类，输出数量、占比、分类分布与最多 3 条样例 |
| `eval_flywheel/analysis/optimizer.py` | `Optimizer.generate_advice()` 按 18 种失败模式模板生成 `high/medium/low` 建议；从工具评分 metrics 中提取 top 工具名写入 target 与 suggestion |
| `tests/test_trace.py` | 采集器/写入器/导入器 7 项测试 |
| `tests/test_analyzer.py` | 归因聚类/建议生成 4 项测试 |

### 2.2 关键语义

- **Trace 采集只读**：`TraceCollector` 不修改任何既有业务 Trace 文件；扫描结果按文件路径排序，多文件同 trace_id 事件可合并成同一棵树。
- **L5 评测事件**：`trace_id` 与目标链路一致，`span_id` 为 `sp_eval_<12hex>`；`parent_id` 由执行器传入目标根 Span；`attrs` 含 `case_id/case_name/category/score/passed/dimensions/failure_tags/judge_model` 及调用方扩展字段。
- **Badcase 筛选**：`status` 不在 `{ok,success,completed,succeeded,done}`、`error` 非空、或 `latency_ms > latency_threshold_ms`（默认 30000，设为 0 关闭耗时过滤）任一满足即为故障链路。
- **任务 Prompt 抽取**：按 `task/prompt/user_prompt/user_task/query/input`（含嵌套 `input.task` 等）从事件 attrs 抽取；缺失时生成 `[待补充任务描述]` 占位并把 `metadata.needs_review=True`。
- **草案元数据**：`metadata` 记录 `source_trace_id`、`badcase_reasons`、`failed_spans`（截取前 10 条）、`failed_span_count`、`observed_tools`、`needs_review`；`tags=["badcase","imported"]`。
- **YAML 导出**：文件不存在时创建 `name/version/description/cases` 结构；已存在时保留原有顶层字段（如 `metadata/weights/thresholds`）并按 `id` 去重追加；无新增时不改写文件；空列表且文件不存在时不创建无效空套件。
- **归因聚类**：一条失败用例可命中多个标签并计入多个聚类；`share = count / 失败用例总数`；按 `(-count, pattern)` 排序保证确定性。
- **建议生成**：优先级顺序 `high → medium → low`，同一优先级保持聚类规模顺序；无工具证据时退化为通用建议；未登记标签走 `manual-triage` 兜底。

---

## 3. 遇到的问题与解决

### 问题 1：`export_yaml` 对空输入会写出无 `cases` 的无效套件
- **现象**：当 `cases=[]` 且目标文件不存在时，原实现会写入只有 `name/version/description` 的 YAML，随后 `EvalSuite.from_yaml` 因 `cases` 为空校验失败。
- **解决**：无新增用例时直接返回 `(path, 0)`，不创建/改写文件；补充单测 `test_badcase_importer_export_yaml_creates_and_appends` 固定该行为。

### 问题 2：既有 Badcase YAML 的顶层元数据可能被覆盖
- **现象**：人工维护的草案文件可能携带自定义 `name/version/metadata/weights/thresholds`，直接重写会丢失信息。
- **解决**：`export_yaml` 读取既有 YAML 后 `dict` 原样保留，仅合并 `cases`；同时校验顶层必须为映射、`cases` 必须为列表、YAML 损坏时抛出带路径的 `ValueError`；补充 `test_badcase_importer_export_preserves_existing_metadata_and_errors`。

### 问题 3：Trace 采集遇到损坏 JSONL 行/未知 kind 时不能崩溃
- **处理**：`load_events()` 对空行、非法 JSON、非对象 JSON、`TraceEvent` 校验失败逐行跳过并累计 `skipped_lines`；单测构造 3 类坏行验证其余事件仍可正常分组建树。写入侧则对目标为同名目录等 `OSError` 场景只记录 warning 并返回事件，不中断评测。

### 问题 4：失败用例同时带多个标签时聚类占比语义
- **处理**：明确 `share = count / 失败用例总数`（多标签时各聚类占比可相加超过 1），并在聚类 `categories` 中保留分类分布，避免误读为互斥占比；文档 `metrics.md` 同步口径。

---

## 4. 交付物与验收对照

| 验收项 | 证据 |
|---|---|
| Trace 采集与建树 | `tests/test_trace.py::test_trace_collector_scans_groups_and_builds_tree`（跨文件、孤儿/坏行、分组排序） |
| `kind=eval` 落盘与回读 | `test_trace_writer_appends_eval_event_and_roundtrips`、`test_trace_writer_collector_integration_and_write_failure` |
| Badcase 自动沉淀 YAML | `test_badcase_importer_extracts_deterministic_cases`、`test_badcase_importer_export_yaml_creates_and_appends` |
| 失败归因聚类与建议 | `tests/test_analyzer.py` 4 项（聚类统计、动态工具建议、全模式模板、兜底） |
| 全量测试通过 | `.venv/bin/python -m pytest -q` → `71 passed` |
