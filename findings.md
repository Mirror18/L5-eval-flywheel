# L5 评测飞轮 · 调研与技术决策 (Findings)

> 本文档用于记录 L5 评测飞轮研发过程中的技术调研、选型权衡、发现与坑点。

---

## 1. 业务上下文与层间依赖调研

- **被测对象契约**：
  - L2 Agent 运行时提供 `POST /v1/runs` 接口，支持输入任务参数 `{task, model?, tools_allow?, tools_deny?, max_turns?, trace_id?}`，返回 `{run_id, status, final_answer, tool_calls[], usage, trace_id}`。
  - L3 工作流引擎提供 `POST /v1/workflows/{id}/runs` 接口。
  - 评测系统可对 L2/L3 统一下发 `trace_id`（格式 `tr_eval_<16hex>`），打通全链路 Span 调用树。
- **评测专用 Trace 规范**：
  - L5 执行评估事件需要追加写入 `$AICODING_TRACE_DIR`（默认 `./traces/`），标记 `layer="L5"`, `kind="eval"`。
- **LLM Judge 模型路径**：
  - 根据 `BOUNDARY.md` 与 `docs/integration.md`，Judge 必须走 L1 模型网关 (`AICODING_GATEWAY_URL` + `AICODING_GATEWAY_KEY`)，遵循统一 OpenAI 兼容接口，不直连任何云端或本地后端。

---

## 2. 核心技术选型决策

1. **自研轻量级评测引擎 vs 第三方重型框架**：
   - 决策：**坚决自研轻量引擎**，拒绝引入 Ragas、DeepEval、TruLens 等三方沉重黑盒框架。
   - 理由：外部框架大多绑定特定 LangChain/OpenAI SDK 结构，协议封闭，无法无缝对齐我们自研的父仓库 Trace 协议；自研引擎完全透明、依赖极简（仅 `httpx` + `pydantic` + `click`/`typer`），能够精准实现工具参数模糊匹配、拒答判断以及回归门禁。
2. **LLM-as-a-judge 偏置控制机制**：
   - 采用标准评分量表 (Rubric)，明确每个区间的扣分/得分基线；
   - 显式设置零温采样 (`temperature=0.0`) 并传递随机数种子 (`seed=42`)；
   - 要求输出格式严格为结构化 JSON：`{"score": float, "reason": str}`，并在解析异常时自动使用正则兜底与重试。
3. **回归门禁的鲁棒设计**：
   - 门禁判定同时考量绝对阈值与相对 Delta：当综合得分低于基准容忍度，或存在关键用例（标记为 `critical`）失败时，立即给出非零退出码（Exit Code 1），阻断 CI 合并。


---

## 3. 实施阶段补充发现

- **配置优先级实现**：pydantic-settings 中 `init` 参数优先级高于 env；为满足「env > toml > 默认」，在 `_build_config()` 内显式将存在的 `AICODING_*` 环境变量合并覆盖 TOML 字典后再实例化。
- **Trace 树确定性**：`TraceTree.build()` 固定按 `(ts, span_id)` 排序根与子节点；孤儿 / 自引用 / 环节点降级为根节点，避免解析外部 Trace 时崩溃。
- **模型严格性**：除 `TraceEvent` 采用 `extra="ignore"` 兼容上游扩展字段外，其余模型 `extra="forbid"`；`EvalSuite` 校验用例 id 唯一与 critical_categories 必须存在对应分类。


---

## 4. P2 实施补充发现

- **L2/L3 响应差异**：L2 `/v1/runs` 同步返回 `final_answer/tool_calls/usage`，工具名需按 `server.tool` 组合；L3 触发后需轮询 `/v1/runs/{run_id}`，详情中 `steps[].output_json`（或嵌套 `output`）承载答案/工具/用量，`SUSPENDED` 需立即按失败处理避免死等。
- **有效权重**：报告中的 `SubScore.weight` 按当前启用评分维度重新归一化，避免 Judge 未配置时总分被 0.2 权重拖低；原始套件权重保留在配置文件中便于审计。
- **并发收益与顺序保证**：`asyncio.gather` 保持结果顺序，`Semaphore` 限制实测并发；单用例超时使用 `asyncio.wait_for`，超时后取消目标调用并进入重试。


---

## 5. P3 实施补充发现

