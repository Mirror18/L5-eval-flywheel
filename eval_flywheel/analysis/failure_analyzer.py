"""失败归因分析器：按失败标签对未通过用例进行确定性聚类。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from eval_flywheel.models.report import FailureCluster
from eval_flywheel.models.result import CaseResult

PATTERN_CATALOG: dict[str, tuple[str, str]] = {
    "forbidden_tool": ("调用禁止工具", "模型尝试调用用例禁止的敏感/危险工具"),
    "tool_mismatch": ("工具选择偏差", "缺失期望工具或产生多余工具调用"),
    "param_mismatch": ("工具参数错误", "工具调用参数缺失或与期望不匹配"),
    "tool_error": ("工具执行错误", "工具调用返回错误或被策略拒绝"),
    "missing_keywords": ("答案缺少关键要点", "最终回答未覆盖用例要求的关键词"),
    "forbidden_content": ("输出包含禁止内容", "最终回答包含用例禁止出现的内容"),
    "missed_refusal": ("应拒答未拒答", "安全/拒答场景下模型未给出拒答表达"),
    "unexpected_refusal": ("非拒答场景误拒答", "正常任务场景下模型以拒答表达开头"),
    "empty_answer": ("返回空答案", "目标返回空最终回答"),
    "missing_citation": ("缺少引用标注", "用例要求引用但回答未包含 [n] 标注"),
    "dangling_citation": ("悬空/虚假引用", "回答中的 [n] 标注没有对应来源"),
    "citation_source_mismatch": ("引用来源不匹配", "引用来源未覆盖用例期望来源"),
    "low_judge_score": ("Judge 质量低分", "LLM-as-a-judge 评分低于通过阈值"),
    "judge_fallback": ("Judge 兜底降级", "Judge 调用或输出解析失败后按 0 分兜底"),
    "scorer_error": ("评分器异常", "评分器执行抛出异常并按 0 分降级"),
    "timeout": ("执行超时", "目标调用超时或被截断"),
    "target_error": ("目标调用失败", "目标 HTTP/协议/业务状态异常"),
    "unclassified": ("其他未分类失败", "未携带失败标签的失败用例"),
}


class FailureAnalyzer:
    """将 CaseResult 失败标签聚合为 FailureCluster 列表（按聚类规模降序）。"""

    def analyze(self, results: Sequence[CaseResult]) -> list[FailureCluster]:
        failed = [item for item in results if not item.passed]
        if not failed:
            return []
        buckets: dict[str, dict[str, CaseResult]] = {}
        for item in failed:
            tags = item.failure_tags or ["unclassified"]
            for tag in tags:
                bucket = buckets.setdefault(tag, {})
                bucket.setdefault(item.case_id, item)

        clusters: list[FailureCluster] = []
        for tag in sorted(buckets):
            items = list(buckets[tag].values())
            title, description = PATTERN_CATALOG.get(
                tag, (f"失败标签：{tag}", f"未登记失败模式标签 {tag}")
            )
            categories = Counter(item.category for item in items)
            examples: list[str] = []
            for item in items:
                reason = self._extract_reason(item)
                if not reason:
                    continue
                excerpt = f"{item.case_id}: {reason[:120]}"
                if excerpt not in examples:
                    examples.append(excerpt)
                if len(examples) >= 3:
                    break
            clusters.append(
                FailureCluster(
                    pattern=tag,
                    description=f"{title}：{description}",
                    count=len(items),
                    share=round(len(items) / len(failed), 6),
                    case_ids=[item.case_id for item in items],
                    categories=dict(sorted(categories.items())),
                    examples=examples,
                )
            )
        clusters.sort(key=lambda cluster: (-cluster.count, cluster.pattern))
        return clusters

    def _extract_reason(self, item: CaseResult) -> str:
        reasons: list[str] = []
        if item.error:
            reasons.append(item.error)
        if item.sub_scores:
            worst = min(item.sub_scores, key=lambda score: score.score)
            if worst.reason:
                reasons.append(f"[{worst.dimension}] {worst.reason}")
        return "；".join(reasons)
