# Trace 协议与 kind=eval 规范

> 本文档定义 L5 评测飞轮读写的 Trace 事件格式、采集规则与 Badcase 元数据（`reference` 象限）。
> 字段契约对齐父仓库 `docs/integration.md`；实现位于 `eval_flywheel/models/trace.py`、
> `traces/collector.py`、`traces/writer.py`、`traces/importer.py`。

---

## 1. 统一 JSONL 事件（15 字段）

每行一条 JSON，字段固定如下：

| 字段 | 类型 | 说明 |
|---|---|---|
| `ts` | string | 事件时间戳（ISO8601，建议秒级 UTC `...Z`） |
| `trace_id` | string | 全链路追踪 ID（如 `tr_xxx` / `tr_eval_<16hex>`） |
| `span_id` | string | 当前 Span ID（如 `sp_xxx` / `sp_eval_<12hex>`） |
| `parent_id` | string \| null | 父 Span ID；根 Span 为 `null` |
| `layer` | string | 产出层：`L0/L1/L2/L3/L4/L5` |
| `kind` | string | 允许值：`llm`、`tool`、`agent_run`、`workflow_step`、`workflow_run`、`approval`、`eval` |
| `name` | string | 事件名（工具 Span 形如 `server.tool`，评测事件为 `case_evaluate`） |
| `model` | string \| null | 模型名（无模型调用时为 `null`） |
| `input_tokens` | int | 输入 Token（`>= 0`） |
| `output_tokens` | int | 输出 Token（`>= 0`） |
| `cost_usd` | float | 成本 USD（`>= 0`） |
| `latency_ms` | float | 耗时毫秒（`>= 0`） |
| `status` | string | 事件状态，成功通常为 `"ok"`，失败可为 `"error"` / `"failed"` 等 |
| `error` | string \| null | 错误信息（无错误为 `null`） |
| `attrs` | object | 扩展属性字典 |

`TraceEvent` 模型对上述核心字段做类型校验，并校验 `kind ∈ 允许集合`；
未知的额外顶层字段会被忽略（向后兼容上游扩展）。

---

## 2. L5 评测事件（`layer="L5"`, `kind="eval"`）

### 2.1 写入规则

- 目录：`$AICODING_TRACE_DIR`（默认 `./traces`），文件名：`AICODING_TRACE_FILENAME`（默认 `trace.jsonl`）；
- 方式：**追加写入 JSONL**，绝不复写或修改既有业务 Trace 文件；写入使用进程内线程锁；
- 写入失败（如磁盘错误/文件被目录占用）只记录 warning，不抛出异常、不中断评测；
- 每条用例一个事件：`span_id = sp_eval_<12hex>`，`name = case_evaluate`，`trace_id` 与本次用例一致
  （`tr_eval_<16hex>`，与透传给被测目标的 `trace_id` 相同）；
- `parent_id`：若采集到目标 Trace 调用树，则取根 Span 中首个 `agent_run`/`workflow_run` 的
  `span_id`（否则取首个根 Span）；目标无 Trace 时为 `null`；
- `status`：用例完成评分写 `"ok"`（即使未通过）；目标执行失败/超时写 `"error"` 并填 `error`；
- `input_tokens / output_tokens / cost_usd / latency_ms`：取自被测目标响应；
- `model`：字段保留为 `null`；`attrs.judge_model` 记录启用的 Judge 模型名（未启用为 `null`）。

### 2.2 `attrs` 字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `case_id` | string | 用例 ID |
| `case_name` | string | 用例名称 |
| `category` | string | 用例分类 |
| `score` | float | 用例总分（6 位小数） |
| `passed` | bool | 是否通过 |
| `dimensions` | map[string, float] | 各维度得分 |
| `failure_tags` | list[string] | 失败标签 |
| `judge_model` | string \| null | Judge 模型名 |
| *(其他)* | any | `TraceWriter.record_eval_event(attrs=...)` 传入的扩展字段会合并写入 |

### 2.3 事件示例

```json
{
  "ts": "2026-12-27T02:00:00Z",
  "trace_id": "tr_eval_0194123456789abc",
  "span_id": "sp_eval_9876543210ab",
  "parent_id": "sp_1a2b3c4d5e6f7a8b",
  "layer": "L5",
  "kind": "eval",
  "name": "case_evaluate",
  "model": null,
  "input_tokens": 120,
  "output_tokens": 80,
  "cost_usd": 0.0,
  "latency_ms": 320.5,
  "status": "ok",
  "error": null,
  "attrs": {
    "case_id": "single_calc_multiply",
    "case_name": "乘法计算",
    "category": "single_tool",
    "score": 1.0,
    "passed": true,
    "dimensions": {"tool": 1.0, "task": 1.0, "citation": 1.0},
    "failure_tags": [],
    "judge_model": "qwen2.5-72b-instruct"
  }
}
```

