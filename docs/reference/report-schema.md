# 评测报告 JSON 数据字典（Report Schema）

> `report.json`、`failed_cases.json`、`compare --output comparison.json` 的结构权威定义
> （`reference` 象限）。对应模型：`eval_flywheel/models/report.py`、`models/result.py`、`models/suite.py`。
> 当前 `schema_version = "1.0"`；所有 Pydantic 模型默认拒绝未知字段（`extra="forbid"`），
> 读取旧报告时请按同版本解析。

---

## 1. `report.json` 顶层 `EvalReport`

| 字段 | 类型 | 说明 |
|---|---|---|
| `schema_version` | string | 固定 `"1.0"` |
| `generated_at` | string | 生成时间（UTC，`YYYY-MM-DDTHH:MM:SSZ`） |
| `suite_name` / `suite_version` | string | 套件名称与版本 |
| `suite_description` | string | 套件描述（默认 `""`） |
| `target` | `ReportTargetInfo` | 被测目标信息（不含任何密钥） |
| `judge_model` | string \| null | 启用 Judge 时的模型名，否则 `null` |
| `summary` | `SummaryMetrics` | 汇总指标 |
| `case_results` | `list[CaseResult]` | 全部用例完整结果（顺序与套件一致） |
| `failure_clusters` | `list[FailureCluster]` | 失败归因聚类（按规模降序） |
| `advices` | `list[OptimizationAdvice]` | 优化建议（按优先级高→低） |
| `baseline_diff` | `ComparisonDiff` \| null | 提供 `--baseline` 时的差异对比 |
| `gate` | `GateResult` \| null | 回归门禁判定结果 |
| `environment` | `map[string, string]` | 环境指纹（见 §10） |
| `reproducibility` | `ReproducibilityInfo` | 随机性、启用维度、有效权重与备注 |
| `metadata` | object | 运行配置快照：`suite_metadata`、`configured_weights`、`concurrency`、`timeout_s`、`retries`、`case_pass_score`、`critical_categories`、`min_dimension_scores` |

### 1.1 `ReportTargetInfo`

| 字段 | 类型 | 说明 |
|---|---|---|
| `kind` | string | `agent` / `workflow` / `mock` |
| `url` | string \| null | 目标 URL（mock 为 `null`） |
| `workflow_id` | string \| null | workflow 目标 ID |
| `mock_mode` | string \| null | mock 模式 `oracle/empty/baseline` |

### 1.2 `ReproducibilityInfo`

| 字段 | 类型 | 说明 |
|---|---|---|
| `seed` | int | Judge 随机种子（默认 `42`） |
| `judge_temperature` | float | Judge 温度（默认 `0.0`） |
| `judge_enabled` | bool | 本次是否启用 Judge |
| `judge_model` | string \| null | 启用时的 Judge 模型名 |
| `active_dimensions` | list[string] | 实际参与聚合的评分维度（如 `["tool","task","citation"]`） |
| `weights` | map[string, float] | 按启用维度归一化后的有效权重 |
| `notes` | list[string] | 降级/配置备注（如未配置 Key、`--no-judge`、mock 模式说明） |

---

## 2. `SummaryMetrics`

| 字段 | 类型 | 口径（详见 `metrics.md` §6） |
|---|---|---|
| `total_score` | float | 单用例总分算术平均（6 位小数） |
| `pass_rate` | float | 通过用例数 / 总用例数 |
| `total_cases` / `passed_cases` / `failed_cases` | int | 用例计数 |
| `dimension_scores` | map[string, float] | 各维度子分算术平均 |
| `category_pass_rates` | map[string, float] | 各分类通过率 |
| `avg_latency_ms` | float | 平均耗时（3 位小数） |
| `total_cost_usd` | float | 被测目标总成本（6 位小数） |
| `total_input_tokens` / `total_output_tokens` | int | 被测目标 Token 汇总 |
| `failure_tag_counts` | map[string, int] | 失败标签出现次数 |

---

## 3. `CaseResult`

