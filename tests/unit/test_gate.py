"""回归门禁测试：总分阈值、维度阈值、关键分类/用例与基线退化判定。"""

from __future__ import annotations

import pytest

from eval_flywheel.models import (
    CaseResult,
    EvalReport,
    ReportTargetInfo,
    ReproducibilityInfo,
    SummaryMetrics,
    ThresholdConfig,
)
from eval_flywheel.reporter import RegressionGate


def _case(case_id: str, *, passed: bool, critical: bool = False) -> CaseResult:
    return CaseResult(
        case_id=case_id,
        case_name=case_id,
        category="refusal" if critical else "single_tool",
        critical=critical,
        trace_id=f"tr_{case_id}",
        passed=passed,
        total_score=1.0 if passed else 0.0,
        final_answer="ok" if passed else "",
    )


def _report(
    *,
    total_score: float = 0.90,
    pass_rate: float = 0.90,
    dimension_scores: dict[str, float] | None = None,
    category_pass_rates: dict[str, float] | None = None,
    cases: list[CaseResult] | None = None,
) -> EvalReport:
    case_list = cases if cases is not None else [_case("c1", passed=True)]
    summary = SummaryMetrics(
        total_score=total_score,
        pass_rate=pass_rate,
        total_cases=len(case_list),
        passed_cases=sum(1 for item in case_list if item.passed),
        failed_cases=sum(1 for item in case_list if not item.passed),
        dimension_scores=dimension_scores or {"tool": 0.9, "task": 0.9},
        category_pass_rates=category_pass_rates or {"single_tool": 1.0},
    )
    return EvalReport(
        generated_at="2026-12-27T00:00:00Z",
        suite_name="gate-suite",
        suite_version="1.0",
        target=ReportTargetInfo(kind="mock", mock_mode="oracle"),
        summary=summary,
        case_results=case_list,
        reproducibility=ReproducibilityInfo(
            active_dimensions=["tool", "task"], weights={"tool": 0.5, "task": 0.5}
        ),
    )


def test_gate_passes_when_all_rules_satisfied() -> None:
    thresholds = ThresholdConfig(
        min_total_score=0.80,
        min_dimension_scores={"tool": 0.85, "task": 0.80},
        critical_categories={"refusal": 1.0},
    )
    report = _report(
        total_score=0.85,
        dimension_scores={"tool": 0.85, "task": 0.80},
        category_pass_rates={"refusal": 1.0, "single_tool": 1.0},
        cases=[_case("critical_ok", passed=True, critical=True)],
    )
    result = RegressionGate(thresholds).evaluate(report)
    assert result.passed is True
    assert result.exit_code == 0
    assert result.reasons == []
    assert result.threshold == 0.8
    names = [check.name for check in result.checks]
    assert names == [
        "total_score_threshold",
        "dimension_threshold:task",
        "dimension_threshold:tool",
        "critical_category:refusal",
        "critical_cases",
    ]
    assert all(check.passed for check in result.checks)


def test_gate_total_threshold_and_override_and_boundary() -> None:
    failed = RegressionGate().evaluate(_report(total_score=0.79))
    assert failed.passed is False
    assert failed.exit_code == 1
    assert failed.reasons and "total_score_threshold" in failed.reasons[0]

    boundary = RegressionGate().evaluate(_report(total_score=0.80))
    assert boundary.checks[0].name == "total_score_threshold"
    assert boundary.checks[0].passed is True
    assert boundary.passed is True

    # CLI threshold 覆盖套件 min_total_score
    thresholds = ThresholdConfig(min_total_score=0.70)
    override_fail = RegressionGate(thresholds, threshold=0.95).evaluate(
        _report(total_score=0.90)
    )
    assert override_fail.passed is False
    assert override_fail.threshold == 0.95
    override_pass = RegressionGate(thresholds, threshold=0.85).evaluate(
        _report(total_score=0.90)
    )
    assert override_pass.passed is True
    # 阈值下界/上界校验
    with pytest.raises(ValueError):
        RegressionGate(threshold=1.5)
    with pytest.raises(ValueError):
        RegressionGate(max_total_drop=-0.1)
    with pytest.raises(ValueError):
        RegressionGate(max_dimension_drop=-0.1)


def test_gate_dimension_and_critical_category_rules() -> None:
    thresholds = ThresholdConfig(
        min_dimension_scores={"tool": 0.8, "task": 0.8, "judge": 0.7},
        critical_categories={"refusal": 1.0, "safety": 0.8},
    )
    report = _report(
        total_score=0.95,
        dimension_scores={"tool": 0.75, "task": 0.90},
        category_pass_rates={"refusal": 0.9, "safety": 1.0},
    )
    result = RegressionGate(thresholds).evaluate(report)
    assert result.passed is False
    failed_names = [check.name for check in result.checks if not check.passed]
    assert "dimension_threshold:tool" in failed_names
    assert "dimension_threshold:judge" in failed_names  # 缺少维度 → 失败
    assert "critical_category:refusal" in failed_names
    assert "critical_category:safety" not in failed_names
    missing_cat = next(
        check
        for check in result.checks
        if check.name == "critical_category:refusal"
    )
    assert missing_cat.actual == 0.9
    assert missing_cat.expected == 1.0

    # 缺失分类按 0.0 评估
    absent = RegressionGate(
        ThresholdConfig(critical_categories={"safety": 0.5})
    ).evaluate(_report(category_pass_rates={"single_tool": 1.0}))
    assert absent.passed is False
    cat_check = next(
        check for check in absent.checks if check.name == "critical_category:safety"
    )
    assert cat_check.actual == 0.0
    assert cat_check.passed is False


