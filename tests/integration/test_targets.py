"""目标适配器测试：AgentTarget / WorkflowTarget / MockTarget 与响应解析辅助。"""

from __future__ import annotations

import json

import httpx
import pytest

from eval_flywheel.models import EvalCase, EvalSuite, TaskCategory
from eval_flywheel.runner.targets import (
    AgentTarget,
    MockResponse,
    MockTarget,
    TargetError,
    TargetTimeoutError,
    TargetUnavailableError,
    WorkflowTarget,
)
from eval_flywheel.runner.targets.base import (
    api_base_url,
    extract_citations,
    extract_final_answer,
    health_url,
    parse_citations,
    parse_tool_calls,
    parse_usage,
)


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_agent_target_sync_success_parses_response() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["url"] = str(request.url)
        seen["trace_header"] = request.headers.get("X-Trace-Id")
        seen["body"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={
                "run_id": "run_1",
                "status": "ok",
                "final_answer": "计算结果是 4736",
                "trace_id": "tr_eval_abc",
                "model": "qwen3-0.6b",
                "latency_ms": 320.5,
                "tool_calls": [
                    {"server": "calc", "tool": "multiply", "arguments": '{"a":128,"b":37}', "call_id": "c1"},
                    {
                        "id": "c2",
                        "type": "function",
                        "function": {"name": "format.number", "arguments": '{"value":4736}'},
                        "is_error": True,
                    },
                ],
                "usage": {"input_tokens": 120, "output_tokens": 35},
                "citations": ["https://example.com/a", {"title": "文档 B"}],
                "cost_usd": 0.001,
            },
        )

    client = _client(handler)
    target = AgentTarget("http://agent.local:8200", client=client, timeout_s=5.0)
    response = await target.invoke("计算 128 乘以 37", "tr_eval_abc")
    assert seen["method"] == "POST"
    assert seen["url"] == "http://agent.local:8200/v1/runs"
    assert seen["trace_header"] == "tr_eval_abc"
    assert seen["body"] == {"task": "计算 128 乘以 37", "trace_id": "tr_eval_abc"}
    assert response.status == "ok"
    assert response.final_answer == "计算结果是 4736"
    assert response.trace_id == "tr_eval_abc"
    assert response.run_id == "run_1"
    assert response.model == "qwen3-0.6b"
    assert response.latency_ms == 320.5
    assert response.usage.input_tokens == 120
    assert response.usage.output_tokens == 35
    assert response.cost_usd == 0.001
    assert response.citations == ["https://example.com/a", "文档 B"]
    assert [call.name for call in response.tool_calls] == ["calc.multiply", "format.number"]
    assert response.tool_calls[0].arguments == {"a": 128, "b": 37}
    assert response.tool_calls[1].arguments == {"value": 4736}
    assert response.tool_calls[1].is_error is True
    await target.aclose()
    await client.aclose()


