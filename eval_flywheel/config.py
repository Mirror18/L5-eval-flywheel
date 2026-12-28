"""配置模块：加载环境变量与可选 TOML 配置，并提供受控的全局配置单例。"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_CONFIG_FILENAME = "eval_config.toml"
ENV_PREFIX = "AICODING_"


class EvalConfigError(ValueError):
    """配置加载或校验失败时抛出的显式异常。"""


def _validate_http_url(value: str, field_name: str) -> str:
    """校验 http(s) URL 并去除尾部斜杠。"""
    normalized = value.strip().rstrip("/")
    parsed = urlparse(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{field_name} 必须是合法的 http(s) URL: {value!r}")
    return normalized


class EvalConfig(BaseSettings):
    """L5 评测飞轮的强类型配置（环境变量优先于 TOML 与默认值）。"""

    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        extra="ignore",
        case_sensitive=False,
    )

    trace_dir: Path = Field(default=Path("./traces"))
    trace_filename: str = Field(default="trace.jsonl", min_length=1)
    gateway_url: str = Field(default="http://127.0.0.1:8100/v1")
    gateway_key: str = Field(default="")
    agent_url: str = Field(default="http://127.0.0.1:8200")
    workflow_url: str = Field(default="http://127.0.0.1:8300")
    judge_model: str = Field(default="qwen3-0.6b", min_length=1)
    judge_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    judge_seed: int = Field(default=42)
    timeout_s: float = Field(default=30.0, gt=0.0)
    concurrency: int = Field(default=3, ge=1, le=64)
    retries: int = Field(default=1, ge=0, le=10)

    @field_validator("gateway_url")
    @classmethod
    def _check_gateway_url(cls, value: str) -> str:
        return _validate_http_url(value, "gateway_url")

    @field_validator("agent_url")
    @classmethod
    def _check_agent_url(cls, value: str) -> str:
        return _validate_http_url(value, "agent_url")

    @field_validator("workflow_url")
    @classmethod
    def _check_workflow_url(cls, value: str) -> str:
        return _validate_http_url(value, "workflow_url")

    @field_validator("trace_dir")
    @classmethod
    def _check_trace_dir(cls, value: Path) -> Path:
        if not str(value).strip():
            raise ValueError("trace_dir 不能为空")
        return value

    @property
    def judge_available(self) -> bool:
        """L1 网关 Key 是否已配置（用于判断 LLM-as-a-judge 是否可用）。"""
        return bool(self.gateway_key.strip())


def _load_toml(path: Path) -> dict[str, object]:
    """读取 TOML 配置文件并校验顶层为映射对象。"""
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise EvalConfigError(f"TOML 配置解析失败 ({path}): {exc}") from exc
    except OSError as exc:
        raise EvalConfigError(f"TOML 配置读取失败 ({path}): {exc}") from exc
    if not isinstance(data, dict):
        raise EvalConfigError(f"TOML 配置顶层必须是表对象: {path}")
    return data


def _nacos_values() -> dict[str, object]:
    """从 Nacos l5.yaml 读取已接入字段（未配置 Nacos 返回空字典）。"""
    if not os.environ.get("AICODING_NACOS_SERVER", "").strip():
        return {}
    import sys
    from pathlib import Path as _Path

    _root = str(_Path(__file__).resolve().parents[2])
    if _root not in sys.path:
        sys.path.insert(0, _root)
    from platform_bridge import nacos_config

    flat = nacos_config.load("l5-eval")
    mapping = {
        "gateway_url": "aicoding.gateway-url",
        "gateway_key": "aicoding.gateway-key",
        "agent_url": "aicoding.agent-url",
        "workflow_url": "aicoding.workflow-url",
        "concurrency": "aicoding.eval.max-concurrency",
        "timeout_s": "aicoding.eval.eval-timeout-seconds",
    }
    out: dict[str, object] = {}
    for field, nkey in mapping.items():
        val = flat.get(nkey)
        if val is not None and val != "":
            out[field] = val
    return out


def _build_config(config_path: Path | None) -> EvalConfig:
    """按「环境变量 > TOML > 默认值」构造配置对象。"""
    toml_data: dict[str, object] = {}
    if config_path is not None:
        if not config_path.exists():
            raise EvalConfigError(f"配置文件不存在: {config_path}")
        toml_data = _load_toml(config_path)
    else:
        default_path = Path.cwd() / DEFAULT_CONFIG_FILENAME
        if default_path.exists():
            toml_data = _load_toml(default_path)

    merged: dict[str, object] = dict(toml_data)
    # 优先级：环境变量 > Nacos l5.yaml > TOML > 默认值
    merged.update(_nacos_values())
    for field_name in EvalConfig.model_fields:
        env_name = f"{ENV_PREFIX}{field_name.upper()}"
        if env_name in os.environ:
            merged[field_name] = os.environ[env_name]
    try:
        return EvalConfig(**merged)
    except ValueError as exc:
        raise EvalConfigError(f"配置校验失败: {exc}") from exc


_CONFIG_SINGLETON: EvalConfig | None = None


def load_config(
    *,
    config_path: str | Path | None = None,
    refresh: bool = False,
) -> EvalConfig:
    """加载配置的单例入口。

    - 不传 `config_path` 时返回进程级单例（`refresh=True` 可强制重载并刷新单例）；
    - 显式传入 `config_path` 时按该文件构建一次性配置（不污染全局单例）。
    """
    global _CONFIG_SINGLETON
    if config_path is not None:
        return _build_config(Path(config_path))
    if refresh or _CONFIG_SINGLETON is None:
        _CONFIG_SINGLETON = _build_config(None)
    return _CONFIG_SINGLETON


def reset_config_cache() -> None:
    """清空全局配置单例（用于测试隔离或显式重载）。"""
    global _CONFIG_SINGLETON
    _CONFIG_SINGLETON = None
