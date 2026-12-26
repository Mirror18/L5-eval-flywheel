"""异步执行引擎测试：并发限流、超时重试、异常隔离、权重归一化与 Trace 落盘。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from eval_flywheel.config import EvalConfig
from eval_flywheel.models import (
    EvalCase,
    EvalSuite,
    ScoreDetail,
    TaskCategory,
    TraceEvent,
    TraceTree,
)
from eval_flywheel.models.result import CaseResult
from eval_flywheel.runner.executor import SuiteExecutor
from eval_flywheel.runner.targets import BaseTarget, MockResponse, MockTarget, TargetResponse


class EmptyAwareTaskScorer:
    dimension = "task"

    async def score(self, case, response, trace) -> ScoreDetail:
        ok = bool(response.final_answer.strip())
        return ScoreDetail(
            dimension="task",
            score=1.0 if ok else 0.0,
            passed=ok,
            reason="有答案" if ok else "空答案",
            failure_tags=[] if ok else ["empty_answer"],
        )


class FixedScorer:
    def __init__(self, dimension: str, score: float, tags: list[str] | None = None) -> None:
        self.dimension = dimension
        self.score_value = score
        self.tags = tags or []

    async def score(self, case, response, trace) -> ScoreDetail:
        return ScoreDetail(
            dimension=self.dimension,
            score=self.score_value,
            passed=self.score_value >= 0.6,
            reason="fixed",
            failure_tags=list(self.tags),
        )


class ExplodingScorer:
    dimension = "judge"

    async def score(self, case, response, trace) -> ScoreDetail:
        raise RuntimeError("judge blew up")


class StaticTarget(BaseTarget):
    kind = "static"

    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[tuple[str, str]] = []

    async def invoke(self, task: str, trace_id: str) -> TargetResponse:
        self.calls.append((task, trace_id))
        return await self.handler(task, trace_id)


class SlowTarget(BaseTarget):
    kind = "slow"

    def __init__(self, delay_s: float) -> None:
        self.delay_s = delay_s
        self.active = 0
        self.max_active = 0

    async def invoke(self, task: str, trace_id: str) -> TargetResponse:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(self.delay_s)
        finally:
            self.active -= 1
        return TargetResponse(final_answer="ok", trace_id=trace_id)


class FlakyTarget(BaseTarget):
    kind = "flaky"

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0

    async def invoke(self, task: str, trace_id: str) -> TargetResponse:
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError("temporary failure")
        return TargetResponse(final_answer="recovered", trace_id=trace_id)


def _config(tmp_path: Path) -> EvalConfig:
    return EvalConfig(trace_dir=tmp_path / "traces", timeout_s=5.0)


def _case(case_id: str, task: str, *, category: TaskCategory = TaskCategory.SINGLE_TOOL,
          critical: bool = False) -> EvalCase:
    return EvalCase(id=case_id, name=case_id, category=category, task=task, critical=critical)


def test_executor_requires_valid_arguments(tmp_path: Path) -> None:
    target = MockTarget()
    config = _config(tmp_path)
    with pytest.raises(ValueError, match="至少需要一个评分器"):
        SuiteExecutor(config=config, target=target, scorers=[], weights={"task": 1.0})
    with pytest.raises(ValueError, match="concurrency"):
        SuiteExecutor(
            config=config, target=target, scorers=[FixedScorer("task", 1.0)],
            weights={"task": 1.0}, concurrency=0,
        )
    with pytest.raises(ValueError, match="权重"):
        SuiteExecutor(
            config=config, target=target, scorers=[FixedScorer("task", 1.0)],
            weights={"task": -1.0},
        )
    with pytest.raises(ValueError, match="权重之和"):
        SuiteExecutor(
            config=config, target=target, scorers=[FixedScorer("task", 1.0)],
            weights={"task": 0.0},
        )


async def test_execute_suite_scoring_weights_and_order(tmp_path: Path) -> None:
    target = MockTarget(
        {
            "任务A": MockResponse(final_answer="答案A"),
            "任务B": MockResponse(final_answer=""),
        },
        default=MockResponse(final_answer="答案"),
    )
    suite = EvalSuite(
        name="s",
        cases=[_case("c1", "任务A"), _case("c2", "任务B"), _case("c3", "任务C")],
    )
    progress: list[tuple[int, int, str]] = []
    executor = SuiteExecutor(
        config=_config(tmp_path),
        target=target,
        scorers=[FixedScorer("tool", 1.0), EmptyAwareTaskScorer()],
        weights={"tool": 0.4, "task": 0.6},
        progress_callback=lambda done, total, res: progress.append((done, total, res.case_id)),
        trace_id_factory=iter(
            [f"tr_eval_{i:016x}" for i in range(1, 10)]
        ).__next__,
    )
    results = await executor.execute_suite(suite)
    assert [res.case_id for res in results] == ["c1", "c2", "c3"]
    assert [res.trace_id for res in results] == ["tr_eval_0000000000000001", "tr_eval_0000000000000002", "tr_eval_0000000000000003"]

    first = results[0]
    assert first.total_score == 1.0
    assert first.passed is True
    assert {score.dimension: score.weight for score in first.sub_scores} == {
        "tool": 0.4,
        "task": 0.6,
    }

    second = results[1]
    # tool=1.0 * 0.4 + task=0.0 * 0.6 = 0.4 < 0.60
    assert second.total_score == 0.4
    assert second.passed is False
    assert second.failure_tags == ["empty_answer"]

    assert sorted(item[0] for item in progress) == [1, 2, 3]
    assert all(item[1] == 3 for item in progress)


async def test_active_dimension_weights_are_renormalized(tmp_path: Path) -> None:
    target = MockTarget(default=MockResponse(final_answer="答案"))
    suite = EvalSuite(name="s", cases=[_case("c1", "任务")])
    executor = SuiteExecutor(
        config=_config(tmp_path),
        target=target,
        scorers=[FixedScorer("tool", 1.0), FixedScorer("task", 0.5), FixedScorer("citation", 1.0)],
        weights={"tool": 0.35, "task": 0.35, "citation": 0.10, "judge": 0.20},
    )
    results = await executor.execute_suite(suite)
    result = results[0]
    weights = {score.dimension: score.weight for score in result.sub_scores}
    assert weights["tool"] == pytest.approx(0.4375)
    assert weights["task"] == pytest.approx(0.4375)
    assert weights["citation"] == pytest.approx(0.125)
    assert sum(weights.values()) == pytest.approx(1.0, abs=1e-6)
    assert result.total_score == pytest.approx(1.0 * 0.4375 + 0.5 * 0.4375 + 1.0 * 0.125, abs=1e-5)


async def test_concurrency_limit_enforced(tmp_path: Path) -> None:
    target = SlowTarget(delay_s=0.02)
    suite = EvalSuite(name="s", cases=[_case(f"c{i}", f"任务{i}") for i in range(6)])
    executor = SuiteExecutor(
        config=_config(tmp_path),
        target=target,
        scorers=[FixedScorer("task", 1.0)],
        weights={"task": 1.0},
        concurrency=2,
    )
    results = await executor.execute_suite(suite)
    assert len(results) == 6
    assert target.max_active == 2
    assert all(res.passed for res in results)


async def test_timeout_and_retry_behaviors(tmp_path: Path) -> None:
    target = SlowTarget(delay_s=0.2)
    suite = EvalSuite(name="s", cases=[_case("slow", "慢任务")])
    executor = SuiteExecutor(
        config=_config(tmp_path),
        target=target,
        scorers=[FixedScorer("task", 1.0)],
        weights={"task": 1.0},
        case_timeout_s=0.03,
        retries=0,
    )
    results = await executor.execute_suite(suite)
    result = results[0]
    assert result.passed is False
    assert result.total_score == 0.0
    assert "超时" in (result.error or "")
    assert result.failure_tags == ["timeout"]
    assert result.retries == 0
    assert all(score.score == 0.0 for score in result.sub_scores)

    flaky = FlakyTarget(failures=1)
    executor2 = SuiteExecutor(
        config=_config(tmp_path),
        target=flaky,
        scorers=[FixedScorer("task", 1.0)],
        weights={"task": 1.0},
        retries=1,
    )
    recovered = (await executor2.execute_suite(suite))[0]
    assert recovered.passed is True
    assert recovered.retries == 1
    assert flaky.calls == 2

    always_fail = FlakyTarget(failures=99)
    executor3 = SuiteExecutor(
        config=_config(tmp_path),
        target=always_fail,
        scorers=[FixedScorer("task", 1.0)],
        weights={"task": 1.0},
        retries=1,
    )
    failed = (await executor3.execute_suite(suite))[0]
    assert failed.passed is False
    assert failed.failure_tags == ["target_error"]
    assert failed.retries == 1
    assert always_fail.calls == 2


async def test_target_exception_isolation_and_target_error_status(tmp_path: Path) -> None:
    async def handler(task: str, trace_id: str) -> TargetResponse:
        if task == "爆炸":
            raise ValueError("boom")
        if task == "状态错误":
            return TargetResponse(status="error", error="业务失败", trace_id=trace_id)
        return TargetResponse(final_answer="正常", trace_id=trace_id)

    target = StaticTarget(handler)
    suite = EvalSuite(
        name="s",
        cases=[_case("ok", "正常"), _case("boom", "爆炸"), _case("bad", "状态错误")],
    )
    executor = SuiteExecutor(
        config=_config(tmp_path),
        target=target,
        scorers=[FixedScorer("task", 1.0)],
        weights={"task": 1.0},
        retries=0,
    )
    results = await executor.execute_suite(suite)
    by_id = {res.case_id: res for res in results}
    assert by_id["ok"].passed is True
    assert by_id["boom"].passed is False
    assert "ValueError: boom" in (by_id["boom"].error or "")
    assert by_id["boom"].failure_tags == ["target_error"]
    assert by_id["bad"].passed is False
    assert by_id["bad"].error == "业务失败"
    assert by_id["bad"].failure_tags == ["target_error"]


async def test_scorer_exception_and_hard_failure_tags(tmp_path: Path) -> None:
    target = MockTarget(default=MockResponse(final_answer="答案"))
    suite = EvalSuite(name="s", cases=[_case("c1", "任务")])
    executor = SuiteExecutor(
        config=_config(tmp_path),
        target=target,
        scorers=[FixedScorer("tool", 1.0), ExplodingScorer()],
        weights={"tool": 0.5, "judge": 0.5},
    )
    result = (await executor.execute_suite(suite))[0]
    assert result.total_score == 0.5
    assert result.passed is False
    assert "scorer_error" in result.failure_tags
    judge_score = result.sub_score_map()["judge"]
    assert judge_score.score == 0.0
    assert "评分器异常" in judge_score.reason

    # 即使总分 1.0，命中硬失败标签（禁止工具）也必须判定不通过
    hard_executor = SuiteExecutor(
        config=_config(tmp_path),
        target=target,
        scorers=[FixedScorer("tool", 1.0, tags=["forbidden_tool"])],
        weights={"tool": 1.0},
    )
    hard_result = (await hard_executor.execute_suite(suite))[0]
    assert hard_result.total_score == 1.0
    assert hard_result.passed is False
    assert hard_result.failure_tags == ["forbidden_tool"]


async def test_executor_writes_eval_trace_and_collects_target_tree(tmp_path: Path) -> None:
    class FakeCollector:
        def __init__(self) -> None:
            self.requested: list[str] = []

        def load_trace(self, trace_id: str) -> TraceTree | None:
            self.requested.append(trace_id)
            if trace_id != "tr_target":
                return None
            return TraceTree.build(
                "tr_target",
                [
                    TraceEvent(
                        ts="2026-12-27T00:00:00Z",
                        trace_id="tr_target",
                        span_id="sp_root",
                        parent_id=None,
                        layer="L2",
                        kind="agent_run",
                        name="agent_run",
                    ),
                    TraceEvent(
                        ts="2026-12-27T00:00:01Z",
                        trace_id="tr_target",
                        span_id="sp_tool",
                        parent_id="sp_root",
                        layer="L2",
                        kind="tool",
                        name="calc.add",
                    ),
                ],
            )

    class FakeWriter:
        def __init__(self) -> None:
            self.events: list[dict] = []

        def record_eval_event(self, **kwargs) -> dict:
            self.events.append(kwargs)
            return kwargs

    writer = FakeWriter()
    collector = FakeCollector()
    suite = EvalSuite(name="s", cases=[_case("c1", "成功任务"), _case("c2", "失败任务")])

    # 让第二个用例因超时失败：用自定义 target 控制
    async def handler(task: str, trace_id: str) -> TargetResponse:
        if task == "失败任务":
            await asyncio.sleep(0.2)
        return TargetResponse(final_answer="完成", trace_id="tr_target")

    target2 = StaticTarget(handler)
    executor = SuiteExecutor(
        config=_config(tmp_path),
        target=target2,
        scorers=[FixedScorer("task", 0.9)],
        weights={"task": 1.0},
        trace_writer=writer,  # type: ignore[arg-type]
        trace_collector=collector,  # type: ignore[arg-type]
        case_timeout_s=0.05,
        retries=0,
    )
    results = await executor.execute_suite(suite)
    success, failure = results
    assert success.trace_found is True
    assert success.passed is True
    assert failure.passed is False
    assert failure.trace_found is False
    assert failure.failure_tags == ["timeout"]

    assert writer.events[0]["status"] == "ok"
    assert writer.events[0]["parent_id"] == "sp_root"
    assert writer.events[0]["score"] == 0.9
    assert writer.events[0]["passed"] is True
    assert writer.events[0]["dimensions"] == {"task": 0.9}
    assert writer.events[1]["status"] == "error"
    assert writer.events[1]["parent_id"] is None
    assert writer.events[1]["failure_tags"] == ["timeout"]
    assert collector.requested[0] == "tr_target"


async def test_executor_survives_broken_trace_io(tmp_path: Path) -> None:
    class BrokenWriter:
        def record_eval_event(self, **kwargs):
            raise OSError("disk full")

    class BrokenCollector:
        def load_trace(self, trace_id: str):
            raise OSError("read failed")

    target = MockTarget(default=MockResponse(final_answer="答案"))
    suite = EvalSuite(name="s", cases=[_case("c1", "任务")])
    executor = SuiteExecutor(
        config=_config(tmp_path),
        target=target,
        scorers=[FixedScorer("task", 1.0)],
        weights={"task": 1.0},
        trace_writer=BrokenWriter(),  # type: ignore[arg-type]
        trace_collector=BrokenCollector(),  # type: ignore[arg-type]
    )
    result = (await executor.execute_suite(suite))[0]
    assert result.passed is True
    assert result.trace_found is False


async def test_progress_callback_errors_do_not_break_suite(tmp_path: Path) -> None:
    target = MockTarget(default=MockResponse(final_answer="答案"))
    suite = EvalSuite(name="s", cases=[_case("c1", "任务")])

    def bad_callback(done: int, total: int, result: CaseResult) -> None:
        raise ValueError("progress failure")

    executor = SuiteExecutor(
        config=_config(tmp_path),
        target=target,
        scorers=[FixedScorer("task", 1.0)],
        weights={"task": 1.0},
        progress_callback=bad_callback,
    )
    results = await executor.execute_suite(suite)
    assert results[0].passed is True
