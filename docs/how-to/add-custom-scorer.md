# 如何编写自定义评分器（Custom Scorer）

> 目标：当内置四维评分器无法覆盖业务规则（如格式校验、成本约束、领域断言）时，
> 继承 `BaseScorer` 扩展新的评分维度，并通过 `SuiteExecutor` 或 CLI 装配运行。

---

## 1. 实现评分器

自定义评分器只需实现：

- `dimension: str`：维度名（同时作为 `SubScore.dimension` 与权重键）；
- `async def score(case, response, trace) -> ScoreDetail`：
  - 输入：`EvalCase`、`TargetResponse`、`TraceTree | None`（同 `trace_id` 的目标 Trace，可能为 `None`）；
  - 输出 `ScoreDetail(dimension, score, passed, reason, metrics, failure_tags)`；
  - `score` 必须在 `[0, 1]`；`metrics` 记录可解释证据；`failure_tags` 会进入失败聚类与优化建议。

示例：检查 JSON 输出格式的评分器 `JsonFormatScorer`：

```python
"""自定义评分器示例：校验最终回答是合法 JSON 对象。"""

from __future__ import annotations

import json

from eval_flywheel.models.case import EvalCase
from eval_flywheel.models.result import ScoreDetail
from eval_flywheel.models.trace import TraceTree
from eval_flywheel.runner.targets.base import TargetResponse
from eval_flywheel.scorers.base import BaseScorer


class JsonFormatScorer(BaseScorer):
    dimension = "json_format"

    async def score(
        self,
        case: EvalCase,
        response: TargetResponse,
        trace: TraceTree | None,
    ) -> ScoreDetail:
        text = response.final_answer.strip()
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            return ScoreDetail(
                dimension=self.dimension,
                score=0.0,
                passed=False,
                reason=f"回答不是合法 JSON: {exc}",
                metrics={"answer_length": len(text)},
                failure_tags=["invalid_json"],
            )
        if not isinstance(parsed, dict):
            return ScoreDetail(
                dimension=self.dimension,
                score=0.0,
                passed=False,
                reason="JSON 顶层必须是对象",
                metrics={"parsed_type": type(parsed).__name__},
                failure_tags=["invalid_json"],
            )
        return ScoreDetail(
            dimension=self.dimension,
            score=1.0,
            passed=True,
            reason="合法 JSON 对象",
            metrics={"keys": sorted(parsed.keys())},
            failure_tags=[],
        )
```

约定：

- 不要直接抛出异常；未预期异常会被执行器捕获为 `scorer_error`（0 分、硬失败标签）；
- 判定为硬失败时把标签加入一个已有的硬失败标签集合会影响 `CaseResult.passed`；
  若新增自定义硬标签，请同步修改 `eval_flywheel/runner/executor.py` 的 `HARD_FAILURE_TAGS`；
- 自定义标签在 `FailureAnalyzer` 中未登记时，会自动归类为 `unclassified` 之外的独立聚类，
  描述为「未登记失败模式标签」，优化建议走 `manual-triage` 兜底；如需专属建议，
  在 `analysis/failure_analyzer.py` 的 `PATTERN_CATALOG` 与 `analysis/optimizer.py` 中补充模板。

---

## 2. 通过 SuiteExecutor 直接装配

`SuiteExecutor` 接受任意 `ScoringWeights` 形状的 `weights: Mapping[str, float]`，可包含自定义维度名。
执行器会在**当前启用维度**上重新归一化权重：

```python
import asyncio
from pathlib import Path

from eval_flywheel.config import load_config
from eval_flywheel.models import EvalSuite
from eval_flywheel.runner.executor import SuiteExecutor
from eval_flywheel.runner.targets import MockTarget
from eval_flywheel.scorers import CitationScorer, TaskScorer, ToolScorer


async def main() -> None:
    suite = EvalSuite.from_yaml("suites/standard_l2_suite.yaml")
    target = MockTarget.for_suite(suite, mode="oracle")
    scorers = [
        ToolScorer(),
        TaskScorer(),
        CitationScorer(),
        JsonFormatScorer(),
    ]
    executor = SuiteExecutor(
        config=load_config(),
        target=target,
        scorers=scorers,
        # 自定义权重：tool 0.30 + task 0.30 + citation 0.10 + json_format 0.30 = 1.0
        weights={
            "tool": 0.30,
            "task": 0.30,
            "citation": 0.10,
            "json_format": 0.30,
        },
        concurrency=3,
    )
    try:
        results = await executor.execute_suite(suite)
    finally:
        await target.aclose()
    for result in results[:3]:
        scores = {s.dimension: s.score for s in result.sub_scores}
        print(result.case_id, result.total_score, scores)


asyncio.run(main())
```

注意：若同时引入 `LLMJudgeScorer`，记得运行结束时调用其 `aclose()` 并在 weights 中保留合理权重。

---

## 3. 与 CLI 集成

当前 CLI `eval run` 固定装配四维内置评分器，套件 YAML 的 `weights` 仅允许
`tool / task / citation / judge` 四个键（由 `ScoringWeights` 校验）。将自定义评分器纳入 CLI 的推荐做法：

1. 在 `eval_flywheel/cli.py` 的 `run_cmd` 中构造 `scorers` 列表处追加你的评分器实例；
2. 若需要套件级权重配置，扩展 `models/suite.py` 的 `ScoringWeights` 或把自定义权重放入
   套件 `metadata` 后由 CLI 读取；
3. 在 `docs/reference/metrics.md` 补充指标口径，并编写对应单元测试（参照 `tests/test_scorers.py`）。

---

## 4. 单元测试建议

- 正常输入 → 预期 `score` / `passed` / `metrics`；
- 空回答、非法格式、超长内容等边界；
- 评分器内部异常由执行器隔离（参照 `tests/test_runner.py::test_scorer_exception_and_hard_failure_tags`）；
- 离线确定性：不访问真实网络，必要时用 `httpx.MockTransport` 提供确定性响应桩。
