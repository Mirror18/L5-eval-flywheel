# 高可复现性评测保障策略

> 本文解释为什么评测结果需要可复现、随机性来自哪里、L5 如何在机制上固定可复现条件，
> 以及如何用报告与 Mock 模式验证复现（`explanation` 象限）。

---

## 1. 可复现性的含义与边界

对基于大模型的被测目标，无法承诺「任何输入永远逐字节相同」。L5 承诺的是**可解释、可审计、可复算**：

- **评分过程确定**：给定相同的目标输出与 Trace，规则评分器与聚合、报告、门禁结果完全确定；
- **随机性来源显式记录**：Judge 温度、seed、启用维度、权重、环境指纹全部写入 `report.json`；
- **波动可度量**：套件与门禁提供容忍度参数（`max_total_drop`、`max_dimension_drop`）与 DoD ≤ 1% 波动目标；
- **离线模式 100% 确定**：`MockTarget` 三种模式无需网络/模型，完全由套件内容决定输出。

---

## 2. 随机性来源与治理

| 来源 | 是否受 L5 控制 | 治理方式 |
|---|---|---|
| 被测模型推理（L1/L2/L3 内部） | 否 | 记录目标地址/模型/环境指纹；同一版本重复采样评估波动；门禁设置容忍度 |
| LLM Judge 采样 | 是（请求参数） | 请求固定 `temperature=0.0`、`seed=42`、`max_tokens=400`；报告记录 `judge_temperature` / `seed` |
| Judge 解析失败降级 | 是 | 重试 1 次后按 0.0 兜底并打 `judge_fallback`，报告可见，避免静默随机 |
| 执行顺序/并发 | 是 | `asyncio.gather` 保持套件顺序返回结果；`Semaphore` 限流不影响结果顺序与聚合；Trace 写入带线程锁 |
| 文件扫描顺序 | 是 | `TraceCollector` 按文件路径排序；`TraceTree` 按 `(ts, span_id)` 排序；YAML 导出保序 |
| Mock 目标错误注入 | 是 | `MockTarget(error_rate=... )` 使用独立 `random.Random(seed)` 按调用序列生成；确定性注入优先用 `error_tasks` / `fail_first_n` 这类显式规则 |
| 报告生成时间/commit | 否 | 属于元数据，不影响任何分数与门禁计算 |

---

## 3. 报告中的可复现凭据

`report.json`（结构见 `docs/reference/report-schema.md`）记录：

- `schema_version = "1.0"`；
- `reproducibility`：`seed`、`judge_temperature`、`judge_enabled`、`judge_model`、
  `active_dimensions`、归一化后 `weights`、降级/配置 `notes`；
- `environment`：Python/平台/关键依赖版本、`eval_flywheel_version`、`git_commit`（非敏感）；
- `metadata`：套件配置的 `configured_weights`、`concurrency`、`timeout_s`、`retries`、
  `case_pass_score`、`critical_categories`、`min_dimension_scores`、`suite_metadata`；
- `case_results[].trace_id` 可到 `$AICODING_TRACE_DIR` 检索同一链路完整目标 Trace 与 L5 评测事件。

复算要点：

1. 保持相同套件版本、目标版本（commit）、Judge 是否启用及模型一致；
2. 核对 `active_dimensions` 与 `weights`：Judge 启用与否会改变归一化权重；
3. 使用 `eval compare` 逐用例核对分数差异；必要时重复运行 2–3 次观察波动是否在 1% 以内。

---

## 4. 离线复现实验

不依赖任何外部服务即可验证确定性：

```bash
# 两次相同 mock oracle 运行：分数、失败标签、门禁结论完全一致
python -m eval_flywheel run --suite suites/standard_l2_suite.yaml \
  --target mock --mock-mode oracle --report /tmp/r1 --quiet
python -m eval_flywheel run --suite suites/standard_l2_suite.yaml \
  --target mock --mock-mode oracle --report /tmp/r2 --quiet
python -m eval_flywheel compare --current /tmp/r2/report.json --baseline /tmp/r1/report.json
# delta 0.0000, delta_pct 0.00%, 无新增/退化用例
```

除 `generated_at`、`environment.git_commit` 及 Trace 时间戳等元数据外，两次报告的核心指标、
`case_results` 分数、`failure_clusters`、`advices` 与 `gate` 应一致。

---

## 5. 对比与基线重建策略

- **配置变更即重建基线**：切换 Judge 模型、改权重、增删评分维度后，新报告的维度集合/权重与旧基线不同，
  公共维度之外不参与基线退化比较，容易误读；应在同配置下重新生成基线；
- **容忍度与噪声**：模型输出的自然波动用 `max_total_drop` / `max_dimension_drop` 吸收，
  但容忍度不宜过大，避免掩盖真实退化；
- **多次测量**：对关键版本重复运行 2–3 次，观察总分极差；DoD 目标为同输入指标波动 ≤ 1%；
- **基线版本化**：`baselines/l2_baseline.json` 随代码提交并记录生成来源（参考基线由
  `--mock-mode baseline` 离线生成，真实项目应替换为真实 L2 实测报告）。
