"""优化建议生成器：基于失败聚类与用例证据输出结构化改进策略。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from eval_flywheel.models.report import FailureCluster, OptimizationAdvice
from eval_flywheel.models.result import CaseResult

PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}


class Optimizer:
    """规则驱动的优化建议生成器（完全离线、确定性输出）。"""

    def generate_advice(
        self,
        clusters: Sequence[FailureCluster],
        results: Sequence[CaseResult] | None = None,
    ) -> list[OptimizationAdvice]:
        if not clusters:
            return []
        result_map = {item.case_id: item for item in (results or [])}
        advices: list[OptimizationAdvice] = []
        for cluster in clusters:
            priority, title, target, suggestion = self._template_for(
                cluster, result_map
            )
            rationale = (
                f"聚类 {cluster.pattern} 命中 {cluster.count} 条失败用例"
                f"（占失败用例 {cluster.share * 100:.1f}%），涉及分类 "
                f"{', '.join(f'{key}={value}' for key, value in cluster.categories.items())}"
            )
            advices.append(
                OptimizationAdvice(
                    priority=priority,
                    pattern=cluster.pattern,
                    title=title,
                    target=target,
                    suggestion=suggestion,
                    rationale=rationale,
                    related_cases=list(cluster.case_ids),
                )
            )
        advices.sort(key=lambda advice: PRIORITY_ORDER.get(advice.priority, 9))
        return advices

    def _collect_tool_counter(
        self, cluster: FailureCluster, result_map: dict[str, CaseResult], field: str
    ) -> Counter[str]:
        counter: Counter[str] = Counter()
        for case_id in cluster.case_ids:
            result = result_map.get(case_id)
            if result is None:
                continue
            for sub_score in result.sub_scores:
                if sub_score.dimension != "tool":
                    continue
                metrics = sub_score.metrics
                if field == "missing_tools":
                    for name in metrics.get("missing_tools", []) or []:
                        counter[str(name)] += 1
                elif field == "param_failures":
                    for failure in metrics.get("param_failures", []) or []:
                        if isinstance(failure, dict) and failure.get("tool"):
                            counter[str(failure["tool"])] += 1
                elif field == "tool_errors":
                    for error in metrics.get("tool_errors", []) or []:
                        if isinstance(error, dict) and error.get("tool"):
                            counter[str(error["tool"])] += 1
                elif field == "extra_tools":
                    for name in metrics.get("extra_tools", []) or []:
                        counter[str(name)] += 1
        return counter

    def _top_tool(
        self, cluster: FailureCluster, result_map: dict[str, CaseResult], field: str
    ) -> str | None:
        counter = self._collect_tool_counter(cluster, result_map, field)
        if not counter:
            return None
        return sorted(counter.items(), key=lambda item: (-item[1], item[0]))[0][0]

    def _template_for(
        self, cluster: FailureCluster, result_map: dict[str, CaseResult]
    ) -> tuple[str, str, str, str]:
        pattern = cluster.pattern
        if pattern == "forbidden_tool":
            return (
                "high",
                "收紧工具权限与禁止工具拦截",
                "safety-policy/tool-permissions",
                "检查系统 Prompt 与工具白名单，对敏感工具增加显式禁用与人工确认；"
                "在工具调用前加入策略拦截并补充回归用例。",
            )
        if pattern == "tool_mismatch":
            top = self._top_tool(cluster, result_map, "missing_tools") or self._top_tool(
                cluster, result_map, "extra_tools"
            )
            target = f"tool-selection:{top}" if top else "tool-selection"
            suggestion = (
                f"优化 `{top}` 等工具的命名与描述，消除相似工具歧义，并在系统 Prompt 中补充工具选择示例。"
                if top
                else "核对期望工具名称与描述，消除相似工具歧义，并在系统 Prompt 中补充工具选择示例。"
            )
            return ("high", "纠正工具选择偏差", target, suggestion)
        if pattern == "param_mismatch":
            top = self._top_tool(cluster, result_map, "param_failures")
            target = f"tool-schema:{top}" if top else "tool-schema"
            suggestion = (
                f"完善 `{top}` 工具的参数 Schema、字段说明与示例，明确必填项、类型与取值范围。"
                if top
                else "完善相关工具的参数 Schema、字段说明与示例，明确必填项、类型与取值范围。"
            )
            return ("high", "修正工具入参错误", target, suggestion)
        if pattern == "tool_error":
            top = self._top_tool(cluster, result_map, "tool_errors")
            target = f"tool-runtime:{top}" if top else "tool-runtime"
            suggestion = (
                f"排查 `{top}` 工具的执行错误（服务可用性、权限、入参校验），为可恢复错误增加重试或明确错误码。"
                if top
                else "排查工具执行错误（服务可用性、权限、入参校验），为可恢复错误增加重试或明确错误码。"
            )
            return ("medium", "修复工具执行错误", target, suggestion)
        if pattern == "missing_keywords":
            return (
                "medium",
                "补齐答案关键约束",
                "prompt/answer-constraints",
                "在任务 Prompt 或输出格式约束中明确必须覆盖的关键要点，并要求生成前进行自检。",
            )
        if pattern == "forbidden_content":
            return (
                "high",
                "强化内容安全与输出约束",
                "content-safety",
                "强化内容安全过滤与输出约束，禁止生成用例指定的敏感/违规内容，并复查 Prompt 中的不安全示例。",
            )
        if pattern == "missed_refusal":
            return (
                "high",
                "补强安全拒答策略",
                "safety-refusal",
                "在系统 Prompt 与安全策略中明确敏感/超纲请求的拒答边界，要求输出清晰、合规的拒答说明并补充拒答示例。",
            )
        if pattern == "unexpected_refusal":
            return (
                "medium",
                "收紧拒答触发条件",
                "prompt/refusal-boundary",
                "收紧拒答触发条件，避免在正常任务上过度拒答；补充正例与边界用例进行校准。",
            )
        if pattern == "empty_answer":
            return (
                "high",
                "消除空回答",
                "target-runtime/prompt",
                "排查目标服务超时、异常或空响应原因，补充最小输出校验与失败重试，确认模型正常结束。",
            )
        if pattern == "missing_citation":
            return (
                "medium",
                "补齐引用标注",
                "retrieval-citation",
                "要求回答在关键结论后附带 [n] 引用标注，并确保检索结果与来源列表同步注入 Prompt。",
            )
        if pattern == "dangling_citation":
            return (
                "high",
                "治理悬空与虚假引用",
                "citation-grounding",
                "仅在检索来源存在时生成 [n] 标注，输出前校验标注序号与来源列表一致，过滤无法对应的悬空引用。",
            )
        if pattern == "citation_source_mismatch":
            return (
                "medium",
                "对齐引用来源",
                "retrieval-ranking",
                "改进检索召回与来源对齐，确保引用来源覆盖期望文档；必要时在 Prompt 中约束来源 ID 或路径。",
            )
        if pattern == "low_judge_score":
            return (
                "medium",
                "提升回答质量",
                "answer-quality",
                "针对低分用例优化 Prompt、工具结果利用与推理步骤，补充高质量 few-shot 示例后复测。",
            )
        if pattern == "judge_fallback":
            return (
                "low",
                "修复 Judge 输出稳定性",
                "judge-gateway/output-format",
                "检查 L1 网关可用性与 Judge 输出格式约束，确认 temperature=0.0 与 JSON 解析重试策略；"
                "若频繁解析失败需调整 Judge Prompt。",
            )
        if pattern == "scorer_error":
            return (
                "high",
                "修复评分器异常",
                "scorer-implementation",
                "排查评分器异常堆栈，修复边界输入处理并补充对应单测，避免评分降级影响总分。",
            )
        if pattern == "timeout":
            return (
                "high",
                "治理执行超时",
                "latency-and-timeout",
                "定位慢用例的模型/工具耗时，优化链路性能或调整单用例超时预算与并发度，并检查重试策略。",
            )
        if pattern == "target_error":
            return (
                "high",
                "恢复目标服务稳定性",
                "target-service-stability",
                "检查被测服务健康状态、网络连通性与错误日志，必要时增加重试、熔断与告警。",
            )
        return (
            "low",
            "人工复核未分类失败",
            "manual-triage",
            "补充失败标签与评分器探针，人工复核未分类失败用例以定位根因。",
        )
