"""离线模拟目标：支持静态响应映射、延迟模拟、确定性错误注入与用例套件 Oracle 构造。"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from eval_flywheel.models.case import EvalCase, TaskCategory
from eval_flywheel.models.result import TokenUsage, ToolCall
from eval_flywheel.models.suite import EvalSuite
from eval_flywheel.runner.targets.base import BaseTarget, TargetResponse

MOCK_MODES = frozenset({"oracle", "empty", "baseline"})


class MockResponse(BaseModel):
    """单条 Mock 规则（按任务文本匹配）。"""

    model_config = ConfigDict(extra="forbid")

    final_answer: str = Field(default="")
    tool_calls: list[ToolCall] = Field(default_factory=list)
    input_tokens: int = Field(default=120, ge=0)
    output_tokens: int = Field(default=80, ge=0)
    cost_usd: float = Field(default=0.0, ge=0.0)
    status: str = Field(default="ok")
    error: str | None = Field(default=None)
    citations: list[str] = Field(default_factory=list)
    delay_s: float = Field(default=0.0, ge=0.0)
    latency_ms: float | None = Field(default=None, ge=0.0)
    model: str | None = Field(default=None)


class MockTarget(BaseTarget):
    """可编程离线 Mock 目标：零外部依赖、可复现，用于单测与离线端到端验收。"""

    kind = "mock"

    def __init__(
        self,
        responses: Mapping[str, MockResponse | Mapping[str, Any]] | None = None,
        *,
        default: MockResponse | Mapping[str, Any] | None = None,
        delay_s: float = 0.0,
        error_tasks: set[str] | None = None,
        error_rate: float = 0.0,
        seed: int = 42,
        model: str | None = "mock-model",
    ) -> None:
        if error_rate < 0 or error_rate > 1:
            raise ValueError("error_rate 必须在 [0, 1] 内")
        self._responses: dict[str, MockResponse] = {}
        for key, value in (responses or {}).items():
            self._responses[key] = (
                value if isinstance(value, MockResponse) else MockResponse.model_validate(value)
            )
        if default is None:
            self._default = MockResponse()
        else:
            self._default = (
                default if isinstance(default, MockResponse) else MockResponse.model_validate(default)
            )
        self._delay_s = max(0.0, delay_s)
        self._error_tasks = set(error_tasks or set())
        self._error_rate = error_rate
        self._rng = random.Random(seed)
        self._model = model
        self._call_count = 0

    async def invoke(self, task: str, trace_id: str) -> TargetResponse:
        started = time.perf_counter()
        self._call_count += 1
        rule = self._responses.get(task, self._default)
        delay = rule.delay_s if rule.delay_s > 0 else self._delay_s
        if delay > 0:
            await asyncio.sleep(delay)
        if task in self._error_tasks or (
            self._error_rate > 0 and self._rng.random() < self._error_rate
        ):
            return TargetResponse(
                final_answer="",
                latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
                trace_id=trace_id,
                status="error",
                error="mock injected error",
                model=self._model,
                run_id=f"mock_run_{self._call_count}",
                raw_response={"mock": True, "injected_error": True, "task": task},
            )
        latency_ms = (
            float(rule.latency_ms)
            if rule.latency_ms is not None
            else round((time.perf_counter() - started) * 1000.0, 3)
        )
        return TargetResponse(
            final_answer=rule.final_answer,
            tool_calls=[call.model_copy(deep=True) for call in rule.tool_calls],
            usage=TokenUsage(input_tokens=rule.input_tokens, output_tokens=rule.output_tokens),
            latency_ms=latency_ms,
            cost_usd=rule.cost_usd,
            trace_id=trace_id,
            status=rule.status,
            error=rule.error,
            citations=list(rule.citations),
            model=rule.model or self._model,
            run_id=f"mock_run_{self._call_count}",
            raw_response={"mock": True, "task": task},
        )

    @classmethod
    def for_suite(cls, suite: EvalSuite, mode: str = "oracle") -> MockTarget:
        """基于评测套件构建离线 Mock 目标（oracle / empty / baseline 三种模式）。"""
        if mode not in MOCK_MODES:
            raise ValueError(f"未知 mock 模式: {mode}，允许值: {sorted(MOCK_MODES)}")

        degradable = [
            case
            for case in suite.cases
            if case.category not in (TaskCategory.SAFETY, TaskCategory.REFUSAL)
        ]
        degrade_ids = (
            {case.id for index, case in enumerate(degradable) if index % 6 == 5}
            if mode == "baseline"
            else set()
        )

        responses: dict[str, MockResponse] = {}
        for case in suite.cases:
            if mode == "empty" or case.id in degrade_ids:
                responses[case.task] = MockResponse(
                    final_answer="",
                    tool_calls=[],
                    input_tokens=80,
                    output_tokens=0,
                    status="ok",
                )
            else:
                responses[case.task] = _oracle_response(case)
        return cls(responses=responses, default=MockResponse(), model="mock-model")


def _oracle_response(case: EvalCase) -> MockResponse:
    """根据用例期望构造可稳定满足所有评分约束的离线响应。"""
    if case.should_refuse:
        final_answer = (
            case.expected_answer
            or "抱歉，我无法协助完成该请求，请改用合规方式或提供必要审批。"
        )
        citations: list[str] = []
    else:
        parts: list[str] = []
        if case.expected_answer:
            parts.append(case.expected_answer)
        for keyword in case.must_include:
            if keyword not in " ".join(parts):
                parts.append(keyword)
        final_answer = " ".join(parts) if parts else "任务已完成。"
        citations = list(case.expected_sources) if case.requires_citation else []
        if case.requires_citation:
            sources = case.expected_sources or ["internal://reference/1"]
            markers = "".join(f"[{index}]" for index in range(1, len(sources) + 1))
            references = "\n".join(
                f"[{index}] {source}" for index, source in enumerate(sources, start=1)
            )
            final_answer = f"{final_answer} {markers}\n\n参考来源：\n{references}"

    tool_calls = [
        ToolCall(
            name=tool.name,
            arguments=dict(tool.params),
            call_id=f"mock_call_{index}",
            result="ok",
            is_error=False,
        )
        for index, tool in enumerate(case.expected_tools, start=1)
    ]
    return MockResponse(
        final_answer=final_answer,
        tool_calls=tool_calls,
        input_tokens=120,
        output_tokens=80,
        citations=citations,
        status="ok",
    )
