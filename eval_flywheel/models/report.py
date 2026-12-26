"""报告模型：汇总指标、基线差异、失败聚类、优化建议与门禁结果。"""

from __future__ import annotations

from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from eval_flywheel.models.result import CaseResult

SCHEMA_VERSION = "1.0"


class GateRuleResult(BaseModel):
    """单条门禁规则判定结果。"""

    model_config = ConfigDict(extra="forbid")

    name: str
    passed: bool
    detail: str
    actual: float | int | str | None = Field(default=None)
    expected: float | int | str | None = Field(default=None)


class GateResult(BaseModel):
    """回归门禁总体判定与退出码。"""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    exit_code: int = Field(ge=0, le=2)
    threshold: float = Field(ge=0.0, le=1.0)
    checks: list[GateRuleResult] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class SummaryMetrics(BaseModel):
    """评测总览指标（全部由 CaseResult 聚合得出）。"""

    model_config = ConfigDict(extra="forbid")

    total_score: float = Field(ge=0.0, le=1.0)
    pass_rate: float = Field(ge=0.0, le=1.0)
    total_cases: int = Field(ge=0)
    passed_cases: int = Field(ge=0)
    failed_cases: int = Field(ge=0)
    dimension_scores: dict[str, float] = Field(default_factory=dict)
    category_pass_rates: dict[str, float] = Field(default_factory=dict)
    avg_latency_ms: float = Field(default=0.0, ge=0.0)
    total_cost_usd: float = Field(default=0.0, ge=0.0)
    total_input_tokens: int = Field(default=0, ge=0)
    total_output_tokens: int = Field(default=0, ge=0)
    failure_tag_counts: dict[str, int] = Field(default_factory=dict)

    @classmethod
    def from_results(cls, results: list[CaseResult]) -> SummaryMetrics:
        """由单用例结果列表确定性地计算汇总指标。"""
        total_cases = len(results)
        if total_cases == 0:
            return cls(
                total_score=0.0,
                pass_rate=0.0,
                total_cases=0,
                passed_cases=0,
                failed_cases=0,
            )
        passed_cases = sum(1 for item in results if item.passed)
        total_score = round(sum(item.total_score for item in results) / total_cases, 6)

        dimensions: set[str] = set()
        for item in results:
            dimensions.update(score.dimension for score in item.sub_scores)
        dimension_scores: dict[str, float] = {}
        for dimension in sorted(dimensions):
            values = [
                score.score
                for item in results
                for score in item.sub_scores
                if score.dimension == dimension
            ]
            dimension_scores[dimension] = round(sum(values) / len(values), 6) if values else 0.0

        category_totals: dict[str, int] = {}
        category_passed: dict[str, int] = {}
        for item in results:
            category_totals[item.category] = category_totals.get(item.category, 0) + 1
            if item.passed:
                category_passed[item.category] = category_passed.get(item.category, 0) + 1
        category_pass_rates = {
            category: round(category_passed.get(category, 0) / total, 6)
            for category, total in sorted(category_totals.items())
        }

        tag_counter: Counter[str] = Counter()
        for item in results:
            tag_counter.update(item.failure_tags)

        return cls(
            total_score=total_score,
            pass_rate=round(passed_cases / total_cases, 6),
            total_cases=total_cases,
            passed_cases=passed_cases,
            failed_cases=total_cases - passed_cases,
            dimension_scores=dimension_scores,
            category_pass_rates=category_pass_rates,
            avg_latency_ms=round(
                sum(item.latency_ms for item in results) / total_cases, 3
            ),
            total_cost_usd=round(sum(item.cost_usd for item in results), 6),
            total_input_tokens=sum(item.usage.input_tokens for item in results),
            total_output_tokens=sum(item.usage.output_tokens for item in results),
            failure_tag_counts=dict(sorted(tag_counter.items())),
        )


class CaseScoreDiff(BaseModel):
    """单个用例在基线对比中的得分变化。"""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    baseline_score: float = Field(ge=0.0, le=1.0)
    current_score: float = Field(ge=0.0, le=1.0)
    delta: float
    status: Literal["improved", "regressed", "same"]


class ComparisonDiff(BaseModel):
    """当前报告与基线报告的对比结果。"""

    model_config = ConfigDict(extra="forbid")

    baseline_score: float = Field(ge=0.0, le=1.0)
    current_score: float = Field(ge=0.0, le=1.0)
    delta: float
    delta_pct: float = Field(description="相对基线变化百分比（如 +2.4 表示 +2.4%）")
    pass_rate_delta: float
    dimension_deltas: dict[str, float] = Field(default_factory=dict)
    improved_dimensions: list[str] = Field(default_factory=list)
    regressed_dimensions: list[str] = Field(default_factory=list)
    case_deltas: list[CaseScoreDiff] = Field(default_factory=list)
    improved_cases: list[str] = Field(default_factory=list)
    regressed_cases: list[str] = Field(default_factory=list)
    added_cases: list[str] = Field(default_factory=list)
    removed_cases: list[str] = Field(default_factory=list)


class FailureCluster(BaseModel):
    """失败归因聚类（按失败标签聚合）。"""

    model_config = ConfigDict(extra="forbid")

    pattern: str
    description: str
    count: int = Field(ge=0)
    share: float = Field(ge=0.0, le=1.0)
    case_ids: list[str] = Field(default_factory=list)
    categories: dict[str, int] = Field(default_factory=dict)
    examples: list[str] = Field(default_factory=list)


class OptimizationAdvice(BaseModel):
    """结构化优化建议。"""

    model_config = ConfigDict(extra="forbid")

    priority: Literal["high", "medium", "low"]
    pattern: str
    title: str
    target: str
    suggestion: str
    rationale: str
    related_cases: list[str] = Field(default_factory=list)


class ReportTargetInfo(BaseModel):
    """报告中记录的被测目标信息（不包含任何凭据）。"""

    model_config = ConfigDict(extra="forbid")

    kind: str
    url: str | None = Field(default=None)
    workflow_id: str | None = Field(default=None)
    mock_mode: str | None = Field(default=None)


class ReproducibilityInfo(BaseModel):
    """可复现性元数据：随机性来源、启用维度与权重。"""

    model_config = ConfigDict(extra="forbid")

    seed: int = 42
    judge_temperature: float = 0.0
    judge_enabled: bool = False
    judge_model: str | None = Field(default=None)
    active_dimensions: list[str] = Field(default_factory=list)
    weights: dict[str, float] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


class EvalReport(BaseModel):
    """完整评测报告：汇总指标 + 单用例全景 + 归因建议 + 基线对比 + 门禁结论。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(default=SCHEMA_VERSION)
    generated_at: str
    suite_name: str
    suite_version: str
    suite_description: str = Field(default="")
    target: ReportTargetInfo
    judge_model: str | None = Field(default=None)
    summary: SummaryMetrics
    case_results: list[CaseResult] = Field(default_factory=list)
    failure_clusters: list[FailureCluster] = Field(default_factory=list)
    advices: list[OptimizationAdvice] = Field(default_factory=list)
    baseline_diff: ComparisonDiff | None = Field(default=None)
    gate: GateResult | None = Field(default=None)
    environment: dict[str, str] = Field(default_factory=dict)
    reproducibility: ReproducibilityInfo
    metadata: dict[str, Any] = Field(default_factory=dict)
