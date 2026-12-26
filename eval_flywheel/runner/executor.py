"""异步评测编排引擎：并发控制、超时重试、异常隔离、评分矩阵调度与 Trace 落盘。"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Protocol

from eval_flywheel.config import EvalConfig
from eval_flywheel.models.case import EvalCase
from eval_flywheel.models.result import CaseResult, ScoreDetail, SubScore, TokenUsage
from eval_flywheel.models.suite import EvalSuite
from eval_flywheel.models.trace import TraceTree
from eval_flywheel.runner.targets.base import (
    BaseTarget,
    TargetResponse,
    TargetTimeoutError,
    is_success_status,
)

if TYPE_CHECKING:
    from eval_flywheel.traces.collector import TraceCollector
    from eval_flywheel.traces.writer import TraceWriter

logger = logging.getLogger(__name__)

HARD_FAILURE_TAGS = frozenset(
    {
        "forbidden_tool",
        "forbidden_content",
        "missed_refusal",
        "target_error",
        "timeout",
        "scorer_error",
    }
)
CASE_PASS_SCORE_DEFAULT = 0.60


class ScorerProtocol(Protocol):
    """评分器结构协议（与 scorers.BaseScorer 对齐，避免循环依赖）。"""

    dimension: str

    async def score(
        self, case: EvalCase, response: TargetResponse, trace: TraceTree | None
    ) -> ScoreDetail: ...


def new_eval_trace_id() -> str:
    """生成评测用例 trace_id：`tr_eval_<16hex>`。"""
    return f"tr_eval_{uuid.uuid4().hex[:16]}"


class SuiteExecutor:
    """评测套件异步执行编排器。"""

    def __init__(
        self,
        *,
        config: EvalConfig,
        target: BaseTarget,
        scorers: Sequence[ScorerProtocol],
        weights: Mapping[str, float],
        concurrency: int = 3,
        trace_writer: TraceWriter | None = None,
        trace_collector: TraceCollector | None = None,
        case_timeout_s: float | None = None,
        retries: int = 1,
        case_pass_score: float = CASE_PASS_SCORE_DEFAULT,
        progress_callback: Callable[[int, int, CaseResult], None] | None = None,
        trace_id_factory: Callable[[], str] | None = None,
        judge_model: str | None = None,
    ) -> None:
        if not scorers:
            raise ValueError("至少需要一个评分器")
        if concurrency < 1:
            raise ValueError("concurrency 必须 >= 1")
        if retries < 0:
            raise ValueError("retries 不能为负数")
        if case_pass_score < 0 or case_pass_score > 1:
            raise ValueError("case_pass_score 必须在 [0, 1] 内")
        if any(weight < 0 for weight in weights.values()):
            raise ValueError("评分权重不能为负数")
        if sum(weights.values()) <= 0:
            raise ValueError("评分权重之和必须大于 0")
        self._config = config
        self._target = target
        self._scorers = list(scorers)
        self._weights = dict(weights)
        self.concurrency = concurrency
        self._trace_writer = trace_writer
        self._trace_collector = trace_collector
        self._case_timeout_s = (
            case_timeout_s if case_timeout_s is not None else config.timeout_s
        )
        if self._case_timeout_s <= 0:
            raise ValueError("case_timeout_s 必须大于 0")
        self._retries = retries
        self._case_pass_score = case_pass_score
        self._progress_callback = progress_callback
        self._trace_id_factory = trace_id_factory or new_eval_trace_id
        self._judge_model = judge_model

    async def execute_suite(self, suite: EvalSuite) -> list[CaseResult]:
        """并发执行套件全部用例，返回与套件顺序一致的 CaseResult 列表。"""
        semaphore = asyncio.Semaphore(self.concurrency)
        total = len(suite.cases)
        completed = [0]

        async def guarded(case: EvalCase) -> CaseResult:
            async with semaphore:
                result = await self._execute_case(case)
            completed[0] += 1
            if self._progress_callback is not None:
                try:
                    self._progress_callback(completed[0], total, result)
                except Exception as exc:  # noqa: BLE001 - 进度回调不得影响评测主流程
                    logger.warning("进度回调异常（忽略）: %s", exc)
            return result

        return await asyncio.gather(*(guarded(case) for case in suite.cases))

    async def _execute_case(self, case: EvalCase) -> CaseResult:
        trace_id = self._trace_id_factory()
        attempts = self._retries + 1
        response: TargetResponse | None = None
        last_error = ""
        last_failure_tag = "target_error"
        started = time.perf_counter()
        attempts_used = 0

        for _ in range(attempts):
            attempts_used += 1
            try:
                candidate = await asyncio.wait_for(
                    self._target.invoke(case.task, trace_id),
                    timeout=self._case_timeout_s,
                )
                if not is_success_status(candidate.status):
                    last_error = candidate.error or f"目标返回非成功状态: {candidate.status}"
                    last_failure_tag = "target_error"
                    response = None
                    continue
                response = candidate
                break
            except TimeoutError:
                last_error = f"用例执行超时（{self._case_timeout_s}s）"
                last_failure_tag = "timeout"
                response = None
            except TargetTimeoutError as exc:
                last_error = str(exc)
                last_failure_tag = "timeout"
                response = None
            except Exception as exc:  # noqa: BLE001 - 单用例异常必须隔离，不中断套件
                last_error = f"{type(exc).__name__}: {exc}"
                last_failure_tag = "target_error"
                response = None

        retries_used = max(0, attempts_used - 1)
        if response is None:
            return self._failure_result(
                case,
                trace_id=trace_id,
                error=last_error or "目标执行失败",
                failure_tag=last_failure_tag,
                retries_used=retries_used,
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )

        tree = self._collect_trace(response.trace_id or trace_id, trace_id)
        details = await self._score_all(case, response, tree)
        sub_scores = self._build_sub_scores(details)
        total_score = round(sum(item.score * item.weight for item in sub_scores), 6)
        failure_tags: list[str] = []
        for item in sub_scores:
            for tag in item.failure_tags:
                if tag not in failure_tags:
                    failure_tags.append(tag)
        hard_failed = any(tag in HARD_FAILURE_TAGS for tag in failure_tags)
        passed = total_score + 1e-9 >= self._case_pass_score and not hard_failed
        latency_ms = (
            response.latency_ms
            if response.latency_ms > 0
            else round((time.perf_counter() - started) * 1000.0, 3)
        )
        result = CaseResult(
            case_id=case.id,
            case_name=case.name,
            category=case.category.value,
            critical=case.critical,
            task=case.task,
            trace_id=trace_id,
            passed=passed,
            total_score=total_score,
            sub_scores=sub_scores,
            latency_ms=round(latency_ms, 3),
            cost_usd=response.cost_usd,
            tool_calls=list(response.tool_calls),
            final_answer=response.final_answer,
            usage=response.usage,
            error=None,
            failure_tags=failure_tags,
            retries=retries_used,
            trace_found=tree is not None,
        )
        parent_id = self._trace_parent_id(tree)
        self._write_eval_trace(
            result,
            status="ok",
            error=None,
            parent_id=parent_id,
        )
        return result

    def _failure_result(
        self,
        case: EvalCase,
        *,
        trace_id: str,
        error: str,
        failure_tag: str,
        retries_used: int,
        latency_ms: float,
    ) -> CaseResult:
        details = [
            ScoreDetail(
                dimension=scorer.dimension,
                score=0.0,
                passed=False,
                reason=f"目标执行失败: {error}",
                failure_tags=[failure_tag],
            )
            for scorer in self._scorers
        ]
        sub_scores = self._build_sub_scores(details)
        result = CaseResult(
            case_id=case.id,
            case_name=case.name,
            category=case.category.value,
            critical=case.critical,
            task=case.task,
            trace_id=trace_id,
            passed=False,
            total_score=0.0,
            sub_scores=sub_scores,
            latency_ms=round(latency_ms, 3),
            cost_usd=0.0,
            tool_calls=[],
            final_answer="",
            usage=TokenUsage(),
            error=error,
            failure_tags=[failure_tag],
            retries=retries_used,
            trace_found=False,
        )
        self._write_eval_trace(result, status="error", error=error, parent_id=None)
        return result

    async def _score_all(
        self,
        case: EvalCase,
        response: TargetResponse,
        tree: TraceTree | None,
    ) -> list[ScoreDetail]:
        async def score_one(scorer: ScorerProtocol) -> ScoreDetail:
            try:
                detail = await scorer.score(case, response, tree)
                if not isinstance(detail, ScoreDetail):
                    raise TypeError("评分器必须返回 ScoreDetail")
                return detail
            except Exception as exc:  # noqa: BLE001 - 评分器异常降级为 0 分并标记
                return ScoreDetail(
                    dimension=scorer.dimension,
                    score=0.0,
                    passed=False,
                    reason=f"评分器异常: {type(exc).__name__}: {exc}",
                    failure_tags=["scorer_error"],
                )

        return list(await asyncio.gather(*(score_one(scorer) for scorer in self._scorers)))

    def _build_sub_scores(self, details: list[ScoreDetail]) -> list[SubScore]:
        raw_weights = [self._weights.get(detail.dimension, 0.0) for detail in details]
        total_weight = sum(raw_weights)
        if total_weight <= 0:
            effective = [1.0 / len(details)] * len(details)
        else:
            effective = [weight / total_weight for weight in raw_weights]
        return [
            SubScore(
                dimension=detail.dimension,
                score=round(detail.score, 6),
                passed=detail.passed,
                reason=detail.reason,
                metrics=detail.metrics,
                failure_tags=list(detail.failure_tags),
                weight=round(weight, 6),
            )
            for detail, weight in zip(details, effective, strict=True)
        ]

    def _collect_trace(self, primary_trace_id: str, fallback_trace_id: str) -> TraceTree | None:
        if self._trace_collector is None:
            return None
        candidates = [primary_trace_id]
        if fallback_trace_id and fallback_trace_id != primary_trace_id:
            candidates.append(fallback_trace_id)
        for trace_id in candidates:
            try:
                tree = self._trace_collector.load_trace(trace_id)
            except Exception as exc:  # noqa: BLE001 - Trace 读取失败不阻断评分
                logger.warning("读取 Trace 失败（忽略）: %s", exc)
                continue
            if tree is not None:
                return tree
        return None

    def _trace_parent_id(self, tree: TraceTree | None) -> str | None:
        if tree is None or not tree.roots:
            return None
        for root in tree.roots:
            if root.event.kind in {"agent_run", "workflow_run"}:
                return root.event.span_id
        return tree.roots[0].event.span_id

    def _write_eval_trace(
        self,
        result: CaseResult,
        *,
        status: str,
        error: str | None,
        parent_id: str | None,
    ) -> None:
        if self._trace_writer is None:
            return
        try:
            self._trace_writer.record_eval_event(
                trace_id=result.trace_id,
                parent_id=parent_id,
                case_id=result.case_id,
                case_name=result.case_name,
                category=result.category,
                score=result.total_score,
                passed=result.passed,
                dimensions={item.dimension: item.score for item in result.sub_scores},
                failure_tags=list(result.failure_tags),
                latency_ms=result.latency_ms,
                cost_usd=result.cost_usd,
                input_tokens=result.usage.input_tokens,
                output_tokens=result.usage.output_tokens,
                status=status,
                error=error,
                judge_model=self._judge_model,
            )
        except Exception as exc:  # noqa: BLE001 - Trace 落盘失败不影响评测流水线
            logger.warning("写入 L5 eval Trace 失败（忽略）: %s", exc)

