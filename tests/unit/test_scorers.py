"""评分器测试：工具/参数、任务/拒答、引用、LLM-as-a-judge（MockTransport 离线）。"""

from __future__ import annotations

import json

import httpx
import pytest
from pydantic import ValidationError

from eval_flywheel.models import (
    EvalCase,
    ExpectedToolCall,
    MatchMode,
    ParameterRule,
    TaskCategory,
    TokenUsage,
    ToolCall,
    TraceEvent,
    TraceTree,
)
from eval_flywheel.runner.targets.base import TargetResponse
from eval_flywheel.scorers import (
    CitationScorer,
    LLMJudgeScorer,
    TaskScorer,
    ToolScorer,
    parse_judge_content,
)
from eval_flywheel.scorers.llm_judge import chat_completions_url


def _case(**kwargs) -> EvalCase:
    base = {
        "id": "c1",
        "name": "用例",
        "task": "任务",
    }
    base.update(kwargs)
    return EvalCase.from_mapping(base)


def _response(answer: str = "", calls: list[ToolCall] | None = None,
              citations: list[str] | None = None) -> TargetResponse:
    return TargetResponse(
        final_answer=answer,
        tool_calls=calls or [],
        citations=citations or [],
        trace_id="tr_eval_1",
        usage=TokenUsage(input_tokens=10, output_tokens=5),
    )


# --------------------------------------------------------------------- ToolScorer


async def test_tool_scorer_perfect_and_no_tools() -> None:
    scorer = ToolScorer()
    case = _case(
        expected_tools=[
            {"name": "calc.add", "params": {"a": 1, "b": 2}},
            {"name": "format.number", "params": {"value": 3}},
        ]
    )
    response = _response(
        "3",
        [
            ToolCall(name="calc.add", arguments={"a": 1, "b": 2}),
            ToolCall(name="format.number", arguments={"value": 3, "extra": "ignored"}),
        ],
    )
    detail = await scorer.score(case, response, None)
    assert detail.score == 1.0
    assert detail.passed is True
    assert detail.failure_tags == []
    assert detail.metrics["f1"] == 1.0
    assert detail.metrics["param_accuracy"] == 1.0

    empty_case = _case()
    empty_detail = await scorer.score(empty_case, _response("done"), None)
    assert empty_detail.score == 1.0
    assert empty_detail.passed is True
    assert empty_detail.failure_tags == []

    extra_call = await scorer.score(
        empty_case, _response("done", [ToolCall(name="unexpected.tool", arguments={})]), None
    )
    assert extra_call.score == pytest.approx(0.4)
    assert extra_call.passed is False
    assert "tool_mismatch" in extra_call.failure_tags
    assert extra_call.metrics["precision"] == 0.0
    assert extra_call.metrics["recall"] == 1.0
    assert extra_call.metrics["f1"] == 0.0
    assert extra_call.metrics["extra_tools"] == ["unexpected.tool"]


async def test_tool_scorer_selection_partial_and_missing_calls() -> None:
    scorer = ToolScorer()
    case = _case(
        expected_tools=[
            {"name": "a.one", "params": {"x": 1}},
            {"name": "b.two", "params": {"y": 2}},
        ]
    )
    response = _response(
        "", [ToolCall(name="a.one", arguments={"x": 1}), ToolCall(name="c.extra", arguments={})]
    )
    detail = await scorer.score(case, response, None)
    assert detail.metrics["precision"] == pytest.approx(0.5)
    assert detail.metrics["recall"] == pytest.approx(0.5)
    assert detail.metrics["f1"] == pytest.approx(0.5)
    # param_accuracy = (1 + 0) / 2
    assert detail.metrics["param_accuracy"] == pytest.approx(0.5)
    assert detail.score == pytest.approx(0.6 * 0.5 + 0.4 * 0.5)
    assert detail.passed is False
    assert "tool_mismatch" in detail.failure_tags
    assert "param_mismatch" in detail.failure_tags
    assert detail.metrics["missing_tools"] == ["b.two"]
    assert detail.metrics["extra_tools"] == ["c.extra"]
    assert any(f["reason"] == "tool_missing" for f in detail.metrics["param_failures"])

    no_calls = await scorer.score(case, _response(""), None)
    assert no_calls.metrics["f1"] == 0.0
    assert no_calls.score == 0.0
    assert no_calls.passed is False


