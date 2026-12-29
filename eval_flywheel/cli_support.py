"""CLI 支撑函数：环境指纹、目标解析、报告落盘与摘要打印。"""

from __future__ import annotations

import importlib.metadata
import json
import platform
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path

import click

from eval_flywheel import __version__
from eval_flywheel.config import EvalConfig
from eval_flywheel.models.report import (
    EvalReport,
    ReportTargetInfo,
    ReproducibilityInfo,
    SummaryMetrics,
)
from eval_flywheel.models.result import CaseResult
from eval_flywheel.models.suite import EvalSuite
from eval_flywheel.reporter import JsonReporter, MarkdownReporter, RegressionGate
from eval_flywheel.runner.executor import SuiteExecutor
from eval_flywheel.runner.targets import (
    AgentTarget,
    BaseTarget,
    MockTarget,
    WorkflowTarget,
)
from eval_flywheel.traces import TraceCollector, TraceWriter
from eval_flywheel.scorers import (
    BaseScorer,
    CitationScorer,
    LLMJudgeScorer,
    TaskScorer,
    ToolScorer,
)

MOCK_MODES = ("oracle", "empty", "baseline")


def _utc_now() -> str:
    """返回秒级 UTC ISO8601 时间戳。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _git_commit() -> str:
    """尝试读取当前仓库短 commit，失败时返回 unknown。"""
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    commit = completed.stdout.strip()
    return commit or "unknown"


def _package_version(distribution: str) -> str:
    try:
        return importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _environment_fingerprint() -> dict[str, str]:
    """采集可复现性环境指纹（仅非敏感版本与平台信息）。"""
    return {
        "click_version": _package_version("click"),
        "eval_flywheel_version": __version__,
        "git_commit": _git_commit(),
        "httpx_version": _package_version("httpx"),
        "platform": platform.platform(),
        "pydantic_version": _package_version("pydantic"),
        "pydantic_settings_version": _package_version("pydantic-settings"),
        "python_version": platform.python_version(),
        "pyyaml_version": _package_version("PyYAML"),
    }


def _effective_weights(
    active_dimensions: Sequence[str], configured: Mapping[str, float]
) -> dict[str, float]:
    """按实际启用维度归一化权重（与执行器 SubScore 权重口径一致）。"""
    active = list(active_dimensions)
    if not active:
        return {}
    raw = [configured.get(dimension, 0.0) for dimension in active]
    total = sum(raw)
    if total <= 0:
        return {
            dimension: round(1.0 / len(active), 6) for dimension in active
        }
    return {
        dimension: round(weight / total, 6)
        for dimension, weight in zip(active, raw, strict=True)
    }


def _abort(message: str) -> None:
    """以退出码 2 终止（配置错误/运行时严重故障）。"""
    click.echo(f"错误: {message}", err=True)
    raise click.exceptions.Exit(2)


def _format_exception(exc: Exception) -> str:
    text = str(exc).strip()
    if len(text) > 1200:
        text = text[:1200] + "..."
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _resolve_target(
    suite: EvalSuite,
    *,
    config: EvalConfig,
    target_arg: str | None,
    target_kind: str | None,
    workflow_id: str | None,
    mock_mode: str | None,
    timeout_s: float,
) -> tuple[BaseTarget, ReportTargetInfo]:
    """根据 CLI 参数与套件配置解析被测目标适配器。"""
    if target_arg == "mock":
        kind = "mock"
    elif target_kind is not None:
        kind = target_kind
    elif target_arg is not None:
        kind = suite.target.kind if suite.target.kind != "mock" else "agent"
    else:
        kind = suite.target.kind

    explicit_url = target_arg if target_arg and target_arg != "mock" else None
    if kind == "mock":
        mode = mock_mode or suite.target.mock_mode or "oracle"
        target = MockTarget.for_suite(suite, mode=mode)
        return target, ReportTargetInfo(kind="mock", mock_mode=mode)
    if kind == "agent":
        url = (
            explicit_url
            or (suite.target.url if suite.target.kind == "agent" else None)
            or config.agent_url
        )
        target = AgentTarget(url, timeout_s=timeout_s, model=suite.target.model)
        return target, ReportTargetInfo(kind="agent", url=url)
    if kind == "workflow":
        url = (
            explicit_url
            or (suite.target.url if suite.target.kind == "workflow" else None)
            or config.workflow_url
        )
        resolved_workflow_id = workflow_id or suite.target.workflow_id
        if not resolved_workflow_id:
            raise ValueError(
                "workflow 目标必须提供 --workflow-id 或 suite.target.workflow_id"
            )
        target = WorkflowTarget(url, resolved_workflow_id, timeout_s=timeout_s)
        return target, ReportTargetInfo(
            kind="workflow", url=url, workflow_id=resolved_workflow_id
        )
    raise ValueError(f"未知目标类型: {kind}")


def _write_reports(report: EvalReport, report_dir: Path) -> dict[str, Path]:
    """写出 report.json / report.md / failed_cases.json。"""
    report_dir.mkdir(parents=True, exist_ok=True)
    json_path = JsonReporter().export(report, report_dir / "report.json")
    md_path = MarkdownReporter().write(report, report_dir / "report.md")
    failed = [
        item.model_dump(mode="json")
        for item in report.case_results
        if not item.passed
    ]
    failed_path = report_dir / "failed_cases.json"
    failed_path.write_text(
        json.dumps(failed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    try:
        import sys
        from pathlib import Path as _Path
        _root = str(_Path(__file__).resolve().parents[3])
        if _root not in sys.path: sys.path.insert(0, _root)
        from platform_bridge.storage_client import enabled as storage_enabled, store_bytes
        if storage_enabled():
            prefix = f"default/eval/{report_dir.name}"
            store_bytes(f"{prefix}/report.json", json_path.read_bytes(), "application/json")
            store_bytes(f"{prefix}/report.md", md_path.read_bytes(), "text/markdown")
            store_bytes(f"{prefix}/failed_cases.json", failed_path.read_bytes(), "application/json")
    except Exception as exc:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).warning(
            "event=degrade component=storage reason=upload_failed fallback=local error=%s", exc)
    return {"json": json_path, "markdown": md_path, "failed_cases": failed_path}


async def _execute_suite(
    *,
    suite: EvalSuite,
    config: EvalConfig,
    target: BaseTarget,
    scorers: Sequence[BaseScorer],
    weights: Mapping[str, float],
    concurrency: int,
    timeout_s: float,
    retries: int,
    judge_enabled: bool,
    judge_model: str | None,
    progress_callback: Callable[[int, int, CaseResult], None] | None,
) -> list[CaseResult]:
    """执行预检 + 套件评测，并在结束时关闭目标与评分器客户端。"""
    try:
        await target.check_health()
        executor = SuiteExecutor(
            config=config,
            target=target,
            scorers=scorers,
            weights=weights,
            concurrency=concurrency,
            trace_writer=TraceWriter(config.trace_dir, filename=config.trace_filename),
            trace_collector=TraceCollector(
                config.trace_dir, filename=config.trace_filename
            ),
            case_timeout_s=timeout_s,
            retries=retries,
            case_pass_score=suite.thresholds.case_pass_score,
            progress_callback=progress_callback,
            judge_model=judge_model if judge_enabled else None,
        )
        return await executor.execute_suite(suite)
    finally:
        await target.aclose()
        for scorer in scorers:
            close = getattr(scorer, "aclose", None)
            if close is None:
                continue
            try:
                await close()
            except Exception:  # noqa: BLE001 - 关闭阶段异常忽略
                continue


def _print_summary(report: EvalReport, paths: Mapping[str, Path]) -> None:
    summary = report.summary
    click.echo("")
    click.echo(f"评测完成：{report.suite_name} v{report.suite_version}")
    click.echo(
        f"总分：{summary.total_score:.4f} | 通过率：{summary.pass_rate * 100:.1f}% "
        f"({summary.passed_cases}/{summary.total_cases})"
    )
    if summary.dimension_scores:
        dims = ", ".join(
            f"{dimension}={score:.4f}"
            for dimension, score in sorted(summary.dimension_scores.items())
        )
        click.echo(f"维度得分：{dims}")
    if report.baseline_diff is not None:
        diff = report.baseline_diff
        click.echo(
            f"基线对比：{diff.baseline_score:.4f} -> {diff.current_score:.4f} "
            f"({diff.delta:+.4f}, {diff.delta_pct:+.2f}%)"
        )
    if report.gate is not None:
        verdict = "PASS" if report.gate.passed else "BLOCK"
        click.echo(f"回归门禁：{verdict}（退出码 {report.gate.exit_code}）")
        for reason in report.gate.reasons:
            click.echo(f"  - {reason}")
    for key in ("json", "markdown", "failed_cases"):
        if key in paths:
            click.echo(f"报告文件[{key}]：{paths[key]}")

