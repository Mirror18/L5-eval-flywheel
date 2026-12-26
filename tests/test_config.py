"""配置模块测试：环境变量、TOML、优先级、单例与非法输入校验。"""

from __future__ import annotations

from pathlib import Path

import pytest

from eval_flywheel.config import (
    DEFAULT_CONFIG_FILENAME,
    EvalConfigError,
    load_config,
    reset_config_cache,
)


def test_defaults_and_judge_availability() -> None:
    config = load_config(refresh=True)
    assert config.trace_dir == Path("./traces")
    assert config.gateway_url == "http://127.0.0.1:8100/v1"
    assert config.agent_url == "http://127.0.0.1:8200"
    assert config.workflow_url == "http://127.0.0.1:8300"
    assert config.gateway_key == ""
    assert config.judge_model == "qwen2.5-72b-instruct"
    assert config.judge_temperature == 0.0
    assert config.judge_seed == 42
    assert config.concurrency == 3
    assert config.timeout_s == 30.0
    assert config.retries == 1
    assert config.judge_available is False


def test_env_overrides_and_singleton(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    traces = tmp_path / "traces"
    monkeypatch.setenv("AICODING_TRACE_DIR", str(traces))
    monkeypatch.setenv("AICODING_GATEWAY_URL", "http://127.0.0.1:9100/v1/")
    monkeypatch.setenv("AICODING_GATEWAY_KEY", "sk-test-123")
    monkeypatch.setenv("AICODING_AGENT_URL", "http://127.0.0.1:9200")
    monkeypatch.setenv("AICODING_WORKFLOW_URL", "https://wf.example.com:9443/v1")
    monkeypatch.setenv("AICODING_CONCURRENCY", "5")
    monkeypatch.setenv("AICODING_TIMEOUT_S", "12.5")
    monkeypatch.setenv("AICODING_JUDGE_MODEL", "judge-x")
    reset_config_cache()

    config = load_config()
    assert config.trace_dir == traces
    assert config.gateway_url == "http://127.0.0.1:9100/v1"
    assert config.gateway_key == "sk-test-123"
    assert config.agent_url == "http://127.0.0.1:9200"
    assert config.workflow_url == "https://wf.example.com:9443/v1"
    assert config.concurrency == 5
    assert config.timeout_s == 12.5
    assert config.judge_model == "judge-x"
    assert config.judge_available is True
    assert load_config() is config


def test_toml_loaded_from_cwd_and_env_wins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / DEFAULT_CONFIG_FILENAME).write_text(
        "\n".join(
            [
                'trace_dir = "./custom-traces"',
                'gateway_url = "http://127.0.0.1:8101/v1"',
                'agent_url = "http://127.0.0.1:8201"',
                'workflow_url = "http://127.0.0.1:8301"',
                'gateway_key = "from-toml"',
                'judge_model = "toml-judge"',
                "concurrency = 4",
                "timeout_s = 15.0",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AICODING_GATEWAY_URL", "http://127.0.0.1:9999/v1")
    monkeypatch.setenv("AICODING_CONCURRENCY", "2")

    config = load_config(refresh=True)
    assert config.trace_dir == Path("./custom-traces")
    assert config.gateway_url == "http://127.0.0.1:9999/v1"  # env > toml
    assert config.agent_url == "http://127.0.0.1:8201"
    assert config.workflow_url == "http://127.0.0.1:8301"
    assert config.gateway_key == "from-toml"
    assert config.judge_model == "toml-judge"
    assert config.concurrency == 2
    assert config.timeout_s == 15.0


def test_explicit_config_path_is_not_singleton(tmp_path: Path) -> None:
    path = tmp_path / "explicit.toml"
    path.write_text('judge_model = "explicit-judge"\nconcurrency = 6\n', encoding="utf-8")

    singleton = load_config(refresh=True)
    explicit = load_config(config_path=path)
    assert explicit.judge_model == "explicit-judge"
    assert explicit.concurrency == 6
    assert load_config() is singleton
    assert singleton.judge_model != "explicit-judge"


def test_missing_explicit_config_raises(tmp_path: Path) -> None:
    with pytest.raises(EvalConfigError, match="配置文件不存在"):
        load_config(config_path=tmp_path / "missing.toml")


def test_invalid_toml_raises(tmp_path: Path) -> None:
    path = tmp_path / "bad.toml"
    path.write_text("this is = [not toml", encoding="utf-8")
    with pytest.raises(EvalConfigError, match="TOML 配置解析失败"):
        load_config(config_path=path)


def test_invalid_url_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AICODING_GATEWAY_URL", "ftp://example.com/v1")
    with pytest.raises(EvalConfigError, match="配置校验失败"):
        load_config(refresh=True)


def test_invalid_numeric_bounds_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AICODING_CONCURRENCY", "0")
    with pytest.raises(EvalConfigError):
        load_config(refresh=True)


def test_refresh_reloads_singleton(monkeypatch: pytest.MonkeyPatch) -> None:
    first = load_config(refresh=True)
    assert first.concurrency == 3
    monkeypatch.setenv("AICODING_CONCURRENCY", "7")
    second = load_config(refresh=True)
    assert second is not first
    assert second.concurrency == 7
