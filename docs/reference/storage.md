# L5 评测飞轮 · 存储设计（无数据库）

> 事实清单；L5 **不使用任何数据库**（无 SQLite / PostgreSQL / 向量库），所有输入与产物均为本地文件。
> 审查日期：2026-12-29。实现见 `eval_flywheel/cli.py`、`eval_flywheel/reporter/`、`eval_flywheel/traces/`。

## 1. 为什么无数据库

评测飞轮的输入是版本化 YAML 套件，输出是一次性不可变评测报告与追加式 Trace JSONL；
跨运行对比通过读取两份 `report.json` 计算 Delta（`BaselineComparator.compare`），
不需要事务、索引或并发写账本。零数据库依赖使 CI 门禁（`.github/workflows/eval-gate.yml`）可直接以文件为artifact。

## 2. 文件布局

| 路径 | 格式 | 内容 | 写入方 |
|---|---|---|---|
| `suites/*.yaml` | YAML | 评测套件与用例定义；标准套件 `suites/standard_l2_suite.yaml`（34 条）；`import-badcase --output` 默认 `suites/imported_badcases.yaml` | 人工维护 / `eval import-badcase` |
| `reports/<run>/report.json` | JSON | 完整 `EvalReport`（总分、维度分、逐用例结果、门禁结果、Trace 关联） | `JsonReporter.export`（`eval run --report` 默认 `./reports/latest`；`eval report --output` 默认 `./reports/rendered`） |
| `reports/<run>/report.md` | Markdown | 人类可读报告渲染 | `MarkdownReporter.write` |
| `reports/<run>/failed_cases.json` | JSON 数组 | 所有 `passed=false` 的 `CaseResult` 序列化 | `cli.py:_write_reports` |
| `<compare --output>` / `comparison.json` | JSON | 当前报告 vs 基线报告的 Delta 差异（`BaselineReportDiff`：得分差、维度差、提升/退化用例列表） | `eval compare --output`；路径无 `.json` 后缀时写入 `<output>/comparison.json` |
| `baselines/l2_baseline.json` | JSON | 参考基线报告（离线 Mock `baseline` 模式生成，总分 0.893382、30/34）；详见 `baselines/README.md` | 人工固化 |
| `$AICODING_TRACE_DIR/trace.jsonl` | JSONL | 跨层统一 Trace；L5 自身以 `kind=eval` **只追加**写入，同时只读解析该目录构建调用树 | `traces/writer.py:TraceWriter`、`traces/collector.py:TraceCollector`；目录由 `EvalConfig.trace_dir`（默认 `./traces`）或 `AICODING_TRACE_DIR` 决定，`trace_filename` 默认 `trace.jsonl` |
| `eval_config.toml` | TOML | 可选本地配置（环境变量优先） | 人工维护（`.gitignore` 忽略） |

`reports/` 与 `traces/` 均被 `.gitignore` 忽略；套件与基线入库作为版本化事实。

## 3. 各文件 Schema 索引

| 文件 | Schema 权威文档 |
|---|---|
| 套件 YAML | [`suite-spec.md`](suite-spec.md) |
| `report.json` / `failed_cases.json` | [`report-schema.md`](report-schema.md) |
| `trace.jsonl`（含 `kind=eval`） | [`trace-spec.md`](trace-spec.md) |
| 指标口径与 Delta | [`metrics.md`](metrics.md) |
| CLI 参数与退出码 | [`cli.md`](cli.md) |

## 4. 生命周期与清理建议

1. **套件**：随版本库演进，变更需评审；`imported_badcases.yaml` 由失败 Trace 沉淀，可作为新增回归用例合入标准套件。
2. **基线**：`baselines/l2_baseline.json` 仅在模型/Prompt 有意升级时重新生成替换（见 `baselines/README.md`），
   其余运行不要覆盖基线。
3. **运行报告**：`reports/<run>/` 为一次性产物，可按日期目录归档；CI 中作为 artifact 上传后即可清理本地目录。
4. **Trace**：`<trace_dir>/trace.jsonl` 由 L0–L5 共享、**只追加不复写**；按磁盘需要定期归档/清理旧文件，
   L5 采集器只读解析，无自动轮转。
5. **清理顺序**：先归档 `reports/` 与需要的 `trace.jsonl`，再删除旧运行目录；基线文件不参与自动清理。

## 5. 与数据库设计审计的关系

L0 与 L5 均属「无需 DB」层：L0 的状态在显存与进程内存、Trace JSONL 落盘；
L5 的状态在 YAML/JSON/JSONL 文件（`eval_suites` 也已进入 PG `eval` schema，但 L5 CLI 仍以文件为运行输入/产物）。
L1–L4 的 PostgreSQL 表结构分别见各层 `docs/reference/database-schema.md`，父仓库汇总见 `docs/database-redesign-relational-schema.md`。
