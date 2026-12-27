"""工程脚手架冒烟测试：验证虚拟环境、依赖与 pytest 调度正常。"""

from __future__ import annotations

import eval_flywheel


def test_package_version_is_exposed() -> None:
    assert eval_flywheel.__version__ == "0.1.0"


def test_core_dependencies_importable() -> None:
    import click  # noqa: F401
    import httpx  # noqa: F401
    import pydantic  # noqa: F401
    import pydantic_settings  # noqa: F401
    import yaml  # noqa: F401
