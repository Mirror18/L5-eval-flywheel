"""共享测试夹具：隔离 AICODING_* 环境变量与全局配置单例。"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

from eval_flywheel.config import reset_config_cache


@pytest.fixture(autouse=True)
def _isolated_eval_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """每个测试前清理 AICODING_* 环境变量与配置单例。"""
    for key in list(os.environ):
        if key.startswith("AICODING_"):
            monkeypatch.delenv(key, raising=False)
    reset_config_cache()
    yield
    reset_config_cache()
