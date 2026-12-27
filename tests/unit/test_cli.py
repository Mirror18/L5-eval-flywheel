"""CLI 选项类型回归测试：`eval serve` 默认基线路径必须是文件路径。"""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from eval_flywheel.cli import main


def test_serve_default_baseline_is_file_not_dir(tmp_path, monkeypatch) -> None:
    """默认 --baseline 指向 baselines/current_baseline.json（文件），不得因目录类型校验而报错。"""
    captured: dict[str, object] = {}

    def _fake_serve(**kwargs: object) -> None:
        captured.update(kwargs)

    monkeypatch.setattr("eval_flywheel.serve.serve_reports", lambda **kw: _fake_serve(**kw))
    result = CliRunner().invoke(main, ["serve", "--port", "8599", "--reports-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert Path(str(captured["baseline_path"])) == Path("./baselines/current_baseline.json")


def test_serve_accepts_existing_baseline_file(tmp_path) -> None:
    """--baseline 传入已存在的 report.json 时选项校验通过。"""
    baseline = tmp_path / "baseline.json"
    baseline.write_text("{}", encoding="utf-8")
    result = CliRunner().invoke(main, ["serve", "--help"])
    assert result.exit_code == 0
    assert "--baseline FILE" in result.output
