# 如何执行多版本回归对比与退化排查

> 目标：当修改 Prompt、模型、工具或工作流后，对比新旧版本的 `report.json`，
> 快速定位总分/维度/用例级别的退化，并用 `--fail-on-regression` 在本地或 CI 中拦截。

---

## 1. 两种使用方式

### 方式 A：评测时直接带基线（推荐）

```bash
# 1) 在稳定版本（如 main）生成基线报告
python -m eval_flywheel run \
  --suite suites/standard_l2_suite.yaml \
  --target "$AICODING_AGENT_URL" \
  --report reports/v1-baseline

# 2) 改动后运行当前版本，并对比基线
python -m eval_flywheel run \
  --suite suites/standard_l2_suite.yaml \
  --target "$AICODING_AGENT_URL" \
  --baseline reports/v1-baseline/report.json \
  --report reports/v2-candidate
```

`run` 会在 `report.json` 中写入 `baseline_diff`，并执行 `baseline_total_drop` /
`baseline_dimension_drop:*` 门禁规则；低于容忍度时退出码为 `1`。

### 方式 B：对比两份已有报告

```bash
python -m eval_flywheel compare \
  --current reports/v2-candidate/report.json \
  --baseline reports/v1-baseline/report.json \
  --output reports/diff-v2-vs-v1.json
```

可选 `--fail-on-regression`：存在总分下降、维度退化或共有用例退化时返回退出码 `1`；
`--output` 不带 `.json` 后缀时视为目录，写入 `comparison.json`。

---

## 2. 读懂差异结果

控制台 / `comparison.json` 关键字段（完整结构见 `docs/reference/report-schema.md` §6）：

| 字段 | 含义 |
|---|---|
| `delta` / `delta_pct` | 总分差与相对基线百分比（`-0.05` / `-5.00` 表示下降 5%） |
| `pass_rate_delta` | 通过率变化 |
| `dimension_deltas` | 共有维度差值；`regressed_dimensions` 列出退化维度 |
| `case_deltas` | 共有用例逐条 `{baseline_score, current_score, delta, status}` |
| `regressed_cases` / `improved_cases` | 退化 / 提升的用例 ID |
| `added_cases` / `removed_cases` | 套件增删的用例 |

排查步骤：

1. **先看总分与维度**：确认是哪一维退化（如 `task` 下降但 `tool` 持平 → 回答内容/约束问题）；
2. **定位退化用例**：查看 `regressed_cases`，打开 `reports/v2-candidate/report.md` 的「失败用例明细」，
   核对每条用例的 `failure_tags`、`sub_scores[].reason` 与 `metrics`；
3. **看归因聚类与建议**：`failure_clusters` 按失败标签统计数量与分类分布，`advices` 给出工具级/
   Prompt 级优化动作（如 `tool-schema:calc.discount`）；
4. **核对随机性与配置**：比较两份报告的 `reproducibility`（是否启用 Judge、Judge 模型、
   `active_dimensions`、有效权重）与 `environment`（模型/commit）；配置不同则差异不可直接归因于改动；
5. **修复后复测**：使用同一基线重复运行，确认 `delta` 回到容忍范围内并通过门禁。

---

## 3. 常见问题

| 现象 | 原因 / 处理 |
|---|---|
| 只有部分维度出现在 `dimension_deltas` | 对比仅覆盖两份报告共有的维度；若一份启用了 Judge 另一份没有，权重与维度集合不同，建议保持 Judge 配置一致或重建基线 |
| 所有用例都显示 `added`/`removed` | 两份报告使用了不同 `case_id` 的套件；对比前统一套件 |
| `delta` 很小但门禁仍失败 | 门禁还检查关键分类通过率、`critical=true` 用例、维度阈值与维度退化；查看 `report.gate.reasons` |
| 重复运行波动接近阈值 | 确认 Judge `temperature=0.0`、`seed=42`；在套件 `thresholds` 中设置合理的 `max_total_drop` 容忍度并重复采样验证 |
| 想临时放宽相对基线 | 调整套件 `max_total_drop` / `max_dimension_drop`，或仅在排查时用 `compare`（不带 `--fail-on-regression`）观察差异 |
