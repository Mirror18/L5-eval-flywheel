"""目标适配基类与共享结果抽取工具：统一被测目标调用契约。"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from eval_flywheel.models.result import TokenUsage, ToolCall

SUCCESS_STATUSES = frozenset({"ok", "success", "completed", "succeeded", "done"})
PENDING_STATUSES = frozenset({"pending", "queued", "running", "in_progress", "started"})


class TargetError(RuntimeError):
    """目标调用失败（HTTP 错误、响应解析失败、业务错误等）。"""


class TargetTimeoutError(TargetError):
    """目标调用超时（HTTP 超时或轮询超时）。"""


class TargetUnavailableError(TargetError):
    """目标服务不可达（健康检查失败，CLI 以退出码 2 终止）。"""


class TargetResponse(BaseModel):
    """目标适配器返回的规范化结果。"""

    model_config = ConfigDict(extra="forbid")

    final_answer: str = Field(default="")
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: float = Field(default=0.0, ge=0.0)
    cost_usd: float = Field(default=0.0, ge=0.0)
    trace_id: str = Field(default="")
    status: str = Field(default="ok")
    error: str | None = Field(default=None)
    citations: list[str] = Field(default_factory=list)
    model: str | None = Field(default=None)
    run_id: str | None = Field(default=None)
    raw_response: dict[str, Any] = Field(default_factory=dict)


class BaseTarget(ABC):
    """被评测目标抽象协议：所有 L2/L3/Mock 目标实现统一 invoke 契约。"""

    kind: str = "base"

    @abstractmethod
    async def invoke(self, task: str, trace_id: str) -> TargetResponse:
        """执行单条任务并返回规范化结果（网络/解析失败抛 TargetError）。"""

    async def check_health(self) -> bool:
        """执行预检健康检查；不可达时抛 TargetUnavailableError。"""
        return True

    async def aclose(self) -> None:
        """释放目标持有的网络客户端资源。"""
        return None


def is_success_status(status: str | None) -> bool:
    """判断目标状态是否为成功终态。"""
    if status is None:
        return True
    return status.strip().lower() in SUCCESS_STATUSES


def is_pending_status(status: str | None) -> bool:
    """判断目标状态是否需要继续轮询。"""
    if status is None:
        return False
    return status.strip().lower() in PENDING_STATUSES


def api_base_url(url: str) -> str:
    """将服务根地址规范化为以 `/v1` 结尾的 API Base URL。"""
    base = url.strip().rstrip("/")
    if not base:
        raise ValueError("目标 URL 不能为空")
    if not base.startswith(("http://", "https://")):
        raise ValueError(f"目标 URL 必须以 http:// 或 https:// 开头: {url!r}")
    if base.endswith("/v1"):
        return base
    return f"{base}/v1"


def health_url(url: str) -> str:
    """由服务地址推导 `/healthz` 健康检查地址。"""
    root = url.strip().rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    return f"{root}/healthz"


def _to_int(value: object, default: int = 0) -> int:
    if value is None:
        return default
    try:
        numeric = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(0, numeric)


def _to_float(value: object, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        numeric = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(0.0, numeric)


def parse_usage(usage: object, data: dict[str, Any] | None = None) -> TokenUsage:
    """从响应 usage 字典抽取 Token 用量，兼容 input/prompt 与 output/completion 两套命名。"""
    source: dict[str, Any] = usage if isinstance(usage, dict) else {}
    payload: dict[str, Any] = data or {}
    input_raw = source.get("input_tokens", source.get("prompt_tokens"))
    if input_raw is None:
        input_raw = payload.get("input_tokens", payload.get("prompt_tokens", 0))
    output_raw = source.get("output_tokens", source.get("completion_tokens"))
    if output_raw is None:
        output_raw = payload.get("output_tokens", payload.get("completion_tokens", 0))
    return TokenUsage(
        input_tokens=_to_int(input_raw),
        output_tokens=_to_int(output_raw),
    )


def parse_tool_calls(raw: object) -> list[ToolCall]:
    """把多形态工具调用响应（OpenAI function 格式、L2 扁平格式）规范化为 ToolCall 列表。"""
    if raw is None or not isinstance(raw, list):
        return []
    calls: list[ToolCall] = []
    for item in raw:
        if isinstance(item, ToolCall):
            calls.append(item)
            continue
        if isinstance(item, str):
            name = item.strip()
            if name:
                calls.append(ToolCall(name=name))
            continue
        if not isinstance(item, dict):
            continue
        function = item.get("function")
        if isinstance(function, dict):
            name = function.get("name") or item.get("name")
            arguments = function.get("arguments", item.get("arguments"))
            call_id = item.get("id") or item.get("call_id")
            result_text = item.get("result") or item.get("result_text")
            is_error = bool(item.get("is_error", False) or item.get("denied", False))
            if not name:
                continue
            calls.append(
                ToolCall(
                    name=str(name),
                    arguments=arguments if arguments is not None else {},
                    call_id=str(call_id) if call_id is not None else None,
                    result=str(result_text) if result_text is not None else None,
                    is_error=is_error,
                )
            )
            continue

        name = item.get("name")
        if not name:
            tool = item.get("tool")
            server = item.get("server")
            if tool and server:
                name = f"{server}.{tool}"
            elif tool:
                name = str(tool)
        if not name:
            continue
        arguments = item.get("arguments")
        if arguments is None and "params" in item:
            arguments = item.get("params")
        call_id = item.get("call_id") or item.get("id") or item.get("tool_call_id")
        result_raw = item.get("result")
        if result_raw is None:
            result_raw = item.get("result_text")
        if isinstance(result_raw, dict):
            result_text = json.dumps(result_raw, ensure_ascii=False)
        elif result_raw is None:
            result_text = None
        else:
            result_text = str(result_raw)
        is_error = bool(item.get("is_error", False) or item.get("denied", False))
        calls.append(
            ToolCall(
                name=str(name),
                arguments=arguments if arguments is not None else {},
                call_id=str(call_id) if call_id is not None else None,
                result=result_text,
                is_error=is_error,
            )
        )
    return calls


def parse_citations(raw: object) -> list[str]:
    """抽取引用来源列表（支持字符串列表或含 url/title/id 的字典列表）。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        return [text] if text else []
    if not isinstance(raw, list):
        return []
    sources: list[str] = []
    for item in raw:
        text = ""
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            for key in ("url", "title", "source", "path", "id", "name"):
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    text = value.strip()
                    break
            if not text:
                text = json.dumps(item, ensure_ascii=False, sort_keys=True)
        elif item is not None:
            text = str(item).strip()
        if text and text not in sources:
            sources.append(text)
    return sources


def extract_citations(data: dict[str, Any]) -> list[str]:
    """从响应顶层 citations/sources/references 字段合并抽取引用来源。"""
    merged: list[str] = []
    for key in ("citations", "sources", "references"):
        for item in parse_citations(data.get(key)):
            if item not in merged:
                merged.append(item)
    return merged


def extract_final_answer(data: dict[str, Any]) -> str:
    """从响应常见答案字段中抽取最终回答文本。"""
    for key in ("final_answer", "answer", "output", "result", "text", "content"):
        if key not in data:
            continue
        value = data[key]
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, (int, float, bool)):
            return str(value)
        if isinstance(value, dict):
            nested = extract_final_answer(value)
            if nested:
                return nested
    return ""


def extract_error_text(value: object) -> str | None:
    """把 error 字段规范化为字符串（字典转 JSON）。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)