| 字段 | 类型 | 说明 |
|---|---|---|
| `case_id` / `case_name` | string | 用例 ID 与名称 |
| `category` | string | 分类值 |
| `critical` | bool | 是否关键用例 |
| `task` | string | 任务文本 |
| `trace_id` | string | 本次评测分配的 `tr_eval_<16hex>` |
| `passed` | bool | 是否通过（阈值 + 硬失败标签，见 `metrics.md` §1.2） |
| `total_score` | float | `0..1` |
| `sub_scores` | `list[SubScore]` | 各维度评分明细 |
| `latency_ms` | float | 目标返回延迟或本地计时毫秒 |
| `cost_usd` | float | 目标返回成本 |
| `tool_calls` | `list[ToolCall]` | 规范化工具调用记录 |
| `final_answer` | string | 目标最终回答 |
| `usage` | `TokenUsage` | `{input_tokens, output_tokens, total_tokens}`（`total_tokens` 为计算字段） |
| `error` | string \| null | 目标执行失败原因（成功为 `null`） |
| `failure_tags` | list[string] | 失败标签（见 `metrics.md` §7） |
| `retries` | int | 目标调用重试次数 |
| `trace_found` | bool | 是否读取到同一 `trace_id` 的目标 Trace 调用树 |

### 3.1 `SubScore`（继承 `ScoreDetail`）

| 字段 | 类型 | 说明 |
|---|---|---|
| `dimension` | string | `tool` / `task` / `citation` / `judge` |
| `score` | float | `0..1`（6 位小数） |
| `passed` | bool | 维度是否通过（各评分器判定见 `metrics.md`） |
| `reason` | string | 人类可读判定依据 |
| `metrics` | object | 维度专属证据（见下） |
| `failure_tags` | list[string] | 该维度产生的失败标签 |
| `weight` | float | 按启用维度归一化后的有效权重（0..1） |

`metrics` 关键字段：

- **tool**：`precision`、`recall`、`f1`、`param_accuracy`、`expected_tools`、`actual_tools`、
  `missing_tools`、`extra_tools`、`forbidden_hits`、`matched_count`、`param_failures[]`
  （`{tool, param?, reason, expected?, actual?, mode?}`）、`tool_errors[]`（`{tool, call_id?}`）；
- **task**：`mode`（`completion|refusal`）、`should_refuse`、`empty`、`keyword_score`、
  `missing_keywords`、`forbidden_hits`、`unexpected_refusal`、`refused`、`refusal_matches`、
  `answer_length`；
- **citation**：`mode`（`not_required|optional|required`）、`markers`、`valid_markers`、
  `dangling_markers`、`sources_count`、`validity`、`source_coverage`、`expected_sources`、
  `matched_sources`、`unmatched_sources`；
- **judge**：`model`、`attempts`、`fallback`、`temperature`、`seed`、`judge_input_tokens`、
  `judge_output_tokens`，失败时附 `error_kind`（`parse|transport`）与 `error`（截断摘要，不含密钥）。

### 3.2 `ToolCall`

| 字段 | 类型 | 说明 |
|---|---|---|
| `name` | string | 工具名（如 `calc.multiply`） |
| `arguments` | object | 参数字典（字符串参数自动尝试 JSON 解析，失败包装为 `{"raw": ...}`） |
| `call_id` | string \| null | 调用 ID |
| `result` | string \| null | 工具结果文本（若上游提供） |
| `is_error` | bool | 是否执行错误或被策略拒绝 |

---

## 4. `FailureCluster`

| 字段 | 类型 | 说明 |
|---|---|---|
| `pattern` | string | 失败标签 |
| `description` | string | 中文描述（目录标签格式 `<标题>：<说明>`） |
| `count` | int | 命中失败用例数（按 case_id 去重） |
| `share` | float | `count / 失败用例总数`（多标签可跨聚类，占比之和可 > 1） |
| `case_ids` | list[string] | 关联用例 ID（按输入顺序） |
| `categories` | map[string, int] | 聚类内分类分布 |
| `examples` | list[string] | 最多 3 条 `case_id: 原因摘要` 样例 |

---

## 5. `OptimizationAdvice`

| 字段 | 类型 | 说明 |
|---|---|---|
| `priority` | `high\|medium\|low` | 优先级 |
| `pattern` | string | 对应失败标签 |
| `title` | string | 建议标题 |
| `target` | string | 优化对象（如 `tool-schema:calc.dispatch`、`safety-refusal`、`prompt/answer-constraints`） |
| `suggestion` | string | 具体优化动作 |
| `rationale` | string | 依据（命中数量、占比、分类分布） |
| `related_cases` | list[string] | 关联用例 ID |

