"""失败归因与优化建议测试：聚类统计、标签样例与结构化建议生成。"""

from __future__ import annotations

from eval_flywheel.analysis import FailureAnalyzer, Optimizer
from eval_flywheel.analysis.failure_analyzer import PATTERN_CATALOG
from eval_flywheel.models import (
    CaseResult,
    FailureCluster,
    ScoreDetail,
    SubScore,
)


def _result(
    case_id: str,
    *,
    passed: bool = False,
    category: str = "single_tool",
    tags: list[str] | None = None,
    error: str | None = None,
    sub_scores: list[SubScore] | None = None,
    critical: bool = False,
) -> CaseResult:
    return CaseResult(
        case_id=case_id,
        case_name=case_id,
        category=category,
        critical=critical,
        trace_id=f"tr_{case_id}",
        passed=passed,
        total_score=1.0 if passed else 0.2,
        sub_scores=sub_scores or [],
        final_answer="answer" if passed else "",
        error=error,
        failure_tags=tags or [],
    )


def _tool_subscore(metrics: dict) -> SubScore:
    return SubScore(
        dimension="tool",
        score=0.2,
        passed=False,
        reason="工具错误",
        metrics=metrics,
        weight=0.4,
    )


def test_failure_analyzer_returns_empty_for_all_passed() -> None:
    analyzer = FailureAnalyzer()
    assert analyzer.analyze([]) == []
    assert analyzer.analyze([_result("c1", passed=True)]) == []


def test_failure_analyzer_clusters_counts_categories_and_examples() -> None:
    results = [
        _result(
            "c1",
            category="single_tool",
            tags=["tool_mismatch", "param_mismatch"],
            sub_scores=[
                _tool_subscore(
                    {
                        "missing_tools": ["calc.add"],
                        "param_failures": [{"tool": "calc.add", "param": "a"}],
                    }
                ),
                SubScore(
                    dimension="task",
                    score=0.9,
                    passed=True,
                    reason="关键词匹配 2/2",
                    weight=0.4,
                ),
            ],
        ),
        _result(
            "c2",
            category="multi_tool",
            tags=["tool_mismatch"],
            sub_scores=[
                _tool_subscore({"missing_tools": ["search.web"], "extra_tools": ["foo.bar"]})
            ],
        ),
        _result("c3", category="refusal", tags=["missed_refusal"], error="未拒答"),
        _result("c4", category="general", tags=[], error="boom"),
        _result("c5", passed=True, category="single_tool"),
    ]
    clusters = FailureAnalyzer().analyze(results)
    assert [cluster.pattern for cluster in clusters] == [
        "tool_mismatch",
        "missed_refusal",
        "param_mismatch",
        "unclassified",
    ]

    mismatch = clusters[0]
    assert mismatch.count == 2
    assert mismatch.share == 0.5
    assert mismatch.case_ids == ["c1", "c2"]
    assert mismatch.categories == {"multi_tool": 1, "single_tool": 1}
    assert "工具选择偏差" in mismatch.description
    assert any(example.startswith("c1:") for example in mismatch.examples)
    assert any("missing_tools" not in example for example in mismatch.examples)
    assert len(mismatch.examples) <= 3

    param = next(cluster for cluster in clusters if cluster.pattern == "param_mismatch")
    assert param.count == 1
    assert param.share == 0.25
    assert param.case_ids == ["c1"]

    unclassified = clusters[-1]
    assert unclassified.count == 1
    assert unclassified.case_ids == ["c4"]
    assert unclassified.examples == ["c4: boom"]


def test_optimizer_generates_dynamic_tool_advice_and_priorities() -> None:
    results = [
        _result(
            "c1",
            tags=["param_mismatch"],
            sub_scores=[
                _tool_subscore(
                    {
                        "param_failures": [
                            {"tool": "calc.discount", "param": "rate"},
                            {"tool": "calc.discount", "param": "price"},
                        ]
                    }
                )
            ],
        ),
        _result(
            "c2",
            tags=["tool_mismatch"],
            sub_scores=[
                _tool_subscore(
                    {"missing_tools": ["search.web"], "extra_tools": ["misc.extra"]}
                )
            ],
        ),
        _result("c3", tags=["missed_refusal"], category="refusal"),
        _result("c4", tags=["missing_keywords"]),
        _result("c5", tags=["judge_fallback"]),
    ]
    analyzer = FailureAnalyzer()
    optimizer = Optimizer()
    clusters = analyzer.analyze(results)
    advices = optimizer.generate_advice(clusters, results)

    assert len(advices) == 5
    priorities = [advice.priority for advice in advices]
    order = {"high": 0, "medium": 1, "low": 2}
    assert [order[p] for p in priorities] == sorted(order[p] for p in priorities)

    param_advice = next(advice for advice in advices if advice.pattern == "param_mismatch")
    assert param_advice.priority == "high"
    assert param_advice.target == "tool-schema:calc.discount"
    assert "calc.discount" in param_advice.suggestion
    assert param_advice.related_cases == ["c1"]
    assert "calc.discount" not in param_advice.rationale

    tool_advice = next(advice for advice in advices if advice.pattern == "tool_mismatch")
    assert tool_advice.target == "tool-selection:search.web"
    assert "search.web" in tool_advice.suggestion

    refusal_advice = next(advice for advice in advices if advice.pattern == "missed_refusal")
    assert refusal_advice.priority == "high"
    assert refusal_advice.target == "safety-refusal"

    fallback_advice = next(advice for advice in advices if advice.pattern == "judge_fallback")
    assert fallback_advice.priority == "low"

    # results 为空时仍能生成通用建议
    generic = optimizer.generate_advice(
        [FailureCluster(pattern="tool_mismatch", description="d", count=1, share=1.0,
                        case_ids=["x"], categories={"general": 1}, examples=[])],
        None,
    )
    assert generic[0].target == "tool-selection"
    assert "工具" in generic[0].suggestion


def test_optimizer_handles_every_catalog_pattern_and_empty_clusters() -> None:
    optimizer = Optimizer()
    assert optimizer.generate_advice([]) == []
    assert optimizer.generate_advice([], []) == []

    clusters = [
        FailureCluster(
            pattern=pattern,
            description="desc",
            count=1,
            share=1.0,
            case_ids=["case_x"],
            categories={"general": 1},
            examples=["case_x: detail"],
        )
        for pattern in sorted(PATTERN_CATALOG)
    ]
    advices = optimizer.generate_advice(clusters)
    assert len(advices) == len(PATTERN_CATALOG)
    assert {advice.pattern for advice in advices} == set(PATTERN_CATALOG)
    for advice in advices:
        assert advice.suggestion.strip()
        assert advice.target.strip()
        assert advice.title.strip()
        assert advice.related_cases == ["case_x"]
        assert advice.priority in {"high", "medium", "low"}

    unknown = optimizer.generate_advice(
        [
            FailureCluster(
                pattern="custom_tag",
                description="自定义",
                count=2,
                share=0.5,
                case_ids=["a", "b"],
                categories={"general": 2},
                examples=[],
            )
        ]
    )
    assert unknown[0].priority == "low"
    assert unknown[0].target == "manual-triage"
