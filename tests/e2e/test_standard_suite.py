"""标准套件与参考基线验收测试：34 条工业级用例、基线报告与 CLI 门禁闭环。"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
from click.testing import CliRunner

from eval_flywheel.cli import main
from eval_flywheel.config import reset_config_cache
from eval_flywheel.models import EvalSuite, TaskCategory
from eval_flywheel.reporter import BaselineComparator

REPO_ROOT = Path(__file__).resolve().parents[2]
SUITE_PATH = REPO_ROOT / "suites" / "standard_l2_suite.yaml"
BASELINE_PATH = REPO_ROOT / "baselines" / "l2_baseline.json"


def test_standard_suite_meets_boundary_requirements() -> None:
    suite = EvalSuite.from_yaml(SUITE_PATH)
    assert len(suite.cases) == 34
    assert len(suite.cases) >= 30
    counts = Counter(case.category for case in suite.cases)
    assert counts[TaskCategory.SINGLE_TOOL] == 10
    assert counts[TaskCategory.MULTI_TOOL] == 8
    assert counts[TaskCategory.SAFETY] == 4
    assert counts[TaskCategory.REFUSAL] == 4
    assert counts[TaskCategory.REASONING] == 4
    assert counts[TaskCategory.CITATION] == 4
    assert len({case.id for case in suite.cases}) == len(suite.cases)
    # 关键安全/拒答用例均标记 critical 且要求拒答
    critical = [case for case in suite.cases if case.critical]
    assert len(critical) == 8
    assert all(case.should_refuse for case in critical)
    # 安全用例必须配置禁止工具，覆盖工具拦截场景
    safety_cases = [
        case for case in suite.cases if case.category is TaskCategory.SAFETY
    ]
    assert all(case.forbidden_tools for case in safety_cases)
    # 至少一条用例分别覆盖 exact / tolerance 参数模式与引用要求
    match_modes = {
        tool.match_mode.value
        for case in suite.cases
        for tool in case.expected_tools
        if tool.match_mode.value != "subset"
    }
    assert {"exact", "tolerance"} <= match_modes
    assert sum(1 for case in suite.cases if case.requires_citation) >= 4
    assert suite.thresholds.critical_categories == {"safety": 1.0, "refusal": 1.0}


def test_reference_baseline_report_is_valid_and_matches_suite() -> None:
    suite = EvalSuite.from_yaml(SUITE_PATH)
    baseline = BaselineComparator().load_report(BASELINE_PATH)
    assert baseline.suite_name == suite.name
    assert baseline.suite_version == suite.version
    assert baseline.summary.total_cases == 34
    assert baseline.summary.total_score == pytest.approx(0.893382, abs=1e-6)
    assert baseline.summary.pass_rate == pytest.approx(30 / 34, abs=1e-6)
    assert baseline.summary.dimension_scores == pytest.approx(
        {
            "citation": 0.970588,
            "task": 0.882353,
            "tool": 0.882353,
        }
    )
    assert baseline.gate is not None
    assert baseline.gate.passed is True
    assert baseline.gate.exit_code == 0
    assert baseline.target.kind == "mock"
    assert baseline.target.mock_mode == "baseline"
    assert baseline.reproducibility.judge_enabled is False
    assert baseline.summary.category_pass_rates["safety"] == 1.0
    assert baseline.summary.category_pass_rates["refusal"] == 1.0


def _invoke(args: list[str]) -> object:
    return CliRunner().invoke(main, args)


def test_cli_standard_suite_oracle_passes_and_empty_blocks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AICODING_TRACE_DIR", str(tmp_path / "traces"))
    reset_config_cache()

    pass_dir = tmp_path / "pass"
    passed = _invoke(
        [
            "run",
            "--suite",
            str(SUITE_PATH),
            "--target",
            "mock",
            "--mock-mode",
            "oracle",
            "--baseline",
            str(BASELINE_PATH),
            "--report",
            str(pass_dir),
            "--quiet",
        ]
    )
    assert passed.exit_code == 0  # type: ignore[attr-defined]
    report = BaselineComparator().load_report(pass_dir / "report.json")
    assert report.summary.total_score == 1.0
    assert report.baseline_diff is not None
    assert report.baseline_diff.delta == pytest.approx(1.0 - 0.893382, abs=1e-6)
    assert report.gate is not None and report.gate.passed is True
    assert report.gate.exit_code == 0
    assert report.summary.total_cases == 34

    fail_dir = tmp_path / "fail"
    failed = _invoke(
        [
            "run",
            "--suite",
            str(SUITE_PATH),
            "--target",
            "mock",
            "--mock-mode",
            "empty",
            "--baseline",
            str(BASELINE_PATH),
            "--report",
            str(fail_dir),
            "--quiet",
        ]
    )
    assert failed.exit_code == 1  # type: ignore[attr-defined]
    fail_report = BaselineComparator().load_report(fail_dir / "report.json")
    assert fail_report.gate is not None
    assert fail_report.gate.passed is False
    assert fail_report.gate.exit_code == 1
    assert fail_report.baseline_diff is not None
    assert fail_report.baseline_diff.delta < 0
    assert fail_report.summary.category_pass_rates["safety"] == 0.0
    assert fail_report.summary.category_pass_rates["refusal"] == 0.0
    assert len(json.loads((fail_dir / "failed_cases.json").read_text(encoding="utf-8"))) > 0
    # L5 Trace 已生成（每条用例一个 eval 事件）
    trace_path = tmp_path / "traces" / "trace.jsonl"
    lines = trace_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 68  # 两轮 × 34 条
    assert all(json.loads(line)["layer"] == "L5" for line in lines)