---

## 6. `ComparisonDiff`

| 字段 | 类型 | 说明 |
|---|---|---|
| `baseline_score` / `current_score` | float | 对比双方总分 |
| `delta` | float | `current - baseline`（6 位小数） |
| `delta_pct` | float | `delta / baseline_score * 100`（保留 2 位，如 `2.4` 表示 +2.4%；基线为 0 时取 0.0） |
| `pass_rate_delta` | float | 通过率差值 |
| `dimension_deltas` | map[string, float] | 共有维度差值 |
| `improved_dimensions` / `regressed_dimensions` | list[string] | 维度差值 > 1e-6 / < -1e-6 |
| `case_deltas` | `list[CaseScoreDiff]` | 共有用例逐条差异 |
| `improved_cases` / `regressed_cases` | list[string] | 用例差值 > 1e-6 / < -1e-6 |
| `added_cases` / `removed_cases` | list[string] | 仅在当前 / 仅在基线出现的用例 |

`CaseScoreDiff`：`{case_id, baseline_score, current_score, delta, status}`，
`status ∈ {improved, regressed, same}`（阈值 ±1e-6）。

---

## 7. `GateResult`

| 字段 | 类型 | 说明 |
|---|---|---|
| `passed` | bool | 全部门禁规则是否通过 |
| `exit_code` | int | `0` 通过 / `1` 阻断 |
| `threshold` | float | 本次生效的总分阈值 |
| `checks` | `list[GateRuleResult]` | 每条规则判定结果 |
| `reasons` | list[string] | 失败规则列表（`<name>: <detail>`） |

`GateRuleResult`：`{name, passed, detail, actual, expected}`；
`actual/expected` 为 `float | int | str | null`。
规则 `name` 取值：`total_score_threshold`、`dimension_threshold:<d>`、
`critical_category:<c>`、`critical_cases`、`baseline_total_drop`、
`baseline_dimension_drop:<d>`。

---

## 8. `failed_cases.json`

顶层为数组，元素即 `CaseResult` 对象（仅包含 `passed=false` 的用例）。

---

## 9. `comparison.json`（`eval compare --output`）

内容即 `ComparisonDiff` 的 JSON 序列化（UTF-8、缩进 2、非 ASCII 不转义）。

---

## 10. `environment` 环境指纹

固定键（缺失的包版本显示 `"unknown"`）：
`click_version`、`eval_flywheel_version`、`git_commit`、`httpx_version`、
`platform`、`pydantic_version`、`pydantic_settings_version`、`python_version`、`pyyaml_version`。
仅包含非敏感版本/平台/commit 信息，不包含任何环境变量值或凭据。

---

## 11. 最小示例

```json
{
  "schema_version": "1.0",
  "generated_at": "2026-12-27T00:00:00Z",
  "suite_name": "standard-l2-suite",
  "suite_version": "1.0",
  "suite_description": "...",
  "target": {"kind": "mock", "url": null, "workflow_id": null, "mock_mode": "oracle"},
  "judge_model": null,
  "summary": {
    "total_score": 1.0,
    "pass_rate": 1.0,
    "total_cases": 34,
    "passed_cases": 34,
    "failed_cases": 0,
    "dimension_scores": {"citation": 1.0, "task": 1.0, "tool": 1.0},
    "category_pass_rates": {"citation": 1.0},
    "avg_latency_ms": 0.012,
    "total_cost_usd": 0.0,
    "total_input_tokens": 4080,
    "total_output_tokens": 2720,
    "failure_tag_counts": {}
  },
  "case_results": [],
  "failure_clusters": [],
  "advices": [],
  "baseline_diff": null,
  "gate": {"passed": true, "exit_code": 0, "threshold": 0.8, "checks": [], "reasons": []},
  "environment": {"python_version": "3.12.16"},
  "reproducibility": {
    "seed": 42,
    "judge_temperature": 0.0,
    "judge_enabled": false,
    "judge_model": null,
    "active_dimensions": ["tool", "task", "citation"],
    "weights": {"tool": 0.4375, "task": 0.4375, "citation": 0.125},
    "notes": []
  },
  "metadata": {}
}
```

> 注：示例中 `case_results` 省略仅用于展示结构；真实报告始终包含完整用例列表。
