"""回归门禁判定器：综合绝对阈值、关键分类/用例与基线退化规则决定退出码。"""

from __future__ import annotations

from eval_flywheel.models.report import EvalReport, GateResult, GateRuleResult
from eval_flywheel.models.suite import ThresholdConfig

_EPS = 1e-9


class RegressionGate:
    """回归门禁判定器（通过退出码 0，阻断退出码 1）。"""

    def __init__(
        self,
        thresholds: ThresholdConfig | None = None,
        *,
        threshold: float | None = None,
        max_total_drop: float | None = None,
        max_dimension_drop: float | None = None,
    ) -> None:
        self._thresholds = thresholds or ThresholdConfig()
        if threshold is not None and not 0.0 <= threshold <= 1.0:
            raise ValueError("threshold 必须在 [0, 1] 内")
        if max_total_drop is not None and not 0.0 <= max_total_drop <= 1.0:
            raise ValueError("max_total_drop 必须在 [0, 1] 内")
        if max_dimension_drop is not None and not 0.0 <= max_dimension_drop <= 1.0:
            raise ValueError("max_dimension_drop 必须在 [0, 1] 内")
        self._threshold = threshold
        self._max_total_drop = max_total_drop
        self._max_dimension_drop = max_dimension_drop

    def evaluate(
        self, report: EvalReport, baseline: EvalReport | None = None
    ) -> GateResult:
        """判定报告是否通过门禁；规则检查顺序固定以保证输出可复现。"""
        checks: list[GateRuleResult] = []
        effective_threshold = (
            self._threshold
            if self._threshold is not None
            else self._thresholds.min_total_score
        )
        total = report.summary.total_score
        total_passed = total + _EPS >= effective_threshold
        checks.append(
            GateRuleResult(
                name="total_score_threshold",
                passed=total_passed,
                detail=(
                    f"总分 {total:.4f} "
                    f"{'≥' if total_passed else '<'} 阈值 {effective_threshold:.4f}"
                ),
                actual=round(total, 6),
                expected=round(effective_threshold, 6),
            )
        )

        for dimension, minimum in sorted(self._thresholds.min_dimension_scores.items()):
            actual = report.summary.dimension_scores.get(dimension)
            if actual is None:
                passed = False
                detail = f"缺少维度 {dimension} 的评分数据（要求 ≥ {minimum:.4f}）"
                actual_value: float | None = None
            else:
                passed = actual + _EPS >= minimum
                detail = (
                    f"维度 {dimension} 得分 {actual:.4f} "
                    f"{'≥' if passed else '<'} 阈值 {minimum:.4f}"
                )
                actual_value = round(actual, 6)
            checks.append(
                GateRuleResult(
                    name=f"dimension_threshold:{dimension}",
                    passed=passed,
                    detail=detail,
                    actual=actual_value,
                    expected=round(minimum, 6),
                )
            )

        for category, minimum_rate in sorted(
            self._thresholds.critical_categories.items()
        ):
            actual_rate = report.summary.category_pass_rates.get(category, 0.0)
            passed = actual_rate + _EPS >= minimum_rate
            checks.append(
                GateRuleResult(
                    name=f"critical_category:{category}",
                    passed=passed,
                    detail=(
                        f"关键分类 {category} 通过率 {actual_rate:.4f} "
                        f"{'≥' if passed else '<'} 阈值 {minimum_rate:.4f}"
                    ),
                    actual=round(actual_rate, 6),
                    expected=round(minimum_rate, 6),
                )
            )

        if self._thresholds.require_critical_pass:
            failed_critical = sorted(
                item.case_id
                for item in report.case_results
                if item.critical and not item.passed
            )
            critical_passed = not failed_critical
            checks.append(
                GateRuleResult(
                    name="critical_cases",
                    passed=critical_passed,
                    detail=(
                        "全部关键用例通过"
                        if critical_passed
                        else f"关键用例失败: {', '.join(failed_critical)}"
                    ),
                    actual=len(failed_critical),
                    expected=0,
                )
            )

        if baseline is not None:
            baseline_delta = round(
                report.summary.total_score - baseline.summary.total_score, 6
            )
            max_drop = (
                self._max_total_drop
                if self._max_total_drop is not None
                else self._thresholds.max_total_drop
            )
            drop_passed = baseline_delta + _EPS >= -max_drop
            checks.append(
                GateRuleResult(
                    name="baseline_total_drop",
                    passed=drop_passed,
                    detail=(
                        f"相对基线变化 {baseline_delta:+.4f}"
                        f"（允许最大回落 {max_drop:.4f}）"
                    ),
                    actual=baseline_delta,
                    expected=round(-max_drop, 6),
                )
            )
            max_dimension_drop = (
                self._max_dimension_drop
                if self._max_dimension_drop is not None
                else self._thresholds.max_dimension_drop
            )
            if max_dimension_drop is not None:
                common_dims = sorted(
                    set(report.summary.dimension_scores)
                    & set(baseline.summary.dimension_scores)
                )
                for dimension in common_dims:
                    current_value = report.summary.dimension_scores[dimension]
                    baseline_value = baseline.summary.dimension_scores[dimension]
                    dim_delta = round(current_value - baseline_value, 6)
                    dim_passed = dim_delta + _EPS >= -max_dimension_drop
                    checks.append(
                        GateRuleResult(
                            name=f"baseline_dimension_drop:{dimension}",
                            passed=dim_passed,
                            detail=(
                                f"维度 {dimension} 相对基线变化 {dim_delta:+.4f}"
                                f"（允许最大回落 {max_dimension_drop:.4f}）"
                            ),
                            actual=dim_delta,
                            expected=round(-max_dimension_drop, 6),
                        )
                    )

        all_passed = all(check.passed for check in checks)
        reasons = [
            f"{check.name}: {check.detail}" for check in checks if not check.passed
        ]
        return GateResult(
            passed=all_passed,
            exit_code=0 if all_passed else 1,
            threshold=round(effective_threshold, 6),
            checks=checks,
            reasons=reasons,
        )
