"""Trace 模型：映射全栈 JSONL Trace 事件并构建 Span 调用树。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

TRACE_KINDS = frozenset(
    {"llm", "tool", "agent_run", "workflow_step", "workflow_run", "approval", "eval"}
)


class TraceEvent(BaseModel):
    """单条符合父仓库契约的 JSONL Trace 事件（固定 15 字段）。"""

    model_config = ConfigDict(extra="ignore")

    ts: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    span_id: str = Field(min_length=1)
    parent_id: str | None = Field(default=None)
    layer: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    name: str = Field(min_length=1)
    model: str | None = Field(default=None)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cost_usd: float = Field(default=0.0, ge=0.0)
    latency_ms: float = Field(default=0.0, ge=0.0)
    status: str = Field(default="ok")
    error: str | None = Field(default=None)
    attrs: dict[str, Any] = Field(default_factory=dict)

    @field_validator("kind")
    @classmethod
    def _validate_kind(cls, value: str) -> str:
        if value not in TRACE_KINDS:
            raise ValueError(f"非法 Trace kind: {value!r}，允许值: {sorted(TRACE_KINDS)}")
        return value


class TraceSpan(BaseModel):
    """Trace 调用树节点：事件 + 子 Span 列表。"""

    model_config = ConfigDict(extra="forbid")

    event: TraceEvent
    children: list[TraceSpan] = Field(default_factory=list)


TraceSpan.model_rebuild()


def _creates_cycle(
    parent_of: dict[str, str | None], span_id: str, proposed_parent: str
) -> bool:
    """判断把 span_id 挂到 proposed_parent 下是否会形成环。"""
    cursor: str | None = proposed_parent
    visited: set[str] = set()
    while cursor is not None:
        if cursor == span_id:
            return True
        if cursor in visited:
            return True
        visited.add(cursor)
        cursor = parent_of.get(cursor)
    return False


class TraceTree(BaseModel):
    """按 trace_id 还原的完整 Span 调用树。"""

    model_config = ConfigDict(extra="forbid")

    trace_id: str
    roots: list[TraceSpan] = Field(default_factory=list)

    @classmethod
    def build(cls, trace_id: str, events: list[TraceEvent]) -> TraceTree:
        """从事件列表构建调用树；孤儿/环/自引用节点安全降级为根节点。"""
        matching = [event for event in events if event.trace_id == trace_id]
        matching.sort(key=lambda event: (event.ts, event.span_id))

        spans: dict[str, TraceSpan] = {}
        for event in matching:
            if event.span_id not in spans:
                spans[event.span_id] = TraceSpan(event=event)

        parent_of: dict[str, str | None] = {}
        for span_id, span in spans.items():
            parent_id = span.event.parent_id
            if parent_id and parent_id in spans and parent_id != span_id:
                parent_of[span_id] = parent_id
            else:
                parent_of[span_id] = None

        roots: list[TraceSpan] = []
        for span_id in sorted(spans, key=lambda sid: (spans[sid].event.ts, sid)):
            span = spans[span_id]
            parent_id = parent_of.get(span_id)
            if parent_id is None:
                roots.append(span)
                continue
            if _creates_cycle(parent_of, span_id, parent_id):
                parent_of[span_id] = None
                roots.append(span)
                continue
            parent_span = spans[parent_id]
            parent_span.children.append(span)
        return cls(trace_id=trace_id, roots=roots)

    def iter_spans(self) -> list[TraceSpan]:
        """按深度优先顺序返回全部 Span。"""

        def _walk(spans: list[TraceSpan]) -> list[TraceSpan]:
            collected: list[TraceSpan] = []
            for span in spans:
                collected.append(span)
                collected.extend(_walk(span.children))
            return collected

        return _walk(self.roots)

    def events(self) -> list[TraceEvent]:
        """按深度优先顺序返回全部事件。"""
        return [span.event for span in self.iter_spans()]

    def spans_by_kind(self, kind: str) -> list[TraceSpan]:
        """按事件 kind 过滤 Span。"""
        return [span for span in self.iter_spans() if span.event.kind == kind]

    def tool_names(self) -> list[str]:
        """按出现顺序返回所有工具 Span 的 name。"""
        return [span.event.name for span in self.spans_by_kind("tool")]

    def has_errors(self) -> bool:
        """是否存在非 ok 状态或携带 error 的事件。"""
        return any(
            span.event.status != "ok" or span.event.error is not None
            for span in self.iter_spans()
        )

    @property
    def total_cost_usd(self) -> float:
        """整条链路累计成本（USD）。"""
        return sum(span.event.cost_usd for span in self.iter_spans())

    @property
    def total_latency_ms(self) -> float:
        """根 Span 耗时之和（毫秒），作为链路总耗时估算。"""
        return sum(root.event.latency_ms for root in self.roots)
