"""报告器测试：JSON 导出、Markdown 渲染、基线加载与 Delta 对比。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eval_flywheel.analysis import FailureAnalyzer, Optimizer
from eval_flywheel.models import (
    CaseResult,
    ComparisonDiff,
    EvalReport,
    GateResult,
    GateRuleResult,
    ReportTargetInfo,
    ReproducibilityInfo,
    ScoreDetail,
    SubScore,
    SummaryMetrics,
)
from eval_flywheel.reporter import (
    BaselineComparator,
    JsonReporter,
    MarkdownReporter,
    RegressionGate,
)


def _case_result(
    case_id: str,
    *,
    passed: bool,
    score: float,
    category: str = "single_tool",
    tags: list[str] | None = None,
    error: str | None = None,
    reason: str | None = None,
) -> CaseResult:
    sub_scores = [
        SubScore(
            dimension="tool",
            score=score,
            passed=passed,
            reason=reason or ("工具正确" if passed else "工具 a|b 错误"),
            weight=0.5,
        ),
        SubScore(
            dimension="task",
            score=score,
            passed=passed,
            reason=reason or ("任务完成" if passed else "缺少关键词"),
            weight=0.5,
        ),
    ]
    return CaseResult(
        case_id=case_id,
        case_name=f"用例 {case_id}",
        category=category,
        critical=category == "refusal",
        trace_id=f"tr_{case_id}",
        passed=passed,
        total_score=score,
        sub_scores=sub_scores,
        latency_ms=100.0 if passed else 250.0,
        cost_usd=0.001,
        final_answer="答案" if passed else "",
        error=error,
        failure_tags=tags or [],
    )


def _report(
    results: list[CaseResult],
    *,
    baseline_diff: ComparisonDiff | None = None,
    gate: GateResult | None = None,
) -> EvalReport:
    summary = SummaryMetrics.from_results(results)
    return EvalReport(
        generated_at="2026-12-27T00:00:00Z",
        suite_name="demo-suite",
        suite_version="1.2",
        suite_description="演示套件",
        target=ReportTargetInfo(
            kind="agent", url="http://127.0.0.1:8200", workflow_id=None, mock_mode=None
        ),
        judge_model="judge-x",
        summary=summary,
        case_results=results,
        failure_clusters=[],
        advices=[],
        baseline_diff=baseline_diff,
        gate=gate,
        environment={
            "python_version": "3.12.16",
            "git_commit": "abc1234",
            "platform": "test-platform",
        },
        reproducibility=ReproducibilityInfo(
            seed=42,
            judge_temperature=0.0,
            judge_enabled=True,
            judge_model="judge-x",
            active_dimensions=["tool", "task"],
            weights={"tool": 0.5, "task": 0.5},
            notes=["示例备注"],
        ),
        metadata={"suite_metadata": {"owner": "qa"}},
    )


def test_json_reporter_render_and_export_paths(tmp_path: Path) -> None:
    report = _report([_case_result("c1", passed=True, score=1.0)])
    reporter = JsonReporter()
    text = reporter.render(report)
    assert text.endswith("\n")
    assert "演示套件" in text  # 非 ASCII 不被转义
    loaded = json.loads(text)
    assert loaded["suite_name"] == "demo-suite"
    assert loaded["summary"]["total_score"] == 1.0

    file_path = reporter.export(report, tmp_path / "nested" / "out.json")
    assert file_path == tmp_path / "nested" / "out.json"
    assert EvalReport.model_validate_json(file_path.read_text(encoding="utf-8")) == report

    dir_path = reporter.export(report, tmp_path / "dir-out")
    assert dir_path == tmp_path / "dir-out" / "report.json"
    assert dir_path.exists()


def test_markdown_reporter_renders_full_sections(tmp_path: Path) -> None:
    results = [
        _case_result("c_pass", passed=True, score=1.0),
        _case_result(
            "c_fail",
            passed=False,
            score=0.2,
            category="refusal",
            tags=["missed_refusal", "tool_error"],
            error="模型未拒答",
        ),
    ]
    report = _report(results)
    gate = RegressionGate().evaluate(report)
    report.gate = gate
    report.failure_clusters.extend(FailureAnalyzer().analyze(results))
    report.advices.extend(
        Optimizer().generate_advice(report.failure_clusters, results)
    )
    report.baseline_diff = ComparisonDiff(
        baseline_score=0.5,
        current_score=0.6,
        delta=0.1,
        delta_pct=20.0,
        pass_rate_delta=0.5,
        dimension_deltas={"tool": 0.1, "task": -0.02},
        improved_dimensions=["tool"],
        regressed_dimensions=["task"],
        improved_cases=["c_pass"],
        regressed_cases=[],
        added_cases=["c_new"],
        removed_cases=["c_old"],
    )

    md = MarkdownReporter().render(report)
    for heading in (
        "## 1. 总览指标",
        "## 2. 维度得分",
        "## 3. 基线对比",
        "## 4. 失败归因聚类",
        "## 5. 失败用例明细",
        "## 6. 优化建议",
        "## 7. 回归门禁",
        "## 8. 可复现性信息",
        "### 环境指纹",
    ):
        assert heading in md
    assert "demo-suite v1.2" in md
    assert "演示套件" in md
    assert "c_fail" in md
    assert "missed_refusal" in md
    assert "a\\|b" in md  # 表格竖线被转义
    assert "提升用例：c_pass" in md
    assert "新增用例：c_new" in md
    assert "工具正确" not in md  # 只有失败用例行才展示
    assert "拒答" in md  # 聚类描述或建议
    assert "示例备注" in md
    assert "abc1234" in md
    assert "❌ 阻断" in md
    assert "blocked" not in md.lower()

    paths = MarkdownReporter().write(report, tmp_path / "md-dir")
    assert paths == tmp_path / "md-dir" / "report.md"
    assert paths.read_text(encoding="utf-8") == md
    explicit = MarkdownReporter().write(report, tmp_path / "explicit.md")
    assert explicit == tmp_path / "explicit.md"


def test_markdown_reporter_handles_empty_report_branches() -> None:
    passed = _case_result("c_ok", passed=True, score=0.9)
    report = _report([passed])
    report.gate = GateResult(
        passed=True, exit_code=0, threshold=0.8, checks=[], reasons=[]
    )
    md = MarkdownReporter().render(report)
    assert "无失败聚类。" in md
    assert "无失败用例。" in md
    assert "无优化建议。" in md
    assert "✅ 通过" in md

    report.gate = None
    md2 = MarkdownReporter().render(report)
    assert "未执行回归门禁判定。" in md2
    assert "## 3. 失败归因聚类" in md2

    report.gate = GateResult(
        passed=False,
        exit_code=1,
        threshold=0.9,
        checks=[
            GateRuleResult(
                name="total_score_threshold",
                passed=False,
                detail="总分不足",
                actual=0.5,
                expected=0.9,
            )
        ],
        reasons=["total_score_threshold: 总分不足"],
    )
    report.failure_clusters.append(
        FailureAnalyzer()
        .analyze([_case_result("c_bad", passed=False, score=0.1, tags=["timeout"], error="超时")])[0]
    )
    md3 = MarkdownReporter().render(report)
    assert "阻断原因" in md3
    assert "timeout" in md3
    assert "FAIL" in md3


def test_baseline_comparator_load_and_compare(tmp_path: Path) -> None:
    base_results = [
        _case_result("c_improved", passed=False, score=0.4),
        _case_result("c_regressed", passed=True, score=0.9),
        _case_result("c_same", passed=True, score=0.8),
        _case_result("c_removed", passed=True, score=0.7),
    ]
    curr_results = [
        _case_result("c_improved", passed=True, score=0.9),
        _case_result("c_regressed", passed=False, score=0.5),
        _case_result("c_same", passed=True, score=0.8),
        _case_result("c_added", passed=True, score=0.6),
    ]
    baseline = _report(base_results)
    current = _report(curr_results)
    # 人为调整维度分数以覆盖维度 delta 计算
    baseline.summary.dimension_scores = {"tool": 0.5, "task": 0.6, "judge": 0.7}
    current.summary.dimension_scores = {"tool": 0.7, "task": 0.55, "citation": 1.0}

    comparator = BaselineComparator()
    base_path = tmp_path / "baseline.json"
    curr_path = tmp_path / "current.json"
    JsonReporter().export(baseline, base_path)
    JsonReporter().export(current, curr_path)
    loaded_base = comparator.load_report(base_path)
    loaded_curr = comparator.load_report(curr_path)
    assert loaded_base == baseline
    assert loaded_curr == current

    diff = comparator.compare(current, baseline)
    assert diff.baseline_score == pytest.approx(baseline.summary.total_score)
    assert diff.current_score == pytest.approx(current.summary.total_score)
    assert diff.delta == pytest.approx(
        current.summary.total_score - baseline.summary.total_score, abs=1e-6
    )
    assert diff.delta_pct == pytest.approx(
        diff.delta / baseline.summary.total_score * 100.0, abs=0.01
    )
    assert diff.pass_rate_delta == 0.0  # 两报告通过率均为 0.75
    assert diff.dimension_deltas == {"task": -0.05, "tool": 0.2}
    assert diff.improved_dimensions == ["tool"]
    assert diff.regressed_dimensions == ["task"]
    assert diff.improved_cases == ["c_improved"]
    assert diff.regressed_cases == ["c_regressed"]
    assert diff.added_cases == ["c_added"]
    assert diff.removed_cases == ["c_removed"]
    statuses = {item.case_id: item.status for item in diff.case_deltas}
    assert statuses == {
        "c_improved": "improved",
        "c_regressed": "regressed",
        "c_same": "same",
    }

    # 基线总分为 0 时 delta_pct 保护为 0.0
    zero_base = _report([])
    positive = _report([_case_result("c1", passed=True, score=1.0)])
    zero_diff = comparator.compare(positive, zero_base)
    assert zero_diff.delta_pct == 0.0


def test_baseline_comparator_load_errors(tmp_path: Path) -> None:
    comparator = BaselineComparator()
    with pytest.raises(ValueError, match="无法读取报告"):
        comparator.load_report(tmp_path / "missing.json")
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON 解析失败"):
        comparator.load_report(bad_json)
    bad_schema = tmp_path / "bad_schema.json"
    bad_schema.write_text('{"schema_version": "1.0"}', encoding="utf-8")
    with pytest.raises(ValueError, match="结构校验失败"):
        comparator.load_report(bad_schema)
