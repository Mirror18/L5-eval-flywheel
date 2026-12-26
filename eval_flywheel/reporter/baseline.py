"""基线比对计算器：加载报告 JSON 并计算当前与基线的总分、维度与用例差异。"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from eval_flywheel.models.report import CaseScoreDiff, ComparisonDiff, EvalReport

_EPS = 1e-6


class BaselineComparator:
    """EvalReport 基线加载与差异计算。"""

    @staticmethod
    def load_report(path: str | Path) -> EvalReport:
        """读取并严格校验 report.json。"""
        file_path = Path(path)
        try:
            text = file_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"无法读取报告 {file_path}: {exc}") from exc
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"报告 JSON 解析失败 ({file_path}): {exc}") from exc
        try:
            return EvalReport.model_validate(data)
        except ValidationError as exc:
            raise ValueError(f"报告结构校验失败 ({file_path}): {exc}") from exc

    def compare(self, current: EvalReport, baseline: EvalReport) -> ComparisonDiff:
        """计算当前报告相对基线报告的 Delta 差异。"""
        baseline_score = baseline.summary.total_score
        current_score = current.summary.total_score
        delta = round(current_score - baseline_score, 6)
        delta_pct = (
            round(delta / baseline_score * 100.0, 2) if baseline_score > 0 else 0.0
        )
        pass_rate_delta = round(
            current.summary.pass_rate - baseline.summary.pass_rate, 6
        )

        common_dims = sorted(
            set(current.summary.dimension_scores) & set(baseline.summary.dimension_scores)
        )
        dimension_deltas = {
            dim: round(
                current.summary.dimension_scores[dim] - baseline.summary.dimension_scores[dim],
                6,
            )
            for dim in common_dims
        }
        improved_dimensions = [
            dim for dim, value in dimension_deltas.items() if value > _EPS
        ]
        regressed_dimensions = [
            dim for dim, value in dimension_deltas.items() if value < -_EPS
        ]

        current_cases = {item.case_id: item for item in current.case_results}
        baseline_cases = {item.case_id: item for item in baseline.case_results}
        common_cases = sorted(set(current_cases) & set(baseline_cases))
        case_deltas: list[CaseScoreDiff] = []
        improved_cases: list[str] = []
        regressed_cases: list[str] = []
        for case_id in common_cases:
            cur_score = current_cases[case_id].total_score
            base_score = baseline_cases[case_id].total_score
            case_delta = round(cur_score - base_score, 6)
            if case_delta > _EPS:
                status = "improved"
                improved_cases.append(case_id)
            elif case_delta < -_EPS:
                status = "regressed"
                regressed_cases.append(case_id)
            else:
                status = "same"
            case_deltas.append(
                CaseScoreDiff(
                    case_id=case_id,
                    baseline_score=base_score,
                    current_score=cur_score,
                    delta=case_delta,
                    status=status,
                )
            )

        added_cases = sorted(set(current_cases) - set(baseline_cases))
        removed_cases = sorted(set(baseline_cases) - set(current_cases))
        return ComparisonDiff(
            baseline_score=baseline_score,
            current_score=current_score,
            delta=delta,
            delta_pct=delta_pct,
            pass_rate_delta=pass_rate_delta,
            dimension_deltas=dimension_deltas,
            improved_dimensions=improved_dimensions,
            regressed_dimensions=regressed_dimensions,
            case_deltas=case_deltas,
            improved_cases=improved_cases,
            regressed_cases=regressed_cases,
            added_cases=added_cases,
            removed_cases=removed_cases,
        )