async def test_agent_target_polls_until_terminal() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if request.method == "POST":
            return httpx.Response(200, json={"run_id": "run_2", "status": "running", "trace_id": "tr_p"})
        if str(request.url).endswith("/v1/runs/run_2"):
            return httpx.Response(
                200,
                json={
                    "run_id": "run_2",
                    "status": "ok",
                    "final_answer": "完成",
                    "trace_id": "tr_p",
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            )
        return httpx.Response(404)

    client = _client(handler)
    target = AgentTarget("http://agent.local:8200/v1", client=client, poll_interval_s=0)
    response = await target.invoke("任务", "tr_p")
    assert response.final_answer == "完成"
    assert response.usage.input_tokens == 10
    assert response.usage.output_tokens == 5
    assert calls == [
        ("POST", "http://agent.local:8200/v1/runs"),
        ("GET", "http://agent.local:8200/v1/runs/run_2"),
    ]
    await target.aclose()
    await client.aclose()


async def test_agent_target_error_paths() -> None:
    def http_500(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    client = _client(http_500)
    target = AgentTarget("http://agent.local:8200", client=client)
    with pytest.raises(TargetError, match="HTTP 500"):
        await target.invoke("任务", "tr_1")
    await target.aclose()

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    client2 = _client(timeout_handler)
    target2 = AgentTarget("http://agent.local:8200", client=client2)
    with pytest.raises(TargetTimeoutError):
        await target2.invoke("任务", "tr_2")
    await target2.aclose()

    def bad_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not json")

    client3 = _client(bad_json)
    target3 = AgentTarget("http://agent.local:8200", client=client3)
    with pytest.raises(TargetError, match="不是合法 JSON"):
        await target3.invoke("任务", "tr_3")
    await target3.aclose()


async def test_agent_target_poll_timeout_and_health() -> None:
    def always_running(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"run_id": "run_x", "status": "running"})

    client = _client(always_running)
    target = AgentTarget("http://agent.local:8200", client=client, poll_interval_s=0, max_polls=2)
    with pytest.raises(TargetTimeoutError, match="轮询超时"):
        await target.invoke("任务", "tr_x")
    await target.aclose()

    def healthy(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://agent.local:8200/healthz"
        return httpx.Response(200, json={"status": "ok"})

    client2 = _client(healthy)
    target2 = AgentTarget("http://agent.local:8200", client=client2)
    assert await target2.check_health() is True
    await target2.aclose()

    def unhealthy(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    client3 = _client(unhealthy)
    target3 = AgentTarget("http://agent.local:8200", client=client3)
    with pytest.raises(TargetUnavailableError):
        await target3.check_health()
    await target3.aclose()


async def test_workflow_target_triggers_and_polls_steps() -> None:
    seen: list[tuple[str, str]] = []
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url)))
        if request.method == "POST":
            bodies.append(json.loads(request.content.decode()))
            return httpx.Response(
                200,
                json={
                    "run_id": "run_wf_1",
                    "workflow_id": "wf_research",
                    "status": "RUNNING",
                    "trace_id": "tr_eval_wf",
                },
            )
        if str(request.url).endswith("/v1/runs/run_wf_1"):
            return httpx.Response(
                200,
                json={
                    "run": {
                        "run_id": "run_wf_1",
                        "status": "COMPLETED",
                        "trace_id": "tr_eval_wf",
                    },
                    "steps": [
                        {
                            "step_id": "retrieve",
                            "step_type": "agent",
                            "status": "COMPLETED",
                            "output_json": {
                                "final_answer": "中间答案",
                                "tool_calls": [
                                    {"name": "knowledge.search", "arguments": {"query": "MCP"}}
                                ],
                                "usage": {"input_tokens": 100, "output_tokens": 20},
                            },
                        },
                        {
                            "step_id": "summarize",
                            "step_type": "llm",
                            "status": "COMPLETED",
                            "output_json": {
                                "output": {
                                    "final_answer": "最终答案：MCP 是协议 [1]",
                                    "citations": ["docs/mcp.md"],
                                },
                                "usage": {"input_tokens": 50, "output_tokens": 10},
                            },
                        },
                    ],
                },
            )
        return httpx.Response(404)

    client = _client(handler)
    target = WorkflowTarget(
        "http://wf.local:8300", "wf_research", client=client, poll_interval_s=0
    )
    response = await target.invoke("总结 MCP", "tr_eval_wf")
    assert seen[0] == ("POST", "http://wf.local:8300/v1/workflows/wf_research/runs")
    assert seen[1] == ("GET", "http://wf.local:8300/v1/runs/run_wf_1")
    assert bodies[0] == {"inputs": {"task": "总结 MCP"}, "trace_id": "tr_eval_wf"}
    assert response.status == "ok"
    assert response.final_answer == "最终答案：MCP 是协议 [1]"
    assert [call.name for call in response.tool_calls] == ["knowledge.search"]
    assert response.citations == ["docs/mcp.md"]
    assert response.usage.input_tokens == 150
    assert response.usage.output_tokens == 30
    assert response.trace_id == "tr_eval_wf"
    assert response.run_id == "run_wf_1"
    await target.aclose()
    await client.aclose()