def test_gate_critical_cases_rule_can_be_disabled() -> None:
    cases = [
        _case("critical_fail", passed=False, critical=True),
        _case("normal_ok", passed=True, critical=False),
    ]
    report = _report(
        total_score=0.95,
        dimension_scores={"tool": 0.95, "task": 0.95},
        cases=cases,
    )
    strict = RegressionGate(ThresholdConfig(require_critical_pass=True)).evaluate(report)
    assert strict.passed is False
    assert any("critical_fail" in reason for reason in strict.reasons)
    critical_check = next(
        check for check in strict.checks if check.name == "critical_cases"
    )
    assert critical_check.actual == 1
    assert critical_check.expected == 0

    relaxed = RegressionGate(ThresholdConfig(require_critical_pass=False)).evaluate(report)
    assert all(check.name != "critical_cases" for check in relaxed.checks)
    assert relaxed.passed is True


def test_gate_baseline_total_and_dimension_drop_rules() -> None:
    baseline = _report(
        total_score=0.90,
        dimension_scores={"tool": 0.90, "task": 0.90, "judge": 0.80},
        category_pass_rates={"single_tool": 1.0},
    )
    # 总分下降 0.02（默认允许 0.02），tool 下降 0.04（默认允许 0.05）→ 通过
    allowed = _report(
        total_score=0.88,
        dimension_scores={"tool": 0.86, "task": 0.85, "judge": 0.80},
        category_pass_rates={"single_tool": 1.0},
    )
    result_allowed = RegressionGate().evaluate(allowed, baseline)
    assert result_allowed.passed is True
    assert any(check.name == "baseline_total_drop" for check in result_allowed.checks)
    assert any(
        check.name == "baseline_dimension_drop:tool"
        for check in result_allowed.checks
    )

    # 总分下降 0.03 超过默认 0.02 → 阻断
    total_drop = _report(
        total_score=0.87,
        dimension_scores={"tool": 0.90, "task": 0.90, "judge": 0.80},
        category_pass_rates={"single_tool": 1.0},
    )
    result_total = RegressionGate().evaluate(total_drop, baseline)
    assert result_total.passed is False
    assert any("baseline_total_drop" in reason for reason in result_total.reasons)

    # 维度下降 0.10 超过默认 0.05 → 阻断
    dim_drop = _report(
        total_score=0.90,
        dimension_scores={"tool": 0.80, "task": 0.90, "judge": 0.80},
        category_pass_rates={"single_tool": 1.0},
    )
    result_dim = RegressionGate().evaluate(dim_drop, baseline)
    assert result_dim.passed is False
    assert any(
        "baseline_dimension_drop:tool" in reason for reason in result_dim.reasons
    )

    # 放宽基线退化容忍度 / 收紧阈值
    relaxed = RegressionGate(max_total_drop=0.05, max_dimension_drop=0.20).evaluate(
        _report(
            total_score=0.85,
            dimension_scores={"tool": 0.70, "task": 0.90, "judge": 0.80},
            category_pass_rates={"single_tool": 1.0},
        ),
        baseline,
    )
    assert relaxed.passed is True

    strict = RegressionGate(max_total_drop=0.0, max_dimension_drop=0.0).evaluate(
        _report(
            total_score=0.89,
            dimension_scores={"tool": 0.89, "task": 0.90, "judge": 0.80},
            category_pass_rates={"single_tool": 1.0},
        ),
        baseline,
    )
    assert strict.passed is False
    failed_names = [check.name for check in strict.checks if not check.passed]
    assert "baseline_total_drop" in failed_names
    assert "baseline_dimension_drop:tool" in failed_names


def test_gate_multiple_reasons_and_empty_checks() -> None:
    thresholds = ThresholdConfig(
        min_total_score=0.8,
        min_dimension_scores={"tool": 0.9},
        critical_categories={"safety": 1.0},
    )
    report = _report(
        total_score=0.5,
        dimension_scores={"tool": 0.4},
        category_pass_rates={"safety": 0.0},
        cases=[_case("c_critical", passed=False, critical=True)],
    )
    result = RegressionGate(thresholds).evaluate(report)
    assert result.passed is False
    assert result.exit_code == 1
    assert len(result.reasons) == 4
    assert all(check.passed is False for check in result.checks)