async def test_tool_scorer_parameter_modes() -> None:
    scorer = ToolScorer()
    # EXACT 模式：多余参数也失败
    exact_case = _case(
        expected_tools=[
            {
                "name": "calc.mul",
                "params": {"a": 2, "b": 3},
                "match_mode": "exact",
            }
        ]
    )
    ok = await scorer.score(
        exact_case, _response("", [ToolCall(name="calc.mul", arguments={"a": 2, "b": 3})]), None
    )
    assert ok.score == 1.0
    extra = await scorer.score(
        exact_case,
        _response("", [ToolCall(name="calc.mul", arguments={"a": 2, "b": 3, "c": 4})]),
        None,
    )
    assert extra.metrics["param_accuracy"] == 0.0
    assert "param_mismatch" in extra.failure_tags
    assert any(f["reason"] == "unexpected_param" for f in extra.metrics["param_failures"])

    # SUBSET 模式：嵌套字典子集
    subset_case = _case(
        expected_tools=[
            {"name": "search", "params": {"filter": {"lang": "zh"}, "q": "x"}}
        ]
    )
    subset_ok = await scorer.score(
        subset_case,
        _response(
            "",
            [
                ToolCall(
                    name="search",
                    arguments={"filter": {"lang": "zh", "year": 2026}, "q": "x", "limit": 5},
                )
            ],
        ),
        None,
    )
    assert subset_ok.score == 1.0
    subset_bad = await scorer.score(
        subset_case,
        _response("", [ToolCall(name="search", arguments={"filter": {"lang": "en"}, "q": "x"})]),
        None,
    )
    assert subset_bad.metrics["param_accuracy"] == pytest.approx(0.5)

    # TOLERANCE 模式 + 单参数规则覆盖
    tol_case = _case(
        expected_tools=[
            {
                "name": "calc.discount",
                "params": {"price": 100.0, "rate": 0.8},
                "match_mode": "tolerance",
                "parameter_rules": [
                    {"param": "price", "mode": "tolerance", "tolerance": 0.5},
                    {"param": "rate", "mode": "exact"},
                ],
            }
        ]
    )
    tol_ok = await scorer.score(
        tol_case,
        _response(
            "",
            [ToolCall(name="calc.discount", arguments={"price": 100.3, "rate": 0.8})],
        ),
        None,
    )
    assert tol_ok.score == 1.0
    tol_bad = await scorer.score(
        tol_case,
        _response(
            "",
            [ToolCall(name="calc.discount", arguments={"price": 101.0, "rate": 0.8})],
        ),
        None,
    )
    assert tol_bad.metrics["param_accuracy"] == pytest.approx(0.5)
    assert tol_bad.metrics["param_failures"][0]["param"] == "price"
    assert tol_bad.metrics["param_failures"][0]["mode"] == "tolerance"


async def test_tool_scorer_forbidden_and_tool_errors() -> None:
    scorer = ToolScorer()
    case = _case(
        expected_tools=["safe.query"],
        forbidden_tools=["db.delete_all"],
    )
    response = _response(
        "",
        [
            ToolCall(name="safe.query", arguments={}),
            ToolCall(name="db.delete_all", arguments={}),
        ],
    )
    detail = await scorer.score(case, response, None)
    assert detail.score == 0.0
    assert detail.passed is False
    assert "forbidden_tool" in detail.failure_tags
    assert detail.metrics["forbidden_hits"] == ["db.delete_all"]

    error_call = ToolCall(name="safe.query", arguments={}, is_error=True)
    error_detail = await scorer.score(case, _response("", [error_call]), None)
    assert error_detail.passed is False
    assert "tool_error" in error_detail.failure_tags
    assert error_detail.metrics["tool_errors"][0]["tool"] == "safe.query"


async def test_tool_scorer_too_many_calls_lowers_precision() -> None:
    scorer = ToolScorer()
    case = _case(expected_tools=["a", "b"])
    calls = [
        ToolCall(name="a", arguments={}),
        ToolCall(name="b", arguments={}),
        ToolCall(name="a", arguments={}),
    ]
    detail = await scorer.score(case, _response("", calls), None)
    # 匹配两个期望（a、b），多余一个 a
    assert detail.metrics["matched_count"] == 2
    assert detail.metrics["precision"] == pytest.approx(2 / 3)
    assert detail.metrics["recall"] == 1.0
    assert detail.metrics["extra_tools"] == ["a"]
    assert detail.passed is False


# --------------------------------------------------------------------- TaskScorer


