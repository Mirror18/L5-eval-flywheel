"""Markdown 报告渲染器：输出人类可读的指标摘要、失败详情、建议与门禁结果。"""

from __future__ import annotations

from pathlib import Path

from eval_flywheel.models.report import EvalReport


def _escape(value: object) -> str:
    """转义 Markdown 表格单元格中的竖线与换行。"""
    text = str(value).replace("\r", " ").replace("\n", " ")
    return text.replace("|", "\\|")


def _score_status(score: float) -> str:
    if score >= 0.8:
        return "达标"
    if score >= 0.6:
        return "接近"
    return "偏低"


class MarkdownReporter:
    """EvalReport → `report.md` 渲染器。"""

    def render(self, report: EvalReport) -> str:
        lines: list[str] = []
        lines.append(f"# L5 评测报告：{report.suite_name} v{report.suite_version}")
        lines.append("")
        lines.append(
            f"> 生成时间：{report.generated_at} · Schema：{report.schema_version} · "
            f"目标：{report.target.kind}"
            + (f"（{report.target.url}）" if report.target.url else "")
        )
        if report.suite_description:
            lines.append(f"> 套件说明：{report.suite_description}")
        lines.append("")

        summary = report.summary
        lines.append("## 1. 总览指标")
        lines.append("")
        lines.append("| 指标 | 数值 |")
        lines.append("|---|---|")
        lines.append(f"| 综合得分 | {summary.total_score:.4f} |")
        lines.append(
            f"| 通过率 | {summary.pass_rate * 100:.1f}% "
            f"({summary.passed_cases}/{summary.total_cases}) |"
        )
        lines.append(f"| 平均耗时 | {summary.avg_latency_ms:.1f} ms |")
        lines.append(f"| 总成本 | ${summary.total_cost_usd:.4f} |")
        lines.append(
            f"| Token 用量 | 输入 {summary.total_input_tokens} / "
            f"输出 {summary.total_output_tokens} |"
        )
        lines.append("")

        lines.append("## 2. 维度得分")
        lines.append("")
        lines.append("| 维度 | 平均分 | 有效权重 | 状态 |")
        lines.append("|---|---:|---:|---|")
        weights = report.reproducibility.weights
        for dimension in sorted(summary.dimension_scores):
            score = summary.dimension_scores[dimension]
            weight = weights.get(dimension)
            weight_text = f"{weight:.4f}" if weight is not None else "-"
            lines.append(
                f"| {dimension} | {score:.4f} | {weight_text} | {_score_status(score)} |"
            )
        if not summary.dimension_scores:
            lines.append("| - | - | - | - |")
        lines.append("")

        if report.baseline_diff is not None:
            diff = report.baseline_diff
            lines.append("## 3. 基线对比")
            lines.append("")
            lines.append(
                f"- 综合得分：{diff.baseline_score:.4f} → {diff.current_score:.4f} "
                f"（Δ {diff.delta:+.4f}，{diff.delta_pct:+.2f}%）"
            )
            lines.append(f"- 通过率变化：{diff.pass_rate_delta:+.4f}")
            if diff.improved_cases:
                lines.append(f"- 提升用例：{', '.join(diff.improved_cases)}")
            if diff.regressed_cases:
                lines.append(f"- 退化用例：{', '.join(diff.regressed_cases)}")
            if diff.added_cases:
                lines.append(f"- 新增用例：{', '.join(diff.added_cases)}")
            if diff.removed_cases:
                lines.append(f"- 移除用例：{', '.join(diff.removed_cases)}")
            lines.append("")
            if diff.dimension_deltas:
                lines.append("| 维度 | 变化 (Δ) |")
                lines.append("|---|---:|")
                for dimension in sorted(diff.dimension_deltas):
                    lines.append(
                        f"| {dimension} | {diff.dimension_deltas[dimension]:+.4f} |"
                    )
                lines.append("")

        section = 4 if report.baseline_diff is not None else 3
        lines.append(f"## {section}. 失败归因聚类")
        lines.append("")
        if report.failure_clusters:
            lines.append("| 模式 | 描述 | 数量 | 占比 | 分类分布 |")
            lines.append("|---|---|---:|---:|---|")
            for cluster in report.failure_clusters:
                categories = ", ".join(
                    f"{key}={value}" for key, value in cluster.categories.items()
                )
                lines.append(
                    f"| `{cluster.pattern}` | {_escape(cluster.description)} | "
                    f"{cluster.count} | {cluster.share * 100:.1f}% | {_escape(categories)} |"
                )
            examples = [
                example for cluster in report.failure_clusters for example in cluster.examples
            ]
            if examples:
                lines.append("")
                lines.append("**样例：**")
                lines.append("")
                for example in examples[:5]:
                    lines.append(f"- {_escape(example)}")
        else:
            lines.append("无失败聚类。")
        lines.append("")

        section += 1
        lines.append(f"## {section}. 失败用例明细")
        lines.append("")
        failed_cases = [item for item in report.case_results if not item.passed]
        if failed_cases:
            lines.append("| 用例 | 分类 | 得分 | 失败标签 | 原因摘要 |")
            lines.append("|---|---|---:|---|---|")
            for item in failed_cases:
                tags = ", ".join(item.failure_tags) if item.failure_tags else "-"
                reason = item.error or ""
                if not reason and item.sub_scores:
                    worst = min(item.sub_scores, key=lambda sub: sub.score)
                    reason = f"[{worst.dimension}] {worst.reason}"
                lines.append(
                    f"| `{item.case_id}` | {item.category} | {item.total_score:.4f} | "
                    f"{_escape(tags)} | {_escape(reason[:160])} |"
                )
        else:
            lines.append("无失败用例。")
        lines.append("")

        section += 1
        lines.append(f"## {section}. 优化建议")
        lines.append("")
        if report.advices:
            for index, advice in enumerate(report.advices, start=1):
                related = ", ".join(f"`{case_id}`" for case_id in advice.related_cases)
                lines.append(
                    f"{index}. **[{advice.priority}] {advice.title}**"
                    f"（`{advice.pattern}` → `{advice.target}`）"
                )
                lines.append(f"   - 建议：{advice.suggestion}")
                lines.append(f"   - 依据：{advice.rationale}")
                lines.append(f"   - 关联用例：{related}")
        else:
            lines.append("无优化建议。")
        lines.append("")

        section += 1
        lines.append(f"## {section}. 回归门禁")
        lines.append("")
        if report.gate is None:
            lines.append("未执行回归门禁判定。")
        else:
            gate = report.gate
            verdict = "✅ 通过" if gate.passed else "❌ 阻断"
            lines.append(
                f"- 结论：**{verdict}**（退出码 {gate.exit_code}，总分阈值 {gate.threshold:.4f}）"
            )
            if gate.reasons:
                lines.append("- 阻断原因：")
                for reason in gate.reasons:
                    lines.append(f"  - {reason}")
            lines.append("")
            lines.append("| 规则 | 结果 | 详情 | 实际 | 期望 |")
            lines.append("|---|---|---|---|---|")
            for check in gate.checks:
                result_text = "PASS" if check.passed else "FAIL"
                lines.append(
                    f"| `{check.name}` | {result_text} | {_escape(check.detail)} | "
                    f"{_escape(check.actual if check.actual is not None else '-')} | "
                    f"{_escape(check.expected if check.expected is not None else '-')} |"
                )
        lines.append("")

        section += 1
        lines.append(f"## {section}. 可复现性信息")
        lines.append("")
        repro = report.reproducibility
        lines.append(f"- 随机种子：{repro.seed}")
        judge_text = "启用" if repro.judge_enabled else "未启用"
        if repro.judge_model:
            judge_text += f"（{repro.judge_model}）"
        lines.append(f"- LLM-as-a-judge：{judge_text}")
        lines.append(f"- Judge temperature：{repro.judge_temperature}")
        lines.append(
            "- 启用维度：" + (", ".join(repro.active_dimensions) or "-")
        )
        weights_text = ", ".join(
            f"{key}={value:.4f}" for key, value in sorted(repro.weights.items())
        )
        lines.append(f"- 有效权重：{weights_text or '-'}")
        for note in repro.notes:
            lines.append(f"- 备注：{note}")
        lines.append("")
        if report.environment:
            lines.append("### 环境指纹")
            lines.append("")
            for key in sorted(report.environment):
                lines.append(f"- {key}: {report.environment[key]}")
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    def write(self, report: EvalReport, output_path: str | Path) -> Path:
        """写出 Markdown 报告；`output_path` 无 `.md` 后缀时视为目录并写入 `report.md`。"""
        path = Path(output_path)
        if path.suffix.lower() != ".md":
            path = path / "report.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.render(report), encoding="utf-8")
        return path
