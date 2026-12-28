"""L3 工作流目标适配器：触发工作流运行并轮询聚合步骤输出。"""

from __future__ import annotations


def _unwrap_payload(data):
    """兼容统一包络与旧版原生响应（独立进程/部署场景无需额外 PYTHONPATH）。"""
    if isinstance(data, dict) and {"code", "message", "data", "trace_id"}.issubset(data.keys()):
        return data["data"]
    return data

import asyncio
import time
from typing import Any
from urllib.parse import quote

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
    parse_citations,
    parse_tool_calls,
    parse_usage,
)

TERMINAL_STATUSES = frozenset(
    {"completed", "failed", "cancelled", "canceled", "error", "ok", "success", "succeeded"}
)
SUSPENDED_STATUSES = frozenset({"suspended", "waiting_approval"})


def _nested_output(step: dict[str, Any]) -> dict[str, Any]:
    """抽取步骤输出字典（兼容 output_json / output / result.output 嵌套）。"""
    raw = step.get("output_json")
    if not isinstance(raw, dict):
        raw = step.get("output") if isinstance(step.get("output"), dict) else {}
    nested = raw.get("output")
    if isinstance(nested, dict):
        merged = dict(nested)
        for key, value in raw.items():
            if key != "output" and key not in merged:
                merged[key] = value
        return merged
    return raw


