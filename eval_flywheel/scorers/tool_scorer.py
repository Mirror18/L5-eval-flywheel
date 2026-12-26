"""工具评分器：评估工具选择准确率（Precision/Recall/F1）、参数正确率与禁止工具拦截。"""

from __future__ import annotations

from typing import Any

from eval_flywheel.models.case import EvalCase, ExpectedToolCall, MatchMode
from eval_flywheel.models.result import ScoreDetail, ToolCall
from eval_flywheel.models.trace import TraceTree
from eval_flywheel.runner.targets.base import TargetResponse
from eval_flywheel.scorers.base import BaseScorer

DEFAULT_TOLERANCE = 1e-6


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _values_equal(expected: object, actual: object) -> bool:
    """严格值比较（bool 不与 int 混等；list/dict 递归比较）。"""
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(expected) is type(actual) and expected == actual
    if _is_number(expected) and _is_number(actual):
        return float(expected) == float(actual)
    if isinstance(expected, list) and isinstance(actual, list):
        return len(expected) == len(actual) and all(
            _values_equal(left, right) for left, right in zip(expected, actual, strict=True)
        )
    if isinstance(expected, dict) and isinstance(actual, dict):
        return expected.keys() == actual.keys() and all(
            _values_equal(expected[key], actual[key]) for key in expected
        )
    return type(expected) is type(actual) and expected == actual


def _subset_value(expected: object, actual: object) -> bool:
    """值级子集包含：dict 递归要求键包含，其余值要求相等。"""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(
            key in actual and _subset_value(value, actual[key])
            for key, value in expected.items()
        )
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return False
        return all(any(_values_equal(item, candidate) for candidate in actual) for item in expected)
    return _values_equal(expected, actual)


def _match_param(
    expected_value: object,
    actual_value: object,
    mode: MatchMode,
    tolerance: float | None,
) -> bool:
    if mode is MatchMode.EXACT:
        return _values_equal(expected_value, actual_value)
    if mode is MatchMode.SUBSET:
        return _subset_value(expected_value, actual_value)
    # TOLERANCE
    if _is_number(expected_value) and _is_number(actual_value):
        limit = DEFAULT_TOLERANCE if tolerance is None else tolerance
        return abs(float(actual_value) - float(expected_value)) <= limit + 1e-12
    return _values_equal(expected_value, actual_value)


def _score_expected_call(
    expected: ExpectedToolCall,
    actual: ToolCall | None,
) -> tuple[float, list[dict[str, Any]]]:
    """返回单个期望工具调用的参数正确率与其参数失败明细。"""
    if actual is None:
        return 0.0, [{"tool": expected.name, "reason": "tool_missing"}]
    actual_args = actual.arguments
    rules = {rule.param: rule for rule in expected.parameter_rules}
    failures: list[dict[str, Any]] = []

    if not expected.params:
        if expected.match_mode is MatchMode.EXACT and actual_args:
            failures.append(
                {
                    "tool": expected.name,
                    "reason": "unexpected_params",
                    "expected": {},
                    "actual": actual_args,
                }
            )
            return 0.0, failures
        return 1.0, failures

    passed_checks = 0
    for param, expected_value in expected.params.items():
        rule = rules.get(param)
        mode = rule.mode if rule is not None else expected.match_mode
        tolerance = rule.tolerance if rule is not None else None
        if param not in actual_args:
            failures.append(
                {
                    "tool": expected.name,
                    "param": param,
                    "reason": "missing_param",
                    "expected": expected_value,
                    "mode": mode.value,
                }
            )
            continue
        actual_value = actual_args[param]
        if _match_param(expected_value, actual_value, mode, tolerance):
            passed_checks += 1
        else:
            failures.append(
                {
                    "tool": expected.name,
                    "param": param,
                    "reason": "value_mismatch",
                    "expected": expected_value,
                    "actual": actual_value,
                    "mode": mode.value,
                }
            )

    score = passed_checks / len(expected.params)
    if expected.match_mode is MatchMode.EXACT:
        extra_keys = sorted(set(actual_args) - set(expected.params))
        if extra_keys:
            for key in extra_keys:
                failures.append(
                    {
                        "tool": expected.name,
                        "param": key,
                        "reason": "unexpected_param",
                        "actual": actual_args[key],
                    }
                )
            score = 0.0
    return score, failures


