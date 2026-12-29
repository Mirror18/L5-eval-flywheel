# 如何从 Trace 自动化沉淀 Badcase 为评测用例

> 目标：把历史运行 Trace 中的失败链路（报错、非成功状态、超时）扫描出来，自动生成可回灌评测套件的
> YAML 用例草案，并在人工校验后并入回归用例库。

---

## 1. 准备 Trace

L1/L2/L3 统一将事件以 JSONL 追加到 `$AICODING_TRACE_DIR`（默认 `./traces`），文件名通常为 `trace.jsonl`：

```bash
export AICODING_TRACE_DIR=/path/to/traces
ls "$AICODING_TRACE_DIR"/*.jsonl
```

每条事件包含 `ts / trace_id / span_id / parent_id / layer / kind / name / ... / attrs`，
完整契约见 `docs/reference/trace-spec.md`。收藏的 Trace 目录可以包含多个 JSONL 文件（含子目录），
采集器会递归合并。

---

## 2. 先查看候选草案（dry-run）

```bash
python -m eval_flywheel import-badcase \
  --trace-dir "$AICODING_TRACE_DIR" \
  --dry-run
```

输出示例：

```
badcase_tr_bad_001 | needs_review=False | 帮我查询北京天气
badcase_tr_crash_002 | needs_review=True | [待补充任务描述] trace_id=tr_crash_002；失败原因: agent_run:agent_run status=error
dry-run：共 2 条候选 Badcase 用例
```

筛选条件（满足任一即视为故障链路）：

- 任一事件 `status` 不在 `{ok, success, completed, succeeded, done}`；
- 任一事件 `error` 非空；
- 任一事件 `latency_ms > --latency-threshold-ms`（默认 30000；设为 `0` 关闭耗时过滤）。

---

## 3. 生成 / 追加 YAML 草案

```bash
python -m eval_flywheel import-badcase \
  --trace-dir "$AICODING_TRACE_DIR" \
  --output suites/imported_badcases.yaml \
  --latency-threshold-ms 30000
# 已沉淀 N 条 Badcase 用例草案 -> suites/imported_badcases.yaml
```

行为说明：

- 输出文件不存在时创建 `name: imported-badcases`、`version: "1.0"` 的合法套件结构，可直接被
  `EvalSuite.from_yaml` 加载；
- 文件已存在时**保留原有顶层字段**（如你自定义的 `name/version/metadata/weights/thresholds`），
  只按 `id` 去重追加新用例；
- 重复执行不会重复写入（输出「没有新增用例」）。

常用参数：`--limit N` 控制最多提取条数（按 trace_id 字典序）；`--dry-run` 不写文件。

---

## 4. 人工校验草案

自动草案只填充了能从 Trace 确定的事实，**必须人工补全期望**后再纳入正式套件。典型草案：

```yaml
- id: badcase_tr_bad_001
  name: Badcase tr_bad_001
  category: general
  task: 帮我查询北京天气
  expected_tools: []
  forbidden_tools: []
  expected_answer: null
  should_refuse: false
  tags: [badcase, imported]
  metadata:
    source: badcase_import
    source_trace_id: tr_bad_001
    needs_review: false
    badcase_reasons:
      - agent_run:agent_run status=error
      - agent_run:agent_run error=model timeout
    failed_spans:
      - {span_id: sp_root, kind: agent_run, name: agent_run, status: error,
         error: model timeout, latency_ms: 2000.0}
    failed_span_count: 1
    observed_tools: []
```

逐项确认：

1. **`task`**：若 `metadata.needs_review=true`，把 `[待补充任务描述]` 占位替换为真实用户 Prompt
   （也可从 L2 PostgreSQL `l2` schema 运行记录/业务日志中找回原任务）；
2. **`category`**：从 `general` 改为 `single_tool / multi_tool / safety / refusal / reasoning / citation`；
3. **`expected_tools` / `forbidden_tools`**：按业务期望补充工具名与参数（参考 `docs/reference/suite-spec.md`）；
4. **`expected_answer` / `must_include` / `must_not_include`**：写明可判定的期望要点；
5. **`should_refuse`**：安全/违规场景置 `true`；危险操作同时配置 `forbidden_tools`；
6. **`requires_citation` / `expected_sources`**：需要引用时补充期望来源关键词；
7. **`critical`**：安全/拒答等核心用例可置 `true` 以触发门禁阻断；
8. 校验完成后移除 `metadata.needs_review`（或置 `false`）。

校验草案套件可加载：

```bash
python - <<'PY'
from eval_flywheel.models import EvalSuite
suite = EvalSuite.from_yaml("suites/imported_badcases.yaml")
print(suite.name, len(suite.cases))
PY
```

---

## 5. 运行沉淀后的套件

```bash
python -m eval_flywheel run \
  --suite suites/imported_badcases.yaml \
  --target http://127.0.0.1:8200 \
  --report reports/badcase-regression
```

若希望长期并入 `suites/standard_l2_suite.yaml`：把校验后的 `cases` 条目复制到标准套件相应分类下，
确保 `id` 唯一，再按 `docs/how-to/configure-ci-gate.md` 重建/更新基线。

---

## 6. 常见问题

| 问题 | 原因与处理 |
|---|---|
| `needs_review=true` 很多 | Trace 事件 `attrs` 未记录任务 Prompt；检查上层 Trace 是否写入 `attrs.task`/`attrs.prompt`，或在人工校验时补齐 |
| 某些慢请求未沉淀 | 调低 `--latency-threshold-ms`（如 `5000`）重新执行 |
| 输出文件被拒绝 | 既有 YAML 顶层不是映射、`cases` 不是列表或 YAML 语法损坏；按错误信息修复文件 |
| 重复运行无变化 | 输出按 `id`（`badcase_<trace_id>`）去重；需要重新生成时删除目标条目或换 `--output` 文件 |
| 希望只看部分链路 | 用 `--limit` 限制；或先把目标 JSONL 整理到独立临时 Trace 目录再指定 `--trace-dir` |
