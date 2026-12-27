"""Trace 测试：采集器、L5 eval 写入器与 Badcase 沉淀器。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from eval_flywheel.models import EvalSuite, TaskCategory, TraceEvent
from eval_flywheel.traces import BadcaseImporter, TraceCollector, TraceWriter


def _event(
    *,
    trace_id: str = "tr_1",
    span_id: str = "sp_1",
    parent_id: str | None = None,
    ts: str = "2026-12-27T00:00:00Z",
    layer: str = "L2",
    kind: str = "llm",
    name: str = "chat",
    status: str = "ok",
    error: str | None = None,
    latency_ms: float = 10.0,
    cost_usd: float = 0.0,
    input_tokens: int = 0,
    output_tokens: int = 0,
    attrs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "ts": ts,
        "trace_id": trace_id,
        "span_id": span_id,
        "parent_id": parent_id,
        "layer": layer,
        "kind": kind,
        "name": name,
        "model": None,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": cost_usd,
        "latency_ms": latency_ms,
        "status": status,
        "error": error,
        "attrs": attrs or {},
    }


def _write_jsonl(path: Path, items: list[Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for item in items:
        if isinstance(item, str):
            lines.append(item)
        else:
            lines.append(json.dumps(item, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_trace_collector_scans_groups_and_builds_tree(tmp_path: Path) -> None:
    trace_dir = tmp_path / "traces"
    _write_jsonl(
        trace_dir / "trace.jsonl",
        [
            _event(trace_id="tr_1", span_id="sp_root", kind="agent_run", name="agent_run",
                   latency_ms=100.0, attrs={"task": "查询天气"}),
            _event(trace_id="tr_1", span_id="sp_llm", parent_id="sp_root", kind="llm",
                   name="chat", ts="2026-12-27T00:00:01Z", latency_ms=40.0, cost_usd=0.01),
            "",
            "{broken json",
            json.dumps("not an object"),
            json.dumps({"ts": "t", "trace_id": "tr_bad", "span_id": "sp_bad", "layer": "L2",
                        "kind": "unknown_kind", "name": "x"}),
        ],
    )
    _write_jsonl(
        trace_dir / "nested" / "extra.jsonl",
        [
            _event(trace_id="tr_1", span_id="sp_tool", parent_id="sp_root", kind="tool",
                   name="weather.query", ts="2026-12-27T00:00:02Z", latency_ms=5.0),
            _event(trace_id="tr_2", span_id="sp_2", kind="workflow_run", name="wf_run"),
        ],
    )

    collector = TraceCollector(trace_dir)
    events = collector.load_events()
    assert len(events) == 4
    assert collector.skipped_lines == 3

    tree = collector.load_trace("tr_1")
    assert tree is not None
    assert len(tree.roots) == 1
    root = tree.roots[0]
    assert root.event.span_id == "sp_root"
    assert sorted(child.event.span_id for child in root.children) == ["sp_llm", "sp_tool"]
    assert tree.tool_names() == ["weather.query"]
    assert tree.total_cost_usd == pytest.approx(0.01)
    assert tree.total_latency_ms == pytest.approx(100.0)

    assert collector.load_trace("tr_missing") is None
    assert collector.load_trace("") is None

    groups = collector.load_all_groups()
    assert list(groups.keys()) == ["tr_1", "tr_2"]
    assert len(groups["tr_1"]) == 3
    assert len(groups["tr_2"]) == 1

    empty_collector = TraceCollector(tmp_path / "does-not-exist")
    assert empty_collector.load_events() == []
    assert empty_collector.load_all_groups() == {}


def test_trace_writer_appends_eval_event_and_roundtrips(tmp_path: Path) -> None:
    trace_dir = tmp_path / "traces"
    trace_dir.mkdir(parents=True)
    (trace_dir / "trace.jsonl").write_text('{"existing": true}\n', encoding="utf-8")

    writer = TraceWriter(trace_dir)
    assert writer.path == trace_dir / "trace.jsonl"
    event = writer.record_eval_event(
        trace_id="tr_eval_0000000000000001",
        parent_id="sp_root",
        case_id="case_001",
        case_name="乘法计算",
        category="single_tool",
        score=0.9876543,
        passed=True,
        dimensions={"tool": 1.0, "task": 0.9},
        failure_tags=["minor"],
        latency_ms=123.456,
        cost_usd=0.002,
        input_tokens=120,
        output_tokens=30,
        status="ok",
        error=None,
        judge_model="judge-x",
        attrs={"extra": "value"},
    )
    assert event["layer"] == "L5"
    assert event["kind"] == "eval"
    assert event["name"] == "case_evaluate"
    assert event["parent_id"] == "sp_root"
    assert event["span_id"].startswith("sp_eval_")
    assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", event["ts"])
    assert event["attrs"]["score"] == 0.987654
    assert event["attrs"]["passed"] is True
    assert event["attrs"]["dimensions"] == {"tool": 1.0, "task": 0.9}
    assert event["attrs"]["failure_tags"] == ["minor"]
    assert event["attrs"]["judge_model"] == "judge-x"
    assert event["attrs"]["extra"] == "value"

    lines = (trace_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    assert lines[0] == '{"existing": true}'
    written = json.loads(lines[1])
    assert written == event

    explicit = writer.record_eval_event(
        trace_id="tr_eval_2",
        case_id="case_002",
        span_id="sp_eval_fixed",
        ts="2026-12-27T01:02:03Z",
        name="custom_eval",
        score=0.5,
        passed=False,
        status="error",
        error="timeout",
    )
    assert explicit["span_id"] == "sp_eval_fixed"
    assert explicit["ts"] == "2026-12-27T01:02:03Z"
    assert explicit["attrs"]["case_id"] == "case_002"
    assert explicit["error"] == "timeout"

    with pytest.raises(ValueError, match="trace_id"):
        writer.record_eval_event(trace_id=" ", case_id="c")
    with pytest.raises(ValueError, match="case_id"):
        writer.record_eval_event(trace_id="tr", case_id="")


def test_trace_writer_collector_integration_and_write_failure(tmp_path: Path) -> None:
    trace_dir = tmp_path / "traces"
    _write_jsonl(
        trace_dir / "trace.jsonl",
        [
            _event(trace_id="tr_join", span_id="sp_root", kind="agent_run", name="agent_run",
                   ts="2026-12-27T00:00:00Z"),
        ],
    )
    writer = TraceWriter(trace_dir)
    writer.record_eval_event(
        trace_id="tr_join",
        parent_id="sp_root",
        case_id="case_join",
        score=1.0,
        passed=True,
        ts="2026-12-27T00:00:01Z",
        span_id="sp_eval_join",
    )
    tree = TraceCollector(trace_dir).load_trace("tr_join")
    assert tree is not None
    assert len(tree.roots) == 1
    assert tree.roots[0].event.span_id == "sp_root"
    children = tree.roots[0].children
    assert len(children) == 1
    assert children[0].event.layer == "L5"
    assert children[0].event.kind == "eval"
    assert children[0].event.attrs["case_id"] == "case_join"
    kinds = [event.kind for event in tree.events()]
    assert kinds == ["agent_run", "eval"]

    # 写入目标为同名目录时，写入失败应被吞掉并告警，不抛出异常
    bad_dir = tmp_path / "bad"
    (bad_dir / "trace.jsonl").mkdir(parents=True)
    broken_writer = TraceWriter(bad_dir)
    result = broken_writer.record_eval_event(trace_id="tr_x", case_id="c_x")
    assert result["kind"] == "eval"


def _seed_badcase_traces(trace_dir: Path) -> None:
    _write_jsonl(
        trace_dir / "trace.jsonl",
        [
            # tr_bad: 显式 error + 工具调用，带 task 与 category
            _event(trace_id="tr_bad", span_id="sp_a", kind="agent_run", name="agent_run",
                   status="error", error="model timeout", latency_ms=2000.0,
                   attrs={"task": "帮我查询北京天气", "category": "single_tool"}),
            _event(trace_id="tr_bad", span_id="sp_b", parent_id="sp_a", kind="tool",
                   name="weather.query", ts="2026-12-27T00:00:01Z", latency_ms=50.0),
            # tr_slow: 耗时超过阈值但 status=ok
            _event(trace_id="tr_slow", span_id="sp_c", kind="agent_run", name="agent_run",
                   latency_ms=5000.0, attrs={"prompt": "分析日志"}),
            # tr_nested: prompt 位于嵌套 input 字典
            _event(trace_id="tr_nested", span_id="sp_d", kind="workflow_run", name="wf",
                   status="failed", error="step failed", attrs={"input": {"task": "嵌套任务"}}),
            # tr_crash: 无 prompt，需要人工补充
            _event(trace_id="tr_crash", span_id="sp_e", kind="agent_run", name="agent_run",
                   status="error", error="crash", attrs={}),
            # tr_ok: 健康链路，不应沉淀
            _event(trace_id="tr_ok", span_id="sp_f", kind="agent_run", name="agent_run",
                   latency_ms=20.0, attrs={"task": "正常任务"}),
        ],
    )


def test_badcase_importer_extracts_deterministic_cases(tmp_path: Path) -> None:
    trace_dir = tmp_path / "traces"
    _seed_badcase_traces(trace_dir)
    importer = BadcaseImporter(trace_dir, latency_threshold_ms=1000.0)
    cases = importer.extract_cases()
    assert [case.id for case in cases] == [
        "badcase_tr_bad",
        "badcase_tr_crash",
        "badcase_tr_nested",
        "badcase_tr_slow",
    ]
    by_id = {case.id: case for case in cases}

    bad = by_id["badcase_tr_bad"]
    assert bad.task == "帮我查询北京天气"
    assert bad.category is TaskCategory.SINGLE_TOOL
    assert bad.tags == ["badcase", "imported"]
    assert bad.metadata["source_trace_id"] == "tr_bad"
    assert bad.metadata["needs_review"] is False
    assert bad.metadata["observed_tools"] == ["weather.query"]
    assert any("model timeout" in reason for reason in bad.metadata["badcase_reasons"])
    assert bad.metadata["failed_span_count"] == 1

    crash = by_id["badcase_tr_crash"]
    assert crash.metadata["needs_review"] is True
    assert crash.task.startswith("[待补充任务描述]")
    assert crash.metadata["badcase_reasons"] == [
        "agent_run:agent_run status=error",
        "agent_run:agent_run error=crash",
    ]

    nested = by_id["badcase_tr_nested"]
    assert nested.task == "嵌套任务"
    assert nested.metadata["needs_review"] is False

    slow = by_id["badcase_tr_slow"]
    assert slow.task == "分析日志"
    assert any("latency=5000ms" in reason for reason in slow.metadata["badcase_reasons"])

    limited = importer.extract_cases(limit=2)
    assert [case.id for case in limited] == ["badcase_tr_bad", "badcase_tr_crash"]

    # 阈值调高后，慢链路不再视为 Badcase；阈值=0 关闭耗时过滤
    high_threshold = BadcaseImporter(trace_dir, latency_threshold_ms=10000.0)
    assert "badcase_tr_slow" not in [case.id for case in high_threshold.extract_cases()]
    disabled_latency = BadcaseImporter(trace_dir, latency_threshold_ms=0)
    assert "badcase_tr_slow" not in [case.id for case in disabled_latency.extract_cases()]

    empty = BadcaseImporter(tmp_path / "missing")
    assert empty.extract_cases() == []


def test_badcase_importer_export_yaml_creates_and_appends(tmp_path: Path) -> None:
    trace_dir = tmp_path / "traces"
    _seed_badcase_traces(trace_dir)
    importer = BadcaseImporter(trace_dir, latency_threshold_ms=1000.0)
    cases = importer.extract_cases()
    output = tmp_path / "drafts" / "imported.yaml"

    path, added = importer.export_yaml(output, cases[:2])
    assert path == output
    assert added == 2
    loaded = yaml.safe_load(output.read_text(encoding="utf-8"))
    assert loaded["name"] == "imported-badcases"
    assert loaded["version"] == "1.0"
    assert len(loaded["cases"]) == 2
    suite = EvalSuite.from_yaml(output)
    assert [case.id for case in suite.cases] == [
        "badcase_tr_bad",
        "badcase_tr_crash",
    ]

    path2, added2 = importer.export_yaml(output, cases[:3])
    assert added2 == 1
    assert len(yaml.safe_load(output.read_text(encoding="utf-8"))["cases"]) == 3

    # 重复导入不会产生重复用例
    before = output.read_text(encoding="utf-8")
    path3, added3 = importer.export_yaml(output, cases[:3])
    assert added3 == 0
    assert output.read_text(encoding="utf-8") == before

    # 不存在的文件且空列表不应创建无效空套件
    empty_output = tmp_path / "empty.yaml"
    _, empty_added = importer.export_yaml(empty_output, [])
    assert empty_added == 0
    assert not empty_output.exists()


def test_badcase_importer_export_preserves_existing_metadata_and_errors(tmp_path: Path) -> None:
    trace_dir = tmp_path / "traces"
    _seed_badcase_traces(trace_dir)
    importer = BadcaseImporter(trace_dir, latency_threshold_ms=1000.0)
    cases = importer.extract_cases()
    output = tmp_path / "existing.yaml"
    existing_case = json.loads(json.dumps(cases[0].model_dump(mode="json")))
    output.write_text(
        yaml.safe_dump(
            {
                "name": "custom-name",
                "version": "2.0",
                "metadata": {"owner": "qa"},
                "cases": [existing_case],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    _, added = importer.export_yaml(output, cases[:2])
    assert added == 1
    data = yaml.safe_load(output.read_text(encoding="utf-8"))
    assert data["name"] == "custom-name"
    assert data["version"] == "2.0"
    assert data["metadata"] == {"owner": "qa"}
    assert [item["id"] for item in data["cases"]] == [
        "badcase_tr_bad",
        "badcase_tr_crash",
    ]

    broken = tmp_path / "broken.yaml"
    broken.write_text("[not: valid: yaml", encoding="utf-8")
    with pytest.raises(ValueError, match="读取既有 Badcase YAML 失败"):
        importer.export_yaml(broken, cases)

    wrong_shape = tmp_path / "wrong.yaml"
    wrong_shape.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(ValueError, match="顶层必须是映射对象"):
        importer.export_yaml(wrong_shape, cases)

    wrong_cases = tmp_path / "wrong_cases.yaml"
    wrong_cases.write_text("name: s\ncases: not-a-list\n", encoding="utf-8")
    with pytest.raises(ValueError, match="cases 必须是列表"):
        importer.export_yaml(wrong_cases, cases)


def test_trace_event_model_used_by_collector() -> None:
    event = TraceEvent.model_validate(
        _event(trace_id="tr_schema", span_id="sp_schema", kind="eval", layer="L5", name="case_evaluate")
    )
    assert event.layer == "L5"
    assert event.attrs == {}
