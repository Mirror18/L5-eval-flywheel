"""评分器基类：定义统一异步评分接口与输出协议别名。"""

from __future__ import annotations

from abc import ABC, abstractmethod

from eval_flywheel.models.case import EvalCase
from eval_flywheel.models.result import ScoreDetail
from eval_flywheel.models.trace import TraceTree
from eval_flywheel.runner.targets.base import TargetResponse

ScorerOutput = ScoreDetail


class BaseScorer(ABC):
    """四维评分器抽象基类。"""

    dimension: str = "base"

    @abstractmethod
    async def score(
        self,
        case: EvalCase,
        response: TargetResponse,
        trace: TraceTree | None,
    ) -> ScoreDetail:
        """对单用例执行结果打分，返回 0..1 的维度得分与判定详情。"""