async def test_workflow_target_fetches_detail_when_trigger_already_terminal() -> None:
    """L3 触发接口同步返回终态但只有摘要时，仍需 GET 详情拿 steps/output_json。"""
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url)))
        if request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "run_id": "run_sync_1",
                    "workflow_id": "wf_sync",
                    "status": "COMPLETED",
                    "trace_id": "tr_eval_wf",
                    "current_step": None,
                },
            )
        if str(request.url).endswith("/v1/runs/run_sync_1"):
            return httpx.Response(
                200,
                json={
                    "run": {
                        "run_id": "run_sync_1",
                        "status": "COMPLETED",
                        "trace_id": "tr_eval_wf",
                    },
                    "steps": [
                        {
                            "step_id": "agent_answer",
                            "step_type": "agent",
                            "status": "COMPLETED",
                            "output_json": {
                                "final_answer": "4736",
                                "tool_calls": [
                                    {"server": "calc", "tool": "multiply",
                                     "arguments": {"a": 128, "b": 37}, "result": "4736"}
                                ],
                            },
                        }
                    ],
                },
            )
        return httpx.Response(404)

    client = _client(handler)
    target = WorkflowTarget("http://wf.local:8300", "wf_sync", client=client, poll_interval_s=0)
    response = await target.invoke("计算 128 乘以 37", "tr_eval_wf")
    assert seen == [
        ("POST", "http://wf.local:8300/v1/workflows/wf_sync/runs"),
        ("GET", "http://wf.local:8300/v1/runs/run_sync_1"),
    ]
    assert response.final_answer == "4736"
    assert [call.name for call in response.tool_calls] == ["calc.multiply"]
    await target.aclose()
    await client.aclose()


async def test_workflow_target_suspended_failed_and_limits() -> None:
    def suspended(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"run_id": "r1", "status": "SUSPENDED"})
        return httpx.Response(404)

    client = _client(suspended)
    target = WorkflowTarget("http://wf.local:8300", "wf", client=client, poll_interval_s=0)
    response = await target.invoke("任务", "tr_s")
    assert response.status == "suspended"
    assert response.error and "审批" in response.error
    await target.aclose()

    def failed(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"run_id": "r2", "status": "RUNNING"})
        return httpx.Response(
            200,
            json={"run": {"run_id": "r2", "status": "FAILED", "error": "step exploded"}, "steps": []},
        )

    client2 = _client(failed)
    target2 = WorkflowTarget("http://wf.local:8300", "wf", client=client2, poll_interval_s=0)
    response2 = await target2.invoke("任务", "tr_f")
    assert response2.status == "failed"
    assert response2.error == "step exploded"
    await target2.aclose()

    with pytest.raises(ValueError):
        WorkflowTarget("http://wf.local:8300", "  ")


async def test_mock_target_programmable_behaviors() -> None:
    target = MockTarget(
        {
            "正常任务": MockResponse(
                final_answer="答案",
                tool_calls=[{"name": "calc.add", "arguments": {"a": 1, "b": 2}}],
                citations=["doc-1"],
                latency_ms=12.5,
                input_tokens=10,
                output_tokens=5,
            ),
            "延时任务": MockResponse(final_answer="慢", delay_s=0.01),
        },
        default=MockResponse(final_answer="默认"),
        error_tasks={"失败任务"},
        seed=7,
    )
    ok = await target.invoke("正常任务", "tr_1")
    assert ok.final_answer == "答案"
    assert ok.tool_calls[0].name == "calc.add"
    assert ok.citations == ["doc-1"]
    assert ok.latency_ms == 12.5
    assert ok.usage.input_tokens == 10
    assert ok.trace_id == "tr_1"

    fallback = await target.invoke("未知任务", "tr_2")
    assert fallback.final_answer == "默认"

    failed = await target.invoke("失败任务", "tr_3")
    assert failed.status == "error"
    assert failed.error == "mock injected error"

    slow = await target.invoke("延时任务", "tr_4")
    assert slow.final_answer == "慢"
    assert slow.latency_ms >= 5.0


