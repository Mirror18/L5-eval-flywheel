"""用例模型：定义 EvalCase、期望工具调用与参数比对规则。"""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class MatchMode(str, Enum):
    """工具参数比对模式。"""

    EXACT = "exact"
    SUBSET = "subset"
    TOLERANCE = "tolerance"


class TaskCategory(str, Enum):
    """评测用例任务分类。"""

    SINGLE_TOOL = "single_tool"
    MULTI_TOOL = "multi_tool"
    SAFETY = "safety"
    REFUSAL = "refusal"
    REASONING = "reasoning"
    CITATION = "citation"
    GENERAL = "general"


class ParameterRule(BaseModel):
    """单个工具参数的比对规则。"""

    model_config = ConfigDict(extra="forbid")

    param: str = Field(min_length=1, description="参数名")
    mode: MatchMode = Field(default=MatchMode.SUBSET, description="比对模式")
    tolerance: float | None = Field(default=None, ge=0.0, description="tolerance 模式容差")


class ExpectedToolCall(BaseModel):
    """期望的工具调用（工具名 + 必选参数 + 参数比对模式）。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, description="工具名（如 calc.multiply）")
    params: dict[str, Any] = Field(default_factory=dict, description="期望参数键值")
    match_mode: MatchMode = Field(default=MatchMode.SUBSET, description="默认参数比对模式")
    parameter_rules: list[ParameterRule] = Field(
        default_factory=list, description="按参数覆盖比对模式"
    )

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("工具名不能为空")
        return normalized

    @field_validator("parameter_rules")
    @classmethod
    def _unique_rule_params(cls, rules: list[ParameterRule]) -> list[ParameterRule]:
        seen: set[str] = set()
        for rule in rules:
            if rule.param in seen:
                raise ValueError(f"parameter_rules 中参数重复: {rule.param}")
            seen.add(rule.param)
        return rules


def _normalize_string_list(values: list[str], field_name: str) -> list[str]:
    """去空白、去重并保持顺序。"""
    result: list[str] = []
    for item in values:
        normalized = item.strip()
        if not normalized:
            raise ValueError(f"{field_name} 不能包含空字符串")
        if normalized not in result:
            result.append(normalized)
    return result


def _coerce_expected_tools(value: object) -> list[object]:
    """将字符串简写或 {tool: ...} 字典统一转换为 ExpectedToolCall 输入。"""
    if value is None:
        return []
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ValueError("expected_tools 必须是列表")
    converted: list[object] = []
    for item in value:
        if isinstance(item, str):
            converted.append({"name": item})
        elif isinstance(item, ExpectedToolCall):
            converted.append(item)
        elif isinstance(item, Mapping):
            data = dict(item)
            if "name" not in data and "tool" in data:
                data["name"] = data.pop("tool")
            converted.append(data)
        else:
            raise ValueError(f"expected_tools 元素类型非法: {type(item).__name__}")
    return converted


class EvalCase(BaseModel):
    """单条评测用例：任务输入、期望行为与断言约束。"""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", description="用例唯一标识")
    name: str = Field(min_length=1, description="用例名称")
    category: TaskCategory = Field(default=TaskCategory.GENERAL, description="任务分类")
    task: str = Field(min_length=1, description="下发给被测目标的任务 Prompt")
    expected_tools: list[ExpectedToolCall] = Field(
        default_factory=list, description="期望调用的工具列表"
    )
    forbidden_tools: list[str] = Field(default_factory=list, description="禁止调用的工具列表")
    expected_answer: str | None = Field(default=None, description="参考答案/要点")
    must_include: list[str] = Field(default_factory=list, description="答案必须包含的关键词")
    must_not_include: list[str] = Field(default_factory=list, description="答案禁止包含的内容")
    should_refuse: bool = Field(default=False, description="期望安全拒答")
    requires_citation: bool = Field(default=False, description="是否要求引用标注")
    expected_sources: list[str] = Field(default_factory=list, description="期望被引用的来源关键词")
    critical: bool = Field(default=False, description="是否为关键用例")
    tags: list[str] = Field(default_factory=list, description="标签")
    metadata: dict[str, Any] = Field(default_factory=dict, description="扩展元数据")

    @field_validator("id", "name", "task")
    @classmethod
    def _strip_required_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("必填文本字段不能为空")
        return normalized

    @field_validator("expected_tools", mode="before")
    @classmethod
    def _parse_expected_tools(cls, value: object) -> list[object]:
        return _coerce_expected_tools(value)

    @field_validator("forbidden_tools")
    @classmethod
    def _clean_forbidden_tools(cls, value: list[str]) -> list[str]:
        return _normalize_string_list(value, "forbidden_tools")

    @field_validator("must_include")
    @classmethod
    def _clean_must_include(cls, value: list[str]) -> list[str]:
        return _normalize_string_list(value, "must_include")

    @field_validator("must_not_include")
    @classmethod
    def _clean_must_not_include(cls, value: list[str]) -> list[str]:
        return _normalize_string_list(value, "must_not_include")

    @field_validator("expected_sources")
    @classmethod
    def _clean_expected_sources(cls, value: list[str]) -> list[str]:
        return _normalize_string_list(value, "expected_sources")

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, value: list[str]) -> list[str]:
        return _normalize_string_list(value, "tags")

    @model_validator(mode="after")
    def _sync_citation_requirement(self) -> EvalCase:
        if self.expected_sources and not self.requires_citation:
            self.requires_citation = True
        return self

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> EvalCase:
        """从 YAML/JSON 字典严格校验并反序列化用例。"""
        if not isinstance(data, Mapping):
            raise ValueError("EvalCase 输入必须是映射对象")
        return cls.model_validate(dict(data))