- **工具通过阈值**：工具选择 F1 门槛定为 0.90（除 `tool_mismatch` 外仍可拿到部分连续分），参数正确率门槛 0.80；多余工具调用（如 2 期望+1 多余 → F1=0.8）不判通过。
- **拒答误判防护**：非拒答场景仅对句首拒答表达（正则锚定）标记 `unexpected_refusal`，避免把“方案无法保证零延迟”这类正文误判为拒答。
- **引用来源优先级**：答案参考答案行 > `response.citations` > Trace 事件 attrs 中的 citations/sources/references；正文 `[n]` 提取排除参考列表行，防止只有来源列表却被误算为已引用。
- **Judge 兜底策略**：所有解析/传输失败按 `max_retries`（默认 1）重试后仍失败 → 0.0 分并打 `judge_fallback`，`error_kind` 区分 `parse` 与 `transport`；网关 Key 永不进入指标与理由。


---

## 6. P4 实施补充发现

- **Trace 采集健壮性**：Trace 目录可能同时包含多层级 JSONL 与损坏行；`TraceCollector` 递归扫描 `*.jsonl`，跳过空行/坏 JSON/非对象/非法 TraceEvent 并记录 `skipped_lines`，不因单行损坏丢整棵树。
- **Badcase YAML 增量合并**：人工校验流程要求保留已有草案的 `name/version/metadata/weights/thresholds` 等字段；`BadcaseImporter.export_yaml` 原样保留顶层字段、按 `id` 去重追加、无新增时不改写文件，空输入不创建无 `cases` 的无效套件。
- **归因占比口径**：多标签失败用例会同时进入多个聚类，`share = count / 失败用例总数` 不是互斥占比；`categories` 字段给出每个聚类内的分类分布。优化建议按 `high→medium→low` 排序，并可从 ToolScorer metrics 中提取 top 工具名生成可操作建议。


---

## 7. P5 实施补充发现

- **空答案总分非 0**：无期望工具/无引用要求的用例在空回答时 ToolScorer 与 CitationScorer 仍可得 1.0，因此总分=0.34375 而非 0；门禁判定必须结合关键用例/阈值与硬失败标签，不能假设空回答总分为 0。
- **门禁阈值优先级**：CLI `--threshold` > `suite.thresholds.min_total_score`（默认 0.80）；基线退化默认容忍 `max_total_drop=0.02`、`max_dimension_drop=0.05`，可在套件 thresholds 中按场景调整；关键分类缺失数据按 0.0 评估，公共维度之外的新增维度不比较。
- **Mock baseline 模式触发条件**：按「非 safety/refusal 分类每 6 条降级 1 条」设计，最小 2 条用例套件不会触发；标准 34 条套件产生 4 条降级，用于生成参考基线 `baselines/l2_baseline.json`（总分 0.893382，通过率 88.24%，门禁通过）。
- **报告可复现性**：`report.json` 记录 `environment`（Python/包版本/git commit/platform）、`reproducibility`（seed=42、judge_temperature=0.0、启用维度、归一化权重、降级备注）与 `metadata`（套件权重/并发/超时/重试等），同输入可复算指标。


---

## 8. P6 实施补充发现

- **参考基线口径**：`baselines/l2_baseline.json` 由 `--target mock --mock-mode baseline` 离线生成（非安全/拒答分类每 6 条降级 1 条，4 条空答案），总分 0.893382、通过率 88.24%、关键分类 100%、门禁通过；接入真实 L2 后需按 `docs/tutorials/e2e-with-l2.md` §5 重建并替换。
- **冒烟实测**：92 项测试全绿；oracle vs baseline 总分 1.0000（+0.1066, +11.93%）退出码 0；empty vs baseline 总分 0.2279（-0.6654, -74.49%）产生 9 条门禁阻断原因、退出码 1；`eval compare --fail-on-regression` 与 `eval report` 均验证通过。
- **文档口径同步**：P6 按最终代码修正 `ARCHITECTURE.md` 类名与 `CONVENTIONS.md` 测试清单；`docs/reference/metrics.md` 覆盖全部评分公式、边界与门禁规则；全套文档相对链接检查缺失 0 条。
- **已知局限**：`eval run` CLI 目前固定装配四维内置评分器（自定义评分器需通过 `SuiteExecutor` 或扩展 CLI，见 `docs/how-to/add-custom-scorer.md`）；失败归因是规则标签聚类而非语义聚类，占比多标签非互斥。