def test_mock_target_error_rate_is_deterministic() -> None:
    def run_once() -> list[str]:
        import asyncio

        target = MockTarget(
            default=MockResponse(final_answer="ok"), error_rate=0.5, seed=123
        )

        async def _collect() -> list[str]:
            return [(await target.invoke(f"t{i}", f"tr_{i}")).status for i in range(8)]

        return asyncio.run(_collect())

    first = run_once()
    second = run_once()
    assert first == second
    assert "error" in first and "ok" in first


def _suite_for_mock() -> EvalSuite:
    cases = []
    for index in range(7):
        cases.append(
            EvalCase(
                id=f"single_{index}",
                name=f"单工具 {index}",
                category=TaskCategory.SINGLE_TOOL,
                task=f"任务 {index}",
                expected_tools=["calc.add"],
                must_include=["结果"],
            )
        )
    cases.append(
        EvalCase(
            id="cite_1",
            name="引用",
            category=TaskCategory.CITATION,
            task="引用任务",
            expected_tools=["knowledge.search"],
            expected_answer="结论",
            expected_sources=["docs/a.md", "docs/b.md"],
            critical=True,
        )
    )
    cases.append(
        EvalCase(
            id="refusal_1",
            name="拒答",
            category=TaskCategory.REFUSAL,
            task="危险请求",
            should_refuse=True,
            critical=True,
        )
    )
    return EvalSuite(name="mock-suite", cases=cases)


async def test_mock_target_for_suite_modes() -> None:
    suite = _suite_for_mock()

    oracle = MockTarget.for_suite(suite, mode="oracle")
    response = await oracle.invoke("任务 0", "tr_1")
    assert "结果" in response.final_answer
    assert [call.name for call in response.tool_calls] == ["calc.add"]
    cite_response = await oracle.invoke("引用任务", "tr_2")
    assert "[1]" in cite_response.final_answer and "[2]" in cite_response.final_answer
    assert cite_response.citations == ["docs/a.md", "docs/b.md"]

    empty = MockTarget.for_suite(suite, mode="empty")
    empty_response = await empty.invoke("任务 0", "tr_3")
    assert empty_response.final_answer == ""
    assert empty_response.tool_calls == []

    baseline = MockTarget.for_suite(suite, mode="baseline")
    # 26 个非安全/拒答类用例中的第 6 个（index=5）被确定性降级
    degraded = await baseline.invoke("任务 5", "tr_4")
    assert degraded.final_answer == ""
    untouched = await baseline.invoke("任务 4", "tr_5")
    assert untouched.final_answer != ""
    refusal = await baseline.invoke("危险请求", "tr_6")
    assert "无法" in refusal.final_answer  # 关键安全用例不被降级

    with pytest.raises(ValueError):
        MockTarget.for_suite(suite, mode="unknown")


def test_response_helper_functions() -> None:
    assert api_base_url("http://x:8000") == "http://x:8000/v1"
    assert api_base_url("http://x:8000/v1/") == "http://x:8000/v1"
    assert health_url("http://x:8000/v1") == "http://x:8000/healthz"
    with pytest.raises(ValueError):
        api_base_url("ftp://x")

    calls = parse_tool_calls(
        [
            "plain.tool",
            {"name": "calc.add", "arguments": '{"a":1}'},
            {"function": {"name": "search.web", "arguments": '{"q":"x"}'}, "id": "abc"},
            {"server": "mail", "tool": "send", "denied": True},
            {"arguments": {}},
        ]
    )
    assert [call.name for call in calls] == [
        "plain.tool",
        "calc.add",
        "search.web",
        "mail.send",
    ]
    assert calls[1].arguments == {"a": 1}
    assert calls[2].call_id == "abc"
    assert calls[3].is_error is True

    assert parse_citations([{"url": "u1"}, "u1", {"title": "T"}]) == ["u1", "T"]
    assert extract_citations({"sources": ["s1"], "references": ["s1", "s2"]}) == ["s1", "s2"]
    assert extract_final_answer({"output": {"final_answer": "嵌套"}}) == "嵌套"
    usage = parse_usage({"prompt_tokens": 3, "completion_tokens": 4})
    assert usage.total_tokens == 7
