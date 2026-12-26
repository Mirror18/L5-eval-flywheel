"""运行结果模型：单用例执行结果、工具调用记录、Token 用量与评分明细。"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator


class TokenUsage(BaseModel):
    """Token 用量统计。"""

    model_config = ConfigDict(extra="ignore")

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total_tokens(self) -> int:
        """输入与输出 Token 总数。"""
        return self.input_tokens + self.output_tokens


class ToolCall(BaseModel):
    """一次工具调用的规范化记录。"""

    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)
    call_id: str | None = Field(default=None)
    result: str | None = Field(default=None)
    is_error: bool = Field(default=False)

    @field_validator("arguments", mode="before")
    @classmethod
    def _coerce_arguments(cls, value: object) -> dict[str, Any]:
        if value is None:
            return {}
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return {}
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                return {"raw": value}
            if isinstance(parsed, dict):
                return parsed
            return {"value": parsed}
        return {"value": value}


class ScoreDetail(BaseModel):
    """评分器输出的单维度原始结果。"""

    model_config = ConfigDict(extra="forbid")

    dimension: str = Field(min_length=1)
    score: float = Field(ge=0.0, le=1.0)
    passed: bool
    reason: str = Field(default="")
    metrics: dict[str, Any] = Field(default_factory=dict)
    failure_tags: list[str] = Field(default_factory=list)


class SubScore(ScoreDetail):
    """写入用例结果的评分项（附带归一化后的有效权重）。"""

    weight: float = Field(ge=0.0, le=1.0)


class CaseResult(BaseModel):
    """单条用例的完整评测执行结果。"""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    case_name: str
    category: str
    critical: bool = Field(default=False)
    task: str = Field(default="")
    trace_id: str
    passed: bool
    total_score: float = Field(ge=0.0, le=1.0)
    sub_scores: list[SubScore] = Field(default_factory=list)
    latency_ms: float = Field(default=0.0, ge=0.0)
    cost_usd: float = Field(default=0.0, ge=0.0)
    tool_calls: list[ToolCall] = Field(default_factory=list)
    final_answer: str = Field(default="")
    usage: TokenUsage = Field(default_factory=TokenUsage)
    error: str | None = Field(default=None)
    failure_tags: list[str] = Field(default_factory=list)
    retries: int = Field(default=0, ge=0)
    trace_found: bool = Field(default=False)

    def sub_score_map(self) -> dict[str, SubScore]:
        """按维度索引评分项。"""
        return {item.dimension: item for item in self.sub_scores}
