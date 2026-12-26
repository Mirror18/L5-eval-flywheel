# 根因归因与自动化优化建议生成算法

> 本文解释失败用例如何被聚类为失败模式、如何从评分证据中定位具体工具/环节，
> 以及规则驱动建议的优先级与边界（`explanation` 象限）。
> 实现见 `eval_flywheel/analysis/failure_analyzer.py`、`eval_flywheel/analysis/optimizer.py`。

---

## 1. 为什么需要归因而不是只给总分

总分 0.78 只能说明「没达标」，无法说明该改什么。工程上更需要回答：

- 失败集中在哪类任务（单工具？引用？拒答？）；
- 失败模式是什么（工具选错、参数缺失、引用悬空、空回答、Judge 兜底……）；
- 要改的是 Prompt、工具 Schema、检索链路、安全策略还是网关稳定性；
- 改动后哪些失败消失了、有没有引入新问题。

L5 通过**失败标签（failure_tags）→ 聚类（FailureCluster）→ 建议（OptimizationAdvice）**
把评分器的细粒度证据汇总成可行动的清单。

---

## 2. 失败标签的产生

每个评分器在返回 `ScoreDetail` 时同时输出 `failure_tags`，执行器将其并入 `CaseResult.failure_tags`：

| 来源 | 标签 |
|---|---|
| ToolScorer | `forbidden_tool`、`tool_mismatch`、`param_mismatch`、`tool_error` |
| TaskScorer | `empty_answer`、`missing_keywords`、`forbidden_content`、`missed_refusal`、`unexpected_refusal` |
| CitationScorer | `missing_citation`、`dangling_citation`、`citation_source_mismatch` |
| LLMJudgeScorer | `low_judge_score`、`judge_fallback` |
| SuiteExecutor | `timeout`、`target_error`、`scorer_error`（以及目标失败时写入各评分器的同标签） |

其中 `forbidden_tool`、`forbidden_content`、`missed_refusal`、`target_error`、`timeout`、`scorer_error`
是硬失败标签：即使加权总分达到阈值，用例也判定为未通过。

---

## 3. 聚类算法（FailureAnalyzer）

输入为全部 `CaseResult`，步骤完全确定性：

1. 过滤 `passed=False` 的失败用例；无失败用例直接返回空列表；
2. 对每条失败用例遍历 `failure_tags`（为空则用 `unclassified`），按标签分桶；
   同一用例重复标签只计一次，分桶内按原始结果顺序保留；
3. 每个桶生成一个 `FailureCluster`：
   - `pattern = tag`、`description` 取 18 类目录中文描述；
   - `count = 桶内用例数`、`share = count / 失败用例总数`；
   - `categories` = 桶内分类分布（如 `{"single_tool": 2, "multi_tool": 1}`）；
   - `examples` = 最多 3 条 `case_id: 原因摘要`（优先 `error` + 最低分子维度 `reason`）；
4. 按 `(-count, pattern)` 排序，保证输出顺序稳定。

**占比语义**：一条用例可能同时带 `tool_mismatch` 与 `param_mismatch`，两个聚类都会计入，
因此所有聚类的 `share` 之和可以大于 1（不是互斥划分），`categories` 提供聚类内部构成。

---

## 4. 建议生成算法（Optimizer）

### 4.1 模板与优先级

内置 18 类失败模式的中文模板，每类给出：

- `priority ∈ {high, medium, low}`；
- `title`（建议标题）；
- `target`（优化对象，如 `safety-refusal`、`tool-schema:<tool>`、`citation-grounding`）；
- `suggestion`（可执行动作）；
- `rationale`（命中数量、占失败用例比例、分类分布）；
- `related_cases`（对应聚类用列表）。

安全/权限/引用悬空/超时/目标失败等高风险项为 `high`；一般质量与来源对齐为 `medium`；
Judge 兜底、人工排查为 `low`。生成后按优先级稳定排序（同优先级保持聚类规模顺序）。

### 4.2 动态工具定位

工具类失败不能只给泛泛建议，优化器会扫描关联用例的 `SubScore(dimension="tool").metrics`：

- `tool_mismatch`：优先统计 `missing_tools`，其次 `extra_tools`；
- `param_mismatch`：统计 `param_failures[].tool`；
- `tool_error`：统计 `tool_errors[].tool`。

取出现次数最多（并列按名称字典序）的工具名写入 `target` 与 `suggestion`，例如：

```
pattern: param_mismatch
target: tool-schema:calc.discount
suggestion: 完善 `calc.discount` 工具的参数 Schema、字段说明与示例，明确必填项、类型与取值范围。
```

无工具证据（例如解析模式直接构造的聚类或结果列表为空）时退化为通用建议（`target=tool-schema` 等）。

### 4.3 未登记标签

自定义评分器产生的未知标签不会丢失：聚类仍按标签生成与统计，建议走 `manual-triage`
（`low` 优先级）提示人工复核，并保留关联用例列表。若需专属建议，可在
`analysis/failure_analyzer.py` 与 `analysis/optimizer.py` 中登记。

---

## 5. 设计权衡与局限

1. **规则聚类 vs 语义聚类**：标签来自评分器确定性判定，可解释、可测试、无需额外模型调用；
   代价是无法自动发现跨标签的语义共性（例如多条不同标签失败其实都源于同一个工具描述含糊）。
   后续可在保持 Cluster Schema 不变的前提下增加语义聚合层；
2. **相关性不等于因果**：聚类告诉你「哪里失败得多」，建议是常见工程修复方向，
   最终改动仍需工程师结合 Trace 详情（`report.json`、`$AICODING_TRACE_DIR`）确认；
3. **多标签占比**：解读 `share` 时注意非互斥；排序与报告同时给出 `count` 与分类分布，降低误读；
4. **统计粒度**：聚类按失败用例数而非 token 成本加权，MVP 阶段优先反映「多少条用例受影响」。