class WorkflowTarget(BaseTarget):
    """L3 工作流编排引擎适配器。"""

    kind = "workflow"

    def __init__(
        self,
        base_url: str,
        workflow_id: str,
        *,
        timeout_s: float = 30.0,
        poll_interval_s: float = 0.5,
        max_polls: int = 120,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if timeout_s <= 0:
            raise ValueError("timeout_s 必须大于 0")
        if not workflow_id or not workflow_id.strip():
            raise ValueError("workflow_id 不能为空")
        self.base_url = base_url.strip()
        self.workflow_id = workflow_id.strip()
        self._api_base = api_base_url(base_url)
        self._timeout_s = timeout_s
        self._poll_interval_s = max(0.0, poll_interval_s)
        self._max_polls = max(0, max_polls)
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
                method, url, json=json_body, headers=headers, timeout=self._timeout_s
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
        trigger_url = (
            f"{self._api_base}/workflows/{quote(self.workflow_id, safe='')}/runs"
        )
        trigger = await self._request_json(
            "POST",
            trigger_url,
            trace_id=trace_id,
            json_body={"inputs": {"task": task}, "trace_id": trace_id},
        )
        run_id = trigger.get("run_id")
        if not run_id:
            raise TargetError(f"触发工作流未返回 run_id: {trigger}")
        run_id_str = str(run_id)
        effective_trace_id = str(trigger.get("trace_id") or trace_id)

        detail: dict[str, Any] = dict(trigger)
        run_block = detail.get("run") if isinstance(detail.get("run"), dict) else detail
        status_raw = str(run_block.get("status", "")).strip().lower()
        if status_raw in TERMINAL_STATUSES and "steps" not in detail:
            # L3 触发接口只返回摘要（run_id / status / trace_id），即使已到终态
            # 也需要拉一次详情拿 steps / output_json，否则答案与工具调用会为空。
            detail = await self._request_json(
                "GET", f"{self._api_base}/runs/{run_id_str}", trace_id=effective_trace_id
            )
            run_block = detail.get("run") if isinstance(detail.get("run"), dict) else detail
            status_raw = str(run_block.get("status", "")).strip().lower()
        polls = 0
        while status_raw not in TERMINAL_STATUSES and polls < self._max_polls:
            if status_raw in SUSPENDED_STATUSES:
                break
            if self._poll_interval_s > 0:
                await asyncio.sleep(self._poll_interval_s)
            detail = await self._request_json(
                "GET", f"{self._api_base}/runs/{run_id_str}", trace_id=effective_trace_id
            )
            run_block = detail.get("run") if isinstance(detail.get("run"), dict) else detail
            status_raw = str(run_block.get("status", "")).strip().lower()
            polls += 1
        if status_raw not in TERMINAL_STATUSES and status_raw not in SUSPENDED_STATUSES:
            raise TargetTimeoutError(
                f"Workflow run 轮询超时（max_polls={self._max_polls}, run_id={run_id_str}）"
            )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return self._parse_detail(
            detail, run_id=run_id_str, trace_id=effective_trace_id, elapsed_ms=elapsed_ms
        )

    def _parse_detail(
        self,
        detail: dict[str, Any],
        *,
        run_id: str,
        trace_id: str,
        elapsed_ms: float,
    ) -> TargetResponse:
        run_block = detail.get("run") if isinstance(detail.get("run"), dict) else detail
        steps_raw = detail.get("steps")
        steps: list[dict[str, Any]] = (
            [step for step in steps_raw if isinstance(step, dict)]
            if isinstance(steps_raw, list)
            else []
        )
        status_raw = str(run_block.get("status", "")).strip().lower()
        error = extract_error_text(run_block.get("error"))
        if status_raw in SUSPENDED_STATUSES:
            error = error or "工作流处于等待人工审批状态（SUSPENDED），无法自动完成评测"
        elif not is_success_status(status_raw) and status_raw not in {"failed", "cancelled", "canceled"}:
            error = error or f"Workflow run 返回非成功状态: {status_raw}"
        elif status_raw in {"failed", "cancelled", "canceled"} and error is None:
            error = f"Workflow run 状态: {status_raw}"

        final_answer = extract_final_answer(run_block)
        if not final_answer:
            for step in reversed(steps):
                output = _nested_output(step)
                answer = extract_final_answer(output)
                if answer:
                    final_answer = answer
                    break

        tool_calls = []
        citations: list[str] = []
        for step in steps:
            output = _nested_output(step)
            tool_calls.extend(parse_tool_calls(output.get("tool_calls")))
            nested_usage_citations = extract_citations(output)
            for item in nested_usage_citations:
                if item not in citations:
                    citations.append(item)
            if str(step.get("step_type", "")).lower() == "tool":
                tool_name = output.get("tool") or output.get("name")
                if not tool_name and step.get("step_id"):
                    tool_name = str(step["step_id"])
                if tool_name:
                    result_value = output.get("result") or output.get("result_text")
                    input_args = step.get("input_json")
                    tool_calls.append(
                        {
                            "name": str(tool_name),
                            "arguments": input_args if isinstance(input_args, dict) else {},
                            "result": str(result_value) if result_value is not None else None,
                        }
                    )
        parsed_calls = parse_tool_calls(tool_calls) if tool_calls else []

        input_tokens = 0
        output_tokens = 0
        for step in steps:
            output = _nested_output(step)
            usage_raw = output.get("usage")
            if isinstance(usage_raw, dict):
                usage = parse_usage(usage_raw)
                input_tokens += usage.input_tokens
                output_tokens += usage.output_tokens
            elif "input_tokens" in output or "output_tokens" in output:
                usage = parse_usage(output)
                input_tokens += usage.input_tokens
                output_tokens += usage.output_tokens

        for item in extract_citations(run_block):
            if item not in citations:
                citations.append(item)

        report_status = status_raw or "ok"
        if report_status == "completed":
            report_status = "ok"
        latency_raw = run_block.get("latency_ms")
        latency_ms = elapsed_ms
        if isinstance(latency_raw, (int, float)) and latency_raw > 0:
            latency_ms = float(latency_raw)
        return TargetResponse(
            final_answer=final_answer,
            tool_calls=parsed_calls,
            usage=parse_usage({"input_tokens": input_tokens, "output_tokens": output_tokens}),
            latency_ms=round(latency_ms, 3),
            cost_usd=0.0,
            trace_id=str(run_block.get("trace_id") or trace_id),
            status=report_status,
            error=error,
            citations=citations,
            model=None,
            run_id=run_id,
            raw_response=detail,
        )

    async def check_health(self) -> bool:
        url = health_url(self.base_url)
        try:
            response = await self._client.get(url, timeout=min(self._timeout_s, 5.0))
        except httpx.HTTPError as exc:
            raise TargetUnavailableError(f"L3 工作流引擎健康检查失败 ({url}): {exc}") from exc
        if response.status_code != 200:
            raise TargetUnavailableError(
                f"L3 工作流引擎健康检查返回 HTTP {response.status_code}: {url}"
            )
        return True

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