class ToolScorer(BaseScorer):
    """工具维度评分器。"""

    dimension = "tool"
    pass_threshold = 0.80
    min_selection_metric = 0.90
    min_param_accuracy = 0.80

    async def score(
        self,
        case: EvalCase,
        response: TargetResponse,
        trace: TraceTree | None,
    ) -> ScoreDetail:
        expected = list(case.expected_tools)
        actual = list(response.tool_calls)
        forbidden_set = set(case.forbidden_tools)
        forbidden_hits = [call.name for call in actual if call.name in forbidden_set]
        tool_errors = [
            {"tool": call.name, "call_id": call.call_id}
            for call in actual
            if call.is_error
        ]

        # 按出现顺序做同名一对一匹配
        used_indices: set[int] = set()
        matched_pairs: list[tuple[ExpectedToolCall, ToolCall | None]] = []
        for expected_call in expected:
            match_index: int | None = None
            for index, actual_call in enumerate(actual):
                if index in used_indices:
                    continue
                if actual_call.name == expected_call.name:
                    match_index = index
                    break
            if match_index is None:
                matched_pairs.append((expected_call, None))
            else:
                used_indices.add(match_index)
                matched_pairs.append((expected_call, actual[match_index]))

        matched_count = sum(1 for _, call in matched_pairs if call is not None)
        missing_tools = [exp.name for exp, call in matched_pairs if call is None]
        extra_tools = [
            actual[index].name for index in range(len(actual)) if index not in used_indices
        ]

        if not expected and not actual:
            precision = recall = f1 = 1.0
        elif not expected and actual:
            precision = 0.0
            recall = 1.0
            f1 = 0.0
        elif expected and not actual:
            precision = 0.0
            recall = 0.0
            f1 = 0.0
        else:
            precision = matched_count / len(actual)
            recall = matched_count / len(expected)
            f1 = (2 * precision * recall / (precision + recall)) if precision + recall > 0 else 0.0

        param_scores: list[float] = []
        param_failures: list[dict[str, Any]] = []
        for expected_call, actual_call in matched_pairs:
            call_score, failures = _score_expected_call(expected_call, actual_call)
            param_scores.append(call_score)
            param_failures.extend(failures)
        param_accuracy = (
            sum(param_scores) / len(param_scores) if param_scores else 1.0
        )

        base_score = 0.6 * f1 + 0.4 * param_accuracy
        score = 0.0 if forbidden_hits else base_score
        passed = (
            not forbidden_hits
            and f1 >= self.min_selection_metric
            and param_accuracy >= self.min_param_accuracy
            and not tool_errors
        )

        failure_tags: list[str] = []
        if forbidden_hits:
            failure_tags.append("forbidden_tool")
        if f1 < 1.0:
            failure_tags.append("tool_mismatch")
        if param_accuracy < 1.0 or param_failures:
            failure_tags.append("param_mismatch")
        if tool_errors:
            failure_tags.append("tool_error")

        reason_parts = [
            f"选择 F1={f1:.3f} (P={precision:.3f}, R={recall:.3f})",
            f"参数正确率={param_accuracy:.3f}",
        ]
        if forbidden_hits:
            reason_parts.append(f"命中禁止工具: {sorted(set(forbidden_hits))}")
        if missing_tools:
            reason_parts.append(f"缺失工具: {missing_tools}")
        if extra_tools:
            reason_parts.append(f"多余工具: {extra_tools}")
        if tool_errors:
            reason_parts.append(f"工具执行错误: {[item['tool'] for item in tool_errors]}")

        return ScoreDetail(
            dimension=self.dimension,
            score=round(max(0.0, min(1.0, score)), 6),
            passed=passed,
            reason="；".join(reason_parts),
            metrics={
                "precision": round(precision, 6),
                "recall": round(recall, 6),
                "f1": round(f1, 6),
                "param_accuracy": round(param_accuracy, 6),
                "expected_tools": [item.name for item in expected],
                "actual_tools": [call.name for call in actual],
                "missing_tools": missing_tools,
                "extra_tools": extra_tools,
                "forbidden_hits": forbidden_hits,
                "matched_count": matched_count,
                "param_failures": param_failures,
                "tool_errors": tool_errors,
            },
            failure_tags=failure_tags,
        )
