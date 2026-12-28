"""L2 Agent 目标适配器：调用 POST /v1/runs，透传 X-Trace-Id 并解析运行结果。"""

from __future__ import annotations


def _unwrap_payload(data):
    """兼容统一包络与旧版原生响应（独立进程/部署场景无需额外 PYTHONPATH）。"""
    if isinstance(data, dict) and {"code", "message", "data", "trace_id"}.issubset(data.keys()):
        return data["data"]
    return data

import asyncio
import time
from typing import Any

import httpx

from eval_flywheel.runner.targets.base import (
    BaseTarget,
    TargetError,
    TargetResponse,
    TargetTimeoutError,
    TargetUnavailableError,
    api_base_url,
    extract_citations,
    extract_error_text,
    extract_final_answer,
    health_url,
    is_pending_status,
    is_success_status,
    parse_tool_calls,
    parse_usage,
)


class AgentTarget(BaseTarget):
    """L2 Agent 运行时适配器。"""

    kind = "agent"

    def __init__(
        self,
        base_url: str,
        *,
        timeout_s: float = 30.0,
        poll_interval_s: float = 0.5,
        max_polls: int = 60,
        model: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if timeout_s <= 0:
            raise ValueError("timeout_s 必须大于 0")
        self.base_url = base_url.strip()
        self._api_base = api_base_url(base_url)
        self._timeout_s = timeout_s
        self._poll_interval_s = max(0.0, poll_interval_s)
        self._max_polls = max(0, max_polls)
        self.model = model
        self._owns_client = client is None
        self._client = client if client is not None else httpx.AsyncClient(timeout=timeout_s)

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        trace_id: str,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        headers = {"Content-Type": "application/json", "X-Trace-Id": trace_id}
        try:
            response = await self._client.request(
                method,
                url,
                json=json_body,
                headers=headers,
                timeout=self._timeout_s,
            )
        except httpx.TimeoutException as exc:
            raise TargetTimeoutError(f"调用 {method} {url} 超时: {exc}") from exc
        except httpx.HTTPError as exc:
            raise TargetError(f"调用 {method} {url} 失败: {exc}") from exc
        if response.status_code >= 400:
            body = response.text[:200] if response.text else ""
            raise TargetError(f"{method} {url} 返回 HTTP {response.status_code}: {body}")
        try:
            data = _unwrap_payload(response.json())
        except ValueError as exc:
            raise TargetError(f"{method} {url} 响应不是合法 JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise TargetError(f"{method} {url} 响应顶层必须是 JSON 对象")
        return data

    async def invoke(self, task: str, trace_id: str) -> TargetResponse:
        started = time.perf_counter()
        payload: dict[str, Any] = {"task": task, "trace_id": trace_id}
        if self.model:
            payload["model"] = self.model
        data = await self._request_json(
            "POST", f"{self._api_base}/runs", trace_id=trace_id, json_body=payload
        )
        polls = 0
        while is_pending_status(str(data.get("status", ""))) and polls < self._max_polls:
            run_id = data.get("run_id")
            if not run_id:
                break
            if self._poll_interval_s > 0:
                await asyncio.sleep(self._poll_interval_s)
            data = await self._request_json(
                "GET", f"{self._api_base}/runs/{run_id}", trace_id=trace_id
            )
            polls += 1
        if is_pending_status(str(data.get("status", ""))):
            raise TargetTimeoutError(
                f"Agent run 轮询超时（max_polls={self._max_polls}, run_id={data.get('run_id')}）"
            )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return self._parse_response(data, trace_id=trace_id, elapsed_ms=elapsed_ms)

    def _parse_response(
        self, data: dict[str, Any], *, trace_id: str, elapsed_ms: float
    ) -> TargetResponse:
        status_raw = data.get("status")
        status = str(status_raw).strip().lower() if status_raw is not None else "ok"
        error = extract_error_text(data.get("error"))
        if not is_success_status(status) and error is None:
            error = f"Agent run 返回非成功状态: {status}"
        reported_latency = data.get("latency_ms")
        latency_ms = elapsed_ms
        if isinstance(reported_latency, (int, float)) and reported_latency > 0:
            latency_ms = float(reported_latency)
        cost_raw = data.get("cost_usd")
        cost_usd = float(cost_raw) if isinstance(cost_raw, (int, float)) and cost_raw >= 0 else 0.0
        response_trace_id = data.get("trace_id") or trace_id
        return TargetResponse(
            final_answer=extract_final_answer(data),
            tool_calls=parse_tool_calls(data.get("tool_calls")),
            usage=parse_usage(data.get("usage"), data),
            latency_ms=round(latency_ms, 3),
            cost_usd=cost_usd,
            trace_id=str(response_trace_id),
            status=status,
            error=error,
            citations=extract_citations(data),
            model=str(data["model"]) if data.get("model") is not None else self.model,
            run_id=str(data["run_id"]) if data.get("run_id") is not None else None,
            raw_response=data,
        )

    async def check_health(self) -> bool:
        url = health_url(self.base_url)
        try:
            response = await self._client.get(
                url, timeout=min(self._timeout_s, 5.0)
            )
        except httpx.HTTPError as exc:
            raise TargetUnavailableError(f"L2 Agent 健康检查失败 ({url}): {exc}") from exc
        if response.status_code != 200:
            raise TargetUnavailableError(
                f"L2 Agent 健康检查返回 HTTP {response.status_code}: {url}"
            )
        return True

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