---

## 3. TraceCollector 采集规则

- 扫描目录：`trace_dir.rglob("*.jsonl")`，按文件路径排序读取，因此同一 trace_id 的事件可跨多个
  JSONL 文件合并；
- 跳过规则：空行、非法 JSON、非对象 JSON、`TraceEvent` 校验失败的行都会跳过并累计 `skipped_lines`；
- 目录不存在或不是目录时返回空事件列表（不报错）；
- `load_trace(trace_id)`：过滤 `event.trace_id == trace_id` 后交给 `TraceTree.build()`；
  无匹配事件返回 `None`；
- `load_all_groups()`：返回按 `trace_id` 字典序排序的分组事件字典（组内保持读取顺序）。

### 3.1 调用树构建 `TraceTree.build(trace_id, events)`

1. 过滤同一 `trace_id` 事件；按 `(ts, span_id)` 排序；
2. 每个不重复 `span_id` 建立一个节点（重复 `span_id` 只保留首个事件）；
3. 父节点存在且非自身时挂载为子节点；否则作为根节点；
4. 若挂载会形成环（含祖先链回指自身），该节点安全降级为根节点；
5. 根与子节点顺序由排序键保证确定性（时间相同则按 `span_id` 字典序）。

`TraceTree` 辅助能力：`iter_spans()` / `events()`（深度优先）、`spans_by_kind(kind)`、
`tool_names()`、`has_errors()`（任一事件 `status != "ok"` 或 `error` 非空）、
`total_cost_usd`（全部事件成本之和）、`total_latency_ms`（根 Span 耗时之和）。

---

## 4. Badcase 沉淀筛选与元数据

### 4.1 故障链路判定

对同 `trace_id` 的事件逐条检查，满足任一条件即视为故障链路：

- `status.strip().lower()` 不在 `{ok, success, completed, succeeded, done}`；
- `error` 非空字符串；
- `latency_ms > latency_threshold_ms`（CLI 默认 `30000`；设为 `0` 关闭耗时过滤）。

### 4.2 任务 Prompt 抽取

按事件顺序在 `attrs` 中查找键 `task`、`prompt`、`user_prompt`、`user_task`、`query`、`input`：
- 值为非空字符串 → 直接采用；
- 值为字典 → 继续查找其内部的 `task` / `prompt` / `query` 非空字符串。

全部缺失时生成占位任务 `[待补充任务描述] trace_id=<id>；失败原因: <首条原因>`，
并置 `metadata.needs_review = true`。

### 4.3 生成用例的默认结构

- `id`: `badcase_<sanitized_trace_id>`（仅保留字母数字和 `_.-`，其余替换为 `_`）；
- `name`: `Badcase <trace_id>`；`category`: 优先取事件 `attrs.category` 合法枚举值，否则 `general`；
- `tags`: `["badcase", "imported"]`；`expected_tools=[]`、`expected_answer=null`、`should_refuse=false`；
- `metadata`：
  - `source`: `"badcase_import"`
  - `source_trace_id`: 原 trace_id
  - `needs_review`: bool（Prompt 是否缺失）
  - `badcase_reasons`: 去重后的失败原因字符串列表（如 `agent_run:agent_run error=crash`、`llm:chat latency=...`）
  - `failed_spans`: 前 10 个故障 Span 摘要（`span_id/kind/name/status/error/latency_ms`）
  - `failed_span_count`: 故障 Span 总数
  - `observed_tools`: 观察到的 `kind=tool` 事件名（按出现顺序去重）

### 4.4 导出 YAML

- 文件不存在：创建 `{name: "imported-badcases", version: "1.0", description: "...", cases: [...]}`；
- 文件已存在：校验顶层为映射、`cases` 为列表，保留原有全部顶层字段（如自定义 `name/metadata/weights`），
  按 `id` 去重追加新草案；无新增时不改写文件；
- 空输入且文件不存在时不创建文件；YAML 语法/结构错误抛出 `ValueError`（CLI 退出码 `2`）。
