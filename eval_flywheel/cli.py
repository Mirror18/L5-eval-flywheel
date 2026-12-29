"""CLI 命令行入口：eval run / import-badcase / compare / report。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import click

from eval_flywheel import __version__
from eval_flywheel.analysis import FailureAnalyzer, Optimizer
from eval_flywheel.cli_support import (
    MOCK_MODES,
    _abort,
    _effective_weights,
    _execute_suite,
    _environment_fingerprint,
    _format_exception,
    _print_summary,
    _resolve_target,
    _utc_now,
    _write_reports,
)
from eval_flywheel.config import EvalConfig, load_config
from eval_flywheel.models.report import (
    EvalReport,
    ReproducibilityInfo,
    ReportTargetInfo,
    SummaryMetrics,
)
from eval_flywheel.models.result import CaseResult
from eval_flywheel.models.suite import EvalSuite
from eval_flywheel.runner.executor import SuiteExecutor
from eval_flywheel.runner.targets import AgentTarget, BaseTarget, MockTarget, WorkflowTarget
from eval_flywheel.reporter import BaselineComparator, JsonReporter, MarkdownReporter, RegressionGate
from eval_flywheel.scorers import (
    BaseScorer,
    CitationScorer,
    LLMJudgeScorer,
    TaskScorer,
    ToolScorer,
)
from eval_flywheel.serve import serve_reports
from eval_flywheel.traces import BadcaseImporter, TraceCollector, TraceWriter
from eval_flywheel.traces.importer import DEFAULT_LATENCY_THRESHOLD_MS



@click.group()
@click.version_option(version=__version__, prog_name="eval")
def main() -> None:
    """L5 评测飞轮 CLI：运行评测、沉淀 Badcase、版本对比与报告渲染。"""


@main.command("run")
@click.option(
    "--suite",
    "suite_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="评测套件 YAML 文件路径",
)
@click.option("--target", "target_arg", default=None, help="目标 URL 或 mock")
@click.option(
    "--target-kind",
    type=click.Choice(["agent", "workflow", "mock"]),
    default=None,
    help="被测目标类型（默认取套件 target.kind）",
)
@click.option("--workflow-id", default=None, help="workflow 目标的流程 ID")
@click.option(
    "--baseline",
    "baseline_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="基线 report.json 路径",
)
@click.option(
    "--report",
    "report_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("./reports/latest"),
    show_default=True,
    help="报告输出目录",
)
@click.option("--threshold", type=float, default=None, help="总分门禁阈值（覆盖套件阈值）")
@click.option("--concurrency", type=int, default=None, help="并发执行用例数")
@click.option("--timeout", "timeout_s", type=float, default=None, help="单用例超时秒数")
@click.option("--no-judge", is_flag=True, default=False, help="显式禁用 LLM-as-a-judge")
@click.option("--judge-model", default=None, help="覆盖 Judge 模型名")
@click.option(
    "--mock-mode",
    type=click.Choice(list(MOCK_MODES)),
    default=None,
    help="mock 目标模式（oracle/empty/baseline）",
)
@click.option("--quiet", is_flag=True, default=False, help="不打印逐用例进度")
def run_cmd(
    suite_path: Path,
    target_arg: str | None,
    target_kind: str | None,
    workflow_id: str | None,
    baseline_path: Path | None,
    report_dir: Path,
    threshold: float | None,
    concurrency: int | None,
    timeout_s: float | None,
    no_judge: bool,
    judge_model: str | None,
    mock_mode: str | None,
    quiet: bool,
) -> None:
    """运行评测套件、输出可复现报告并执行回归门禁判定。"""
    try:
        if threshold is not None and not 0.0 <= threshold <= 1.0:
            raise ValueError("--threshold 必须在 [0, 1] 内")
        if timeout_s is not None and timeout_s <= 0:
            raise ValueError("--timeout 必须大于 0")
        if concurrency is not None and concurrency < 1:
            raise ValueError("--concurrency 必须 >= 1")

        suite = EvalSuite.from_yaml(suite_path)
        config = load_config()
        resolved_timeout = (
            timeout_s
            if timeout_s is not None
            else (suite.target.timeout_s or config.timeout_s)
        )
        resolved_concurrency = concurrency if concurrency is not None else config.concurrency
        baseline_report = (
            BaselineComparator.load_report(baseline_path)
            if baseline_path is not None
            else None
        )
        target, target_info = _resolve_target(
            suite,
            config=config,
            target_arg=target_arg,
            target_kind=target_kind,
            workflow_id=workflow_id,
            mock_mode=mock_mode,
            timeout_s=resolved_timeout,
        )

        notes: list[str] = []
        if no_judge:
            judge_enabled = False
            notes.append("通过 --no-judge 显式禁用 LLM-as-a-judge")
        elif config.judge_available:
            judge_enabled = True
        else:
            judge_enabled = False
            notes.append(
                "未配置 AICODING_GATEWAY_KEY，LLM-as-a-judge 已禁用，"
                "总分按实际启用维度重新归一化权重"
            )
        resolved_judge_model = judge_model or config.judge_model
        if judge_enabled and not resolved_judge_model.strip():
            raise ValueError("Judge 模型名不能为空")
        if not judge_enabled:
            resolved_judge_model = None

        scorers: list[BaseScorer] = [ToolScorer(), TaskScorer(), CitationScorer()]
        if judge_enabled:
            assert resolved_judge_model is not None
            scorers.append(
                LLMJudgeScorer(
                    gateway_url=config.gateway_url,
                    gateway_key=config.gateway_key,
                    model=resolved_judge_model,
                    timeout_s=config.timeout_s,
                    temperature=config.judge_temperature,
                    seed=config.judge_seed,
                    max_retries=1,
                )
            )
        if target_info.kind == "mock":
            notes.append(
                f"离线 Mock 目标模式：{target_info.mock_mode}（非真实模型输出）"
            )

        progress_callback: Callable[[int, int, CaseResult], None] | None = None
        if not quiet:
            def progress(done: int, total: int, result: CaseResult) -> None:
                verdict = "PASS" if result.passed else "FAIL"
                click.echo(
                    f"[{done}/{total}] {result.case_id} "
                    f"score={result.total_score:.3f} {verdict}"
                )

            progress_callback = progress

        results = asyncio.run(
            _execute_suite(
                suite=suite,
                config=config,
                target=target,
                scorers=scorers,
                weights=suite.weights.as_dict(),
                concurrency=resolved_concurrency,
                timeout_s=resolved_timeout,
                retries=suite.target.retries,
                judge_enabled=judge_enabled,
                judge_model=resolved_judge_model,
                progress_callback=progress_callback,
            )
        )

        active_dimensions = [scorer.dimension for scorer in scorers]
        configured_weights = suite.weights.as_dict()
        effective_weights = _effective_weights(active_dimensions, configured_weights)
        analyzer = FailureAnalyzer()
        clusters = analyzer.analyze(results)
        advices = Optimizer().generate_advice(clusters, results)
        report = EvalReport(
            generated_at=_utc_now(),
            suite_name=suite.name,
            suite_version=suite.version,
            suite_description=suite.description,
            target=target_info,
            judge_model=resolved_judge_model if judge_enabled else None,
            summary=SummaryMetrics.from_results(results),
            case_results=results,
            failure_clusters=clusters,
            advices=advices,
            baseline_diff=None,
            gate=None,
            environment=_environment_fingerprint(),
            reproducibility=ReproducibilityInfo(
                seed=config.judge_seed,
                judge_temperature=config.judge_temperature,
                judge_enabled=judge_enabled,
                judge_model=resolved_judge_model if judge_enabled else None,
                active_dimensions=active_dimensions,
                weights=effective_weights,
                notes=notes,
            ),
            metadata={
                "suite_metadata": suite.metadata,
                "configured_weights": configured_weights,
                "concurrency": resolved_concurrency,
                "timeout_s": resolved_timeout,
                "retries": suite.target.retries,
                "case_pass_score": suite.thresholds.case_pass_score,
                "critical_categories": suite.thresholds.critical_categories,
                "min_dimension_scores": suite.thresholds.min_dimension_scores,
            },
        )
        comparator = BaselineComparator()
        if baseline_report is not None:
            report.baseline_diff = comparator.compare(report, baseline_report)
        gate_result = RegressionGate(
            thresholds=suite.thresholds, threshold=threshold
        ).evaluate(report, baseline_report)
        report.gate = gate_result

        paths = _write_reports(report, report_dir)
        _print_summary(report, paths)
        if gate_result.exit_code != 0:
            raise click.exceptions.Exit(gate_result.exit_code)
    except click.exceptions.Exit:
        raise
    except Exception as exc:  # noqa: BLE001 - 统一映射为退出码 2
        _abort(_format_exception(exc))


@main.command("import-badcase")
@click.option(
    "--trace-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Trace 目录（默认取 AICODING_TRACE_DIR / ./traces）",
)
@click.option(
    "--output",
    "output_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=Path("suites/imported_badcases.yaml"),
    show_default=True,
    help="沉淀输出套件 YAML 路径（已存在则追加去重）",
)
@click.option(
    "--latency-threshold-ms",
    type=float,
    default=DEFAULT_LATENCY_THRESHOLD_MS,
    show_default=True,
    help="耗时超过该毫秒值的 Span 也视为故障（0 表示关闭耗时过滤）",
)
@click.option("--limit", type=int, default=None, help="最多沉淀条数")
@click.option("--dry-run", is_flag=True, default=False, help="仅打印提取结果不写文件")
def import_badcase_cmd(
    trace_dir: Path | None,
    output_path: Path,
    latency_threshold_ms: float,
    limit: int | None,
    dry_run: bool,
) -> None:
    """从历史失败 Trace 自动抽取 Badcase 用例草案。"""
    try:
        if latency_threshold_ms < 0:
            raise ValueError("--latency-threshold-ms 不能为负数")
        if limit is not None and limit <= 0:
            raise ValueError("--limit 必须为正整数")
        config = load_config()
        resolved_trace_dir = trace_dir if trace_dir is not None else config.trace_dir
        importer = BadcaseImporter(
            resolved_trace_dir, latency_threshold_ms=latency_threshold_ms
        )
        cases = importer.extract_cases(limit=limit)
        if not cases:
            click.echo(f"未发现可沉淀的失败 Trace（trace_dir={resolved_trace_dir}）")
            return
        if dry_run:
            for case in cases:
                needs_review = case.metadata.get("needs_review")
                task_preview = case.task[:60].replace("\n", " ")
                click.echo(
                    f"{case.id} | needs_review={needs_review} | {task_preview}"
                )
            click.echo(f"dry-run：共 {len(cases)} 条候选 Badcase 用例")
            return
        path, added = importer.export_yaml(output_path, cases)
        if added == 0:
            click.echo(f"没有新增用例（已存在或重复）：{path}")
        else:
            click.echo(f"已沉淀 {added} 条 Badcase 用例草案 -> {path}")
    except click.exceptions.Exit:
        raise
    except Exception as exc:  # noqa: BLE001
        _abort(_format_exception(exc))


@main.command("compare")
@click.option(
    "--current",
    "current_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="当前版本 report.json",
)
@click.option(
    "--baseline",
    "baseline_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="基线版本 report.json",
)
@click.option(
    "--output",
    "output_path",
    type=click.Path(path_type=Path),
    default=None,
    help="差异结果 JSON 输出文件/目录",
)
@click.option(
    "--fail-on-regression",
    is_flag=True,
    default=False,
    help="存在总分/维度或用例退化时以退出码 1 结束",
)
def compare_cmd(
    current_path: Path,
    baseline_path: Path,
    output_path: Path | None,
    fail_on_regression: bool,
) -> None:
    """对比当前报告与基线报告并输出 Delta 差异。"""
    try:
        comparator = BaselineComparator()
        current = comparator.load_report(current_path)
        baseline = comparator.load_report(baseline_path)
        diff = comparator.compare(current, baseline)
        click.echo(
            f"综合得分：{diff.baseline_score:.4f} -> {diff.current_score:.4f} "
            f"({diff.delta:+.4f}, {diff.delta_pct:+.2f}%)"
        )
        click.echo(f"通过率变化：{diff.pass_rate_delta:+.4f}")
        for dimension, delta in diff.dimension_deltas.items():
            click.echo(f"维度 {dimension}：{delta:+.4f}")
        if diff.improved_cases:
            click.echo(f"提升用例：{', '.join(diff.improved_cases)}")
        if diff.regressed_cases:
            click.echo(f"退化用例：{', '.join(diff.regressed_cases)}")
        if diff.added_cases:
            click.echo(f"新增用例：{', '.join(diff.added_cases)}")
        if diff.removed_cases:
            click.echo(f"移除用例：{', '.join(diff.removed_cases)}")
        if output_path is not None:
            path = output_path
            if path.suffix.lower() != ".json":
                path = path / "comparison.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(diff.model_dump(mode="json"), ensure_ascii=False, indent=2)
                + "\n",
                encoding="utf-8",
            )
            click.echo(f"差异结果已写入：{path}")
        has_regression = (
            diff.delta < -1e-9
            or bool(diff.regressed_dimensions)
            or bool(diff.regressed_cases)
        )
        if fail_on_regression and has_regression:
            raise click.exceptions.Exit(1)
    except click.exceptions.Exit:
        raise
    except Exception as exc:  # noqa: BLE001
        _abort(_format_exception(exc))


@main.command("serve")
@click.option("--host", default="127.0.0.1", show_default=True, help="监听地址")
@click.option("--port", default=8500, type=int, show_default=True, help="监听端口")
@click.option(
    "--reports-dir",
    default=Path("./reports"),
    type=click.Path(file_okay=False, path_type=Path),
    show_default=True,
    help="评测报告根目录（每个子目录含 report.json，latest 为最新）",
)
@click.option(
    "--baseline",
    "baseline_path",
    default=Path("./baselines/current_baseline.json"),
    type=click.Path(dir_okay=False, path_type=Path),
    show_default=True,
    help="当前基线 report.json 路径",
)
def serve_cmd(host: str, port: int, reports_dir: Path, baseline_path: Path) -> None:
    """启动轻量 HTTP 报表服务（:8500），供管理后台拉取报告与基线 Diff。"""
    from eval_flywheel.serve import serve_reports

    serve_reports(
        host=host, port=port, reports_dir=reports_dir, baseline_path=baseline_path
    )


@main.command("report")
@click.option(
    "--input",
    "input_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="已导出的 report.json",
)
@click.option(
    "--output",
    "output_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("./reports/rendered"),
    show_default=True,
    help="重新渲染输出目录",
)
def report_cmd(input_path: Path, output_dir: Path) -> None:
    """从既有 report.json 重新渲染 report.json/report.md/failed_cases.json。"""
    try:
        report = BaselineComparator.load_report(input_path)
        paths = _write_reports(report, output_dir)
        click.echo(f"已重新渲染报告：{output_dir}")
        for key in ("json", "markdown", "failed_cases"):
            click.echo(f"  {key}: {paths[key]}")
    except click.exceptions.Exit:
        raise
    except Exception as exc:  # noqa: BLE001
        _abort(_format_exception(exc))


if __name__ == "__main__":
    main()