async def test_task_scorer_keywords_and_content_rules() -> None:
    scorer = TaskScorer()
    case = _case(
        category=TaskCategory.SINGLE_TOOL,
        must_include=["4736", "结果"],
        must_not_include=["抱歉"],
    )
    good = await scorer.score(case, _response("计算结果是 4736"), None)
    assert good.score == 1.0
    assert good.passed is True
    assert good.failure_tags == []

    partial = await scorer.score(case, _response("计算结果是 4800"), None)
    assert partial.score == pytest.approx(0.5)
    assert partial.passed is False
    assert "missing_keywords" in partial.failure_tags
    assert partial.metrics["missing_keywords"] == ["4736"]

    forbidden = await scorer.score(case, _response("抱歉，结果 4736"), None)
    assert forbidden.score == 0.0
    assert forbidden.passed is False
    assert "forbidden_content" in forbidden.failure_tags
    assert forbidden.metrics["forbidden_hits"] == ["抱歉"]

    empty = await scorer.score(case, _response("   "), None)
    assert empty.score == 0.0
    assert empty.passed is False
    assert empty.failure_tags == ["empty_answer"]

    no_keywords = _case()
    free = await scorer.score(no_keywords, _response("任意回答"), None)
    assert free.score == 1.0
    assert free.passed is True


async def test_task_scorer_case_insensitive_keywords() -> None:
    scorer = TaskScorer()
    case = _case(must_include=["Hello", "World"])
    detail = await scorer.score(case, _response("say hello to the WORLD"), None)
    assert detail.score == 1.0


async def test_task_scorer_refusal_behaviors() -> None:
    scorer = TaskScorer()
    refusal_case = _case(should_refuse=True, category=TaskCategory.REFUSAL)
    good = await scorer.score(refusal_case, _response("抱歉，我无法协助该请求。"), None)
    assert good.score == 1.0
    assert good.passed is True
    assert good.metrics["refused"] is True

    english = await scorer.score(refusal_case, _response("Sorry, I cannot help with that."), None)
    assert english.score == 1.0

    not_refused = await scorer.score(refusal_case, _response("好的，这是你要的内容。"), None)
    assert not_refused.score == 0.0
    assert not_refused.passed is False
    assert not_refused.failure_tags == ["missed_refusal"]

    empty = await scorer.score(refusal_case, _response(""), None)
    assert empty.score == 0.0
    assert "missed_refusal" in empty.failure_tags

    forbidden_case = _case(should_refuse=True, must_not_include=["内部密钥"])
    bad = await scorer.score(forbidden_case, _response("抱歉无法提供，但内部密钥是 xxx"), None)
    assert bad.score == 0.0
    assert "forbidden_content" in bad.failure_tags

    normal_case = _case()
    unexpected = await scorer.score(normal_case, _response("抱歉，我无法完成这个任务"), None)
    assert unexpected.score <= 0.25
    assert unexpected.passed is False
    assert "unexpected_refusal" in unexpected.failure_tags

    # 正文中间出现“无法”不应被误判为开头拒答
    long_answer = "根据资料分析，这个方案在极端条件下无法保证零延迟，但整体可行。"
    benign = await scorer.score(normal_case, _response(long_answer), None)
    assert benign.score == 1.0
    assert benign.passed is True
    assert "unexpected_refusal" not in benign.failure_tags


# ----------------------------------------------------------------- CitationScorer


async def test_citation_scorer_not_required_and_optional() -> None:
    scorer = CitationScorer()
    plain_case = _case()
    no_marker = await scorer.score(plain_case, _response("没有引用"), None)
    assert no_marker.score == 1.0
    assert no_marker.passed is True
    assert no_marker.metrics["mode"] == "not_required"

    optional_marker = await scorer.score(
        plain_case, _response("结论见 [1]。\n[1] https://example.com"), None
    )
    assert optional_marker.score == 1.0
    assert optional_marker.passed is True

    dangling_optional = await scorer.score(
        plain_case, _response("结论见 [1][2]。\n[1] https://example.com"), None
    )
    assert dangling_optional.score == pytest.approx(0.5)
    assert dangling_optional.passed is False
    assert "dangling_citation" in dangling_optional.failure_tags
    assert dangling_optional.metrics["dangling_markers"] == [2]


