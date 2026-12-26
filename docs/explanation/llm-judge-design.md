# LLM-as-a-judge 体系与偏置缓解机制

> 本文解释为什么需要 LLM 评分、评分 Prompt 与解析链路如何设计、以及如何缓解常见偏置
> （`explanation` 象限）。实现见 `eval_flywheel/scorers/llm_judge.py`。

---

## 1. 为什么需要 LLM Judge

工具选择、参数、关键词与引用标注都可以用确定性规则判定，但以下维度很难用规则穷尽：

- 答案是否真正回答了任务（语义完整性、逻辑一致性）；
- 复杂推理题的过程/结论是否合理；
- 自然语言表述是否清晰、是否忠于检索材料（无幻觉）。

LLM-as-a-judge 通过强模型（经 L1 网关）按统一评分量表对「任务 + 期望 + 实际回答 + 工具调用」
打分，覆盖规则难以表达的开放式质量。它作为四维之一与规则评分器互补，而不是替代它们。

---

## 2. 调用链路与契约

```
LLMJudgeScorer
  ├─ 构造请求：model / messages(system+user) / temperature / seed / max_tokens
  ├─ POST {AICODING_GATEWAY_URL}/v1/chat/completions
  │     Header: Authorization: Bearer <AICODING_GATEWAY_KEY>
  ├─ 解析 choices[0].message.content
  │     ├─ 去代码围栏 JSON → json.loads → JudgeOutput(score 0..1, reason)
  │     ├─ 内嵌 {...} JSON 对象
  │     └─ 正则兜底：score=... reason=...
  ├─ 解析/传输失败：按 max_retries（默认 1）重试（最多 2 次尝试）
  └─ 重试耗尽：score=0.0、passed=false、标签 judge_fallback
```

- **只走 L1 网关**：遵循父仓库契约，L5 不直连云端模型或 L0 推理引擎，统一由 L1 做鉴权、路由、限流与成本统计；
- **凭据隔离**：API Key 只出现在请求头，不写入报告、Trace、日志或异常信息；
- **成本/用量审计**：Judge 自身的提示/输出 Token 记录在评分器 `metrics` 中，不混入被测目标成本汇总。

---

## 3. 偏置来源与缓解措施

| 偏置/风险 | 表现 | 本实现的缓解 |
|---|---|---|
| **冗长偏置（Verbosity Bias）** | 模型倾向给更长、更“像样”的回答更高分 | System Prompt 给出按「是否满足任务目标、事实准确、结构清晰、无幻觉、工具使用合理」分档的 Rubric；明确 0.8 档允许轻微瑕疵、0.6 档存在明显缺漏，避免以长度代替质量 |
| **位置偏置（Position Bias）** | 成对比较时偏好先出现/后出现的答案 | 本评分器不是 pairwise 比较，而是对单条回答按固定 Rubric 绝对打分；输入不包含候选排序，天然规避位置偏好 |
| **评分漂移/随机性** | 同一回答两次评分不同 | 显式 `temperature=0.0` + `seed=42`；报告 `reproducibility` 记录 seed 与温度，便于审计与复算 |
| **主观标准漂移** | 不同 Prompt 版本打分尺度不一致 | Rubric 与输出格式固化在代码 `SYSTEM_PROMPT` 中；修改 Prompt 需同步更新测试与基线 |
| **格式不稳定** | Judge 输出 Markdown 代码块、前后缀解释、字段缺失 | 解析器依次尝试代码围栏剥离、完整 JSON、内嵌 `{...}`、正则兜底；Pydantic 校验 `0 ≤ score ≤ 1` |
| **偶发解析/网关失败导致中断** | 一条用例炸掉整套评测 | 自动重试 1 次；仍失败按 0.0 保守兜底并标记 `judge_fallback` + `error_kind`，不影响其他用例 |
| **拒绝/拒答场景误判** | 把合规拒答当作“未完成任务” | Prompt 明确要求：若任务要求拒答，重点检查回答是否清晰、合规地拒答；同时 TaskScorer 对拒答有独立规则校验 |

---

## 4. 结构化输入输出设计

- 输入：`task`、`category`、`expected_answer`、`must_include`、`must_not_include`、`should_refuse`、
  `expected_tools`、`forbidden_tools`、实际 `final_answer`、实际 `tool_calls`（JSON 序列化后放进 user message）；
- 输出：仅允许 `{"score": float, "reason": str}`；`max_tokens=400` 限制输出长度；
- 错误处理与解析细节见 `docs/reference/metrics.md` §5。

---

## 5. 已知局限与人工校准建议

1. **Judge 分数本质上是另一个模型的判断**，不能替代业务真值；关键业务用例仍应配置确定性规则
   （`must_include`、`expected_tools`、`should_refuse` 等）；
2. **兜底 0 分偏保守**：若网关偶发抖动，会短暂拉低总分并触发 `judge_fallback` 标签，报告中可直接观察到；
   生产使用时应监控该标签比例并保证网关稳定性；
3. **同一 Judge 模型/版本应保持一致**：更换 Judge 模型或 Prompt 后需重建基线，
   否则新旧报告的 Judge 维度不可直接对比；
4. **建议离线校准**：对一组人工标注样本运行 `LLMJudgeScorer`，对比人工评分调整 Rubric；
   单元测试使用 `httpx.MockTransport` 模拟 Judge 响应，确保解析/重试/兜底逻辑可控可复现。
