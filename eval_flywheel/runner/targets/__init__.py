"""目标适配器包：L2 Agent、L3 Workflow 与离线 Mock 目标。"""

from __future__ import annotations

from eval_flywheel.runner.targets.agent import AgentTarget
from eval_flywheel.runner.targets.base import (
    BaseTarget,
    TargetError,
    TargetResponse,
    TargetTimeoutError,
    TargetUnavailableError,
)
from eval_flywheel.runner.targets.mock import MockResponse, MockTarget
from eval_flywheel.runner.targets.workflow import WorkflowTarget

__all__ = [
    "AgentTarget",
    "BaseTarget",
    "MockResponse",
    "MockTarget",
    "TargetError",
    "TargetResponse",
    "TargetTimeoutError",
    "TargetUnavailableError",
    "WorkflowTarget",
]
