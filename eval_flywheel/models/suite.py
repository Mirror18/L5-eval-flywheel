"""套件模型：定义评测套件、目标配置、维度权重与门禁阈值。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from eval_flywheel.models.case import EvalCase, TaskCategory

KNOWN_DIMENSIONS = frozenset({"tool", "task", "citation", "judge"})
KNOWN_CATEGORIES = frozenset(category.value for category in TaskCategory)


class TargetConfig(BaseModel):
    """被测目标配置（L2 Agent / L3 Workflow / 离线 Mock）。"""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["agent", "workflow", "mock"] = Field(default="agent", description="目标类型")
    url: str | None = Field(default=None, description="目标服务地址")
    workflow_id: str | None = Field(default=None, description="workflow 目标的流程 ID")
    model: str | None = Field(default=None, description="指定被测模型名称")
    timeout_s: float | None = Field(default=None, gt=0.0, description="单用例超时秒数")
    retries: int = Field(default=1, ge=0, le=10, description="失败重试次数")
    mock_mode: str | None = Field(default=None, description="mock 目标模式（oracle/empty/baseline）")


class ScoringWeights(BaseModel):
    """四维评分权重配比（必须归一化到 1.0）。"""

    model_config = ConfigDict(extra="forbid")

    tool: float = Field(default=0.35, ge=0.0, le=1.0)
    task: float = Field(default=0.35, ge=0.0, le=1.0)
    citation: float = Field(default=0.10, ge=0.0, le=1.0)
    judge: float = Field(default=0.20, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _check_sum(self) -> ScoringWeights:
        total = self.tool + self.task + self.citation + self.judge
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"权重之和必须为 1.0，当前为 {total}")
        return self

    def as_dict(self) -> dict[str, float]:
        """返回标准顺序的权重映射。"""
        return {
            "tool": self.tool,
            "task": self.task,
            "citation": self.citation,
            "judge": self.judge,
        }


class ThresholdConfig(BaseModel):
    """门禁阈值配置：总分阈值、关键分类通过率阈值与基线退化容忍度。"""

    model_config = ConfigDict(extra="forbid")

    min_total_score: float = Field(default=0.80, ge=0.0, le=1.0)
    min_dimension_scores: dict[str, float] = Field(default_factory=dict)
    critical_categories: dict[str, float] = Field(default_factory=dict)
    case_pass_score: float = Field(default=0.60, ge=0.0, le=1.0)
    require_critical_pass: bool = Field(default=True)
    max_total_drop: float = Field(default=0.02, ge=0.0, le=1.0)
    max_dimension_drop: float = Field(default=0.05, ge=0.0, le=1.0)

    @field_validator("min_dimension_scores")
    @classmethod
    def _validate_dimension_keys(cls, value: dict[str, float]) -> dict[str, float]:
        for key, score in value.items():
            if key not in KNOWN_DIMENSIONS:
                raise ValueError(
                    f"min_dimension_scores 存在未知维度 {key!r}，允许值: {sorted(KNOWN_DIMENSIONS)}"
                )
            if not 0.0 <= score <= 1.0:
                raise ValueError(f"维度 {key} 阈值必须在 [0,1] 内: {score}")
        return value

    @field_validator("critical_categories")
    @classmethod
    def _validate_category_keys(cls, value: dict[str, float]) -> dict[str, float]:
        for key, rate in value.items():
            if key not in KNOWN_CATEGORIES:
                raise ValueError(
                    f"critical_categories 存在未知分类 {key!r}，允许值: {sorted(KNOWN_CATEGORIES)}"
                )
            if not 0.0 <= rate <= 1.0:
                raise ValueError(f"分类 {key} 通过率阈值必须在 [0,1] 内: {rate}")
        return value


class EvalSuite(BaseModel):
    """评测套件：用例列表 + 目标配置 + 权重 + 门禁阈值。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    version: str = Field(default="1.0", min_length=1)
    description: str = Field(default="")
    target: TargetConfig = Field(default_factory=TargetConfig)
    weights: ScoringWeights = Field(default_factory=ScoringWeights)
    thresholds: ThresholdConfig = Field(default_factory=ThresholdConfig)
    cases: list[EvalCase] = Field(min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("cases")
    @classmethod
    def _unique_case_ids(cls, cases: list[EvalCase]) -> list[EvalCase]:
        seen: set[str] = set()
        for case in cases:
            if case.id in seen:
                raise ValueError(f"用例 id 重复: {case.id}")
            seen.add(case.id)
        return cases

    @model_validator(mode="after")
    def _check_critical_categories_exist(self) -> EvalSuite:
        present = {case.category.value for case in self.cases}
        for category in self.thresholds.critical_categories:
            if category not in present:
                raise ValueError(f"critical_categories 配置了套件中不存在的分类: {category}")
        return self

    @classmethod
    def from_yaml_text(cls, text: str) -> EvalSuite:
        """从 YAML 文本严格解析评测套件。"""
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ValueError(f"suite YAML 解析失败: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("suite YAML 顶层必须是映射对象")
        return cls.model_validate(data)

    @classmethod
    def from_yaml(cls, path: str | Path) -> EvalSuite:
        """从 YAML 文件读取并严格解析评测套件。"""
        file_path = Path(path)
        try:
            text = file_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"无法读取 suite 文件 {file_path}: {exc}") from exc
        return cls.from_yaml_text(text)

    def to_dict(self) -> dict[str, Any]:
        """导出可无损回灌的 JSON 兼容字典。"""
        return self.model_dump(mode="json")