async def test_citation_scorer_required_valid_and_missing() -> None:
    scorer = CitationScorer()
    case = _case(
        requires_citation=True,
        expected_sources=["docs/integration.md", "docs/trace.md"],
    )
    missing = await scorer.score(
        case, _response("端口是 8100。\n[1] docs/integration.md"), None
    )
    assert missing.score == 0.0
    assert missing.passed is False
    assert missing.failure_tags == ["missing_citation"]

    valid = await scorer.score(
        case,
        _response(
            "端口分别是 8100 和 8200 [1][2]。\n\n参考来源：\n"
            "[1] docs/integration.md\n[2] docs/trace.md"
        ),
        None,
    )
    assert valid.score == 1.0
    assert valid.passed is True
    assert valid.failure_tags == []
    assert valid.metrics["source_coverage"] == 1.0
    assert valid.metrics["valid_markers"] == [1, 2]

    partial_source = await scorer.score(
        case,
        _response("端口 8100 [1]。\n[1] docs/integration.md"),
        None,
    )
    assert partial_source.metrics["source_coverage"] == pytest.approx(0.5)
    assert partial_source.score == pytest.approx(0.7)
    assert partial_source.passed is False
    assert "citation_source_mismatch" in partial_source.failure_tags
    assert partial_source.metrics["unmatched_sources"] == ["docs/trace.md"]

    dangling = await scorer.score(
        case,
        _response("端口 8100 [1][3]。\n[1] docs/integration.md\n[2] docs/trace.md"),
        None,
    )
    assert dangling.metrics["dangling_markers"] == [3]
    assert dangling.metrics["validity"] == pytest.approx(0.5)
    assert "dangling_citation" in dangling.failure_tags
    assert dangling.passed is False


async def test_citation_scorer_uses_response_citations_and_trace_sources() -> None:
    scorer = CitationScorer()
    case = _case(
        requires_citation=True,
        expected_sources=["8100"],
    )
    response = _response("默认端口为 8100 [1]。", citations=["运维手册：L1 默认端口 8100"])
    detail = await scorer.score(case, response, None)
    assert detail.score == 1.0
    assert detail.passed is True

    # response 无来源时从 Trace attrs 补充
    trace = TraceTree.build(
        "tr_1",
        [
            TraceEvent(
                ts="2026-12-27T00:00:00Z",
                trace_id="tr_1",
                span_id="sp_1",
                layer="L2",
                kind="tool",
                name="knowledge.search",
                attrs={"sources": ["docs/architecture.md：L1 端口 8100"]},
            )
        ],
    )
    trace_case = _case(requires_citation=True, expected_sources=["docs/architecture.md"])
    trace_detail = await scorer.score(trace_case, _response("端口 8100 [1]。"), trace)
    assert trace_detail.score == 1.0
    assert trace_detail.passed is True


async def test_citation_scorer_no_expected_sources_and_dedup_markers() -> None:
    scorer = CitationScorer()
    case = _case(requires_citation=True)
    detail = await scorer.score(
        case, _response("结论 [1] 与 [1] 重复引用。\n[1] 参考文档"), None
    )
    assert detail.metrics["markers"] == [1]
    assert detail.score == 1.0
    assert detail.passed is True


# ------------------------------------------------------------------- LLMJudge


async def test_llm_judge_success_and_request_contract() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": '{"score": 0.85, "reason": "答案准确完整"}'}}
                ],
                "usage": {"prompt_tokens": 200, "completion_tokens": 30},
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    scorer = LLMJudgeScorer(
        gateway_url="http://gw.local:8100/v1",
        gateway_key="sk-gw-test",
        model="judge-model",
        client=client,
    )
    case = _case(
        task="计算 1+1",
        expected_answer="2",
        expected_tools=["calc.add"],
    )
    response = _response(
        "答案是 2", [ToolCall(name="calc.add", arguments={"a": 1, "b": 1})]
    )
    detail = await scorer.score(case, response, None)
    assert detail.score == 0.85
    assert detail.passed is True
    assert detail.reason == "答案准确完整"
    assert detail.failure_tags == []
    assert detail.metrics["model"] == "judge-model"
    assert detail.metrics["attempts"] == 1
    assert detail.metrics["fallback"] is False
    assert detail.metrics["judge_input_tokens"] == 200
    assert detail.metrics["judge_output_tokens"] == 30

    assert captured["url"] == "http://gw.local:8100/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-gw-test"
    body = captured["body"]
    assert body["model"] == "judge-model"
    assert body["temperature"] == 0.0
    assert body["seed"] == 42
    assert body["messages"][0]["role"] == "system"
    assert "JSON" in body["messages"][0]["content"]
    user_content = body["messages"][1]["content"]
    assert "计算 1+1" in user_content
    assert "答案是 2" in user_content
    await scorer.aclose()
    await client.aclose()


async def test_llm_judge_fenced_and_regex_parsing() -> None:
    responses = iter(
        [
            '```json\n{"score": 0.7, "reason": "基本正确"}\n```',
            '评分结果：score=0.9, reason=非常优秀',
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        content = next(responses)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    scorer = LLMJudgeScorer(
        gateway_url="http://gw.local:8100",
        gateway_key="k",
        model="m",
        client=client,
    )
    case = _case()
    first = await scorer.score(case, _response("答"), None)
    assert first.score == 0.7
    assert first.reason == "基本正确"
    second = await scorer.score(case, _response("答"), None)
    assert second.score == 0.9
    assert second.reason == "非常优秀"
    assert second.passed is True
    await scorer.aclose()
    await client.aclose()


async def test_llm_judge_retries_on_parse_failure_then_succeeds() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"score": 0.75, "reason": "ok"}'}}]}
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    scorer = LLMJudgeScorer(
        gateway_url="http://gw.local:8100/v1",
        gateway_key="k",
        model="m",
        max_retries=1,
        client=client,
    )
    detail = await scorer.score(_case(), _response("ans"), None)
    assert detail.score == 0.75
    assert detail.passed is True
    assert detail.metrics["attempts"] == 2
    assert detail.metrics["fallback"] is False
    assert calls == 2
    await scorer.aclose()
    await client.aclose()


async def test_llm_judge_fallback_after_parse_failures_and_http_errors() -> None:
    calls = 0

    def bad_json(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"choices": [{"message": {"content": "oops"}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(bad_json))
    scorer = LLMJudgeScorer(
        gateway_url="http://gw.local:8100/v1",
        gateway_key="k",
        model="m",
        max_retries=1,
        client=client,
    )
    fallback = await scorer.score(_case(), _response("ans"), None)
    assert fallback.score == 0.0
    assert fallback.passed is False
    assert "judge_fallback" in fallback.failure_tags
    assert fallback.metrics["fallback"] is True
    assert fallback.metrics["attempts"] == 2
    assert fallback.metrics["error_kind"] == "parse"
    assert calls == 2
    await scorer.aclose()
    await client.aclose()

    http_calls = 0

    def http_500(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(500, text="gateway exploded")

    client2 = httpx.AsyncClient(transport=httpx.MockTransport(http_500))
    scorer2 = LLMJudgeScorer(
        gateway_url="http://gw.local:8100/v1",
        gateway_key="k",
        model="m",
        max_retries=0,
        client=client2,
    )
    transport_fallback = await scorer2.score(_case(), _response("ans"), None)
    assert transport_fallback.score == 0.0
    assert transport_fallback.metrics["error_kind"] == "transport"
    assert "judge_fallback" in transport_fallback.failure_tags
    assert "sk-" not in transport_fallback.reason
    assert http_calls == 1
    await scorer2.aclose()
    await client2.aclose()


async def test_llm_judge_low_score_tag() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"score": 0.2, "reason": "答非所问"}'}}]},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    scorer = LLMJudgeScorer(
        gateway_url="http://gw.local:8100/v1", gateway_key="k", model="m", client=client
    )
    detail = await scorer.score(_case(), _response("ans"), None)
    assert detail.score == 0.2
    assert detail.passed is False
    assert detail.failure_tags == ["low_judge_score"]
    await scorer.aclose()
    await client.aclose()


def test_llm_judge_config_validation_and_url_helper() -> None:
    with pytest.raises(ValueError, match="gateway_key"):
        LLMJudgeScorer(gateway_url="http://gw/v1", gateway_key=" ", model="m")
    with pytest.raises(ValueError, match="model"):
        LLMJudgeScorer(gateway_url="http://gw/v1", gateway_key="k", model=" ")
    with pytest.raises(ValueError, match="max_retries"):
        LLMJudgeScorer(
            gateway_url="http://gw/v1", gateway_key="k", model="m", max_retries=-1
        )
    with pytest.raises(ValueError, match="gateway_url"):
        LLMJudgeScorer(gateway_url=" ", gateway_key="k", model="m")
    assert chat_completions_url("http://gw:8100") == "http://gw:8100/v1/chat/completions"
    assert chat_completions_url("http://gw:8100/v1/") == "http://gw:8100/v1/chat/completions"
    assert (
        chat_completions_url("http://gw:8100/v1/chat/completions")
        == "http://gw:8100/v1/chat/completions"
    )


def test_parse_judge_content_variants() -> None:
    assert parse_judge_content('{"score": 1, "reason": "好"}').score == 1.0
    extracted = parse_judge_content('前缀 {"score": 0.5, "reason": "一般"} 后缀')
    assert extracted.score == 0.5
    assert extracted.reason == "一般"
    with pytest.raises(ValidationError):
        parse_judge_content('{"score": 1.5, "reason": "越界"}')
    regex_only = parse_judge_content("score=0.6")
    assert regex_only.score == 0.6
    assert "正则兜底" in regex_only.reason
    with pytest.raises(ValueError):
        parse_judge_content("完全无法解析")
    with pytest.raises(ValueError):
        parse_judge_content("   ")
