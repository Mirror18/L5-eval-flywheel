"""轻量 HTTP 报表服务（标准库 http.server，无额外依赖）：供管理后台拉取评测报告与基线 Diff。

端点：
  GET  /healthz
  GET  /reports                     报告目录列表（含摘要指标）
  GET  /reports/latest              最新 report.json
  GET  /reports/{name}              指定报告目录的 report.json
  GET  /baseline                    当前基线 report.json（不存在返回 {baseline: null}）
  GET  /baseline/diff?current=...   当前报告相对基线的差异（ComparisonDiff）
  POST /baseline/promote            把最新（或指定）报告固化发布为系统基线
"""
from __future__ import annotations

import json
import os
import shutil
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from eval_flywheel.reporter.baseline import BaselineComparator


def _summary(payload: dict[str, Any]) -> dict[str, Any]:
    summary = payload.get("summary") or {}
    gate = payload.get("gate") or {}
    return {
        "suite_name": payload.get("suite_name"),
        "suite_version": payload.get("suite_version"),
        "generated_at": payload.get("generated_at"),
        "target": payload.get("target"),
        "total_score": summary.get("total_score"),
        "pass_rate": summary.get("pass_rate"),
        "total_cases": summary.get("total_cases"),
        "passed_cases": summary.get("passed_cases"),
        "failed_cases": summary.get("failed_cases"),
        "gate_passed": gate.get("passed") if isinstance(gate, dict) else None,
    }


def list_reports(reports_dir: Path) -> list[dict[str, Any]]:
    """扫描 reports_dir 下所有包含 report.json 的子目录，按修改时间倒序。"""
    entries: list[dict[str, Any]] = []
    if not reports_dir.is_dir():
        return entries
    for report_json in sorted(reports_dir.glob("*/report.json")):
        try:
            payload = json.loads(report_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        entries.append(
            {
                "name": report_json.parent.name,
                "path": str(report_json),
                "modified_at": datetime.fromtimestamp(
                    report_json.stat().st_mtime, timezone.utc
                ).strftime("%Y-%m-%dT%H:%M:%SZ"),
                **_summary(payload),
            }
        )
    entries.sort(key=lambda item: item["modified_at"], reverse=True)
    return entries


def find_latest_report_path(reports_dir: Path) -> Path | None:
    """定位最新报告：优先 reports_dir/latest/report.json，否则按 mtime 取最新。"""
    preferred = reports_dir / "latest" / "report.json"
    if preferred.is_file():
        return preferred
    candidates = [
        p for p in reports_dir.glob("*/report.json") if p.is_file()
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def load_report_file(path: Path | None) -> dict[str, Any] | None:
    """读取 report.json 原文（保留全部字段供前端渲染）。"""
    if path is None or not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def resolve_report_path(reports_dir: Path, name: str) -> Path | None:
    """安全解析报告目录名（禁止路径穿越）。"""
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        return None
    path = reports_dir / name / "report.json"
    return path if path.is_file() else None


def promote_baseline(reports_dir: Path, baseline_path: Path, source: str = "latest") -> dict[str, Any]:
    """把指定/最新报告复制为系统基线，返回固化信息。"""
    if source == "latest":
        src = find_latest_report_path(reports_dir)
    else:
        src = resolve_report_path(reports_dir, source)
    if src is None or not src.is_file():
        raise FileNotFoundError(f"未找到报告: {source}")
    payload = json.loads(src.read_text(encoding="utf-8"))
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, baseline_path)
    return {
        "baseline": str(baseline_path),
        "source": str(src),
        "promoted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        **_summary(payload),
    }


def compute_diff(reports_dir: Path, baseline_path: Path, current: str = "latest") -> dict[str, Any] | None:
    """计算 current 报告相对基线的 ComparisonDiff；缺任一端返回 None。"""
    if current == "latest":
        current_path = find_latest_report_path(reports_dir)
    else:
        current_path = resolve_report_path(reports_dir, current)
    if current_path is None or not baseline_path.is_file():
        return None
    try:
        cur = BaselineComparator.load_report(current_path)
        base = BaselineComparator.load_report(baseline_path)
    except ValueError:
        return None
    return BaselineComparator().compare(cur, base).model_dump(mode="json")


class ReportHTTPService:
    """把报表目录与基线路径封装为请求处理器（便于测试复用）。"""

    def __init__(self, reports_dir: Path, baseline_path: Path) -> None:
        self.reports_dir = Path(reports_dir)
        self.baseline_path = Path(baseline_path)

    def handle_get(self, path: str, query: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
        if path == "/healthz":
            return 200, {"status": "ok", "layer": "L5"}
        if path == "/reports":
            return 200, {"reports": list_reports(self.reports_dir), "reports_dir": str(self.reports_dir)}
        if path == "/reports/latest":
            payload = load_report_file(find_latest_report_path(self.reports_dir))
            if payload is None:
                return 404, {"error": {"message": "暂无评测报告", "code": "report_not_found"}}
            return 200, payload
        if path.startswith("/reports/") and path.count("/") == 2:
            name = path[len("/reports/"):]
            payload = load_report_file(resolve_report_path(self.reports_dir, name))
            if payload is None:
                return 404, {"error": {"message": f"报告不存在: {name}", "code": "report_not_found"}}
            return 200, payload
        if path == "/baseline":
            payload = load_report_file(self.baseline_path)
            if payload is None:
                available = [
                    p.name
                    for p in sorted((self.baseline_path.parent).glob("*.json"))
                ] if self.baseline_path.parent.is_dir() else []
                return 200, {
                    "baseline": None,
                    "path": str(self.baseline_path),
                    "available": available,
                }
            return 200, {"baseline": payload, "path": str(self.baseline_path), **_summary(payload)}
        if path == "/baseline/diff":
            current = (query.get("current") or ["latest"])[0]
            diff = compute_diff(self.reports_dir, self.baseline_path, current)
            if diff is None:
                return 404, {
                    "error": {
                        "message": "缺少基线或当前报告，无法计算 Diff",
                        "code": "diff_unavailable",
                    }
                }
            return 200, {"current": current, "baseline": str(self.baseline_path), "diff": diff}
        return 404, {"error": {"message": f"未知路径: {path}", "code": "not_found"}}

    def handle_post(self, path: str, body: Any) -> tuple[int, dict[str, Any]]:
        if path == "/baseline/promote":
            source = "latest"
            if isinstance(body, dict) and isinstance(body.get("report"), str):
                source = body["report"]
            try:
                return 200, promote_baseline(self.reports_dir, self.baseline_path, source)
            except FileNotFoundError as exc:
                return 404, {"error": {"message": str(exc), "code": "report_not_found"}}
        return 404, {"error": {"message": f"未知路径: {path}", "code": "not_found"}}


def make_handler(service: ReportHTTPService) -> type[BaseHTTPRequestHandler]:
    """构造绑定到 service 的 BaseHTTPRequestHandler 子类。"""

    class Handler(BaseHTTPRequestHandler):
        server_version = "aicoding-l5/0.1"

        def _cors(self) -> None:
            # 微服务模式（AICODING_CORS_STANDALONE=false）下 CORS 收口到 api-gateway
            if os.environ.get("AICODING_CORS_STANDALONE", "true").lower() == "false":
                return
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

        def _send(self, status: int, payload: dict[str, Any]) -> None:
            trace_id = "tr_" + uuid.uuid4().hex[:16]
            # 独立运行兼容包络视图；微服务模式由 api-gateway 统一归一（此处不再依赖 platform_bridge.envelope）
            if status >= 400:
                err = payload.get("error", {}) if isinstance(payload, dict) else {}
                code = str(err.get("code") or "not_found").upper()
                wrapped = {
                    "code": 40400 if status == 404 else status * 100,
                    "message": err.get("message") or "服务错误",
                    "error": {"type": "not_found" if status == 404 else "internal_error", "code": code, "details": []},
                    "data": None,
                    "trace_id": trace_id,
                }
            else:
                wrapped = {"code": 0, "message": "ok", "data": payload, "trace_id": trace_id}
            raw = json.dumps(wrapped, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Trace-Id", trace_id)
            self._cors()
            self.end_headers()
            self.wfile.write(raw)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(204)
            self._cors()
            self.end_headers()

        _metrics_requests = 0

        def _send_prometheus(self) -> None:
            type(self)._metrics_requests += 1
            body = (
                "# HELP aicoding_l5_up L5 report service up\n"
                "# TYPE aicoding_l5_up gauge\n"
                "aicoding_l5_up 1\n"
                "# HELP aicoding_l5_requests_total L5 HTTP GET requests\n"
                "# TYPE aicoding_l5_requests_total counter\n"
                f"aicoding_l5_requests_total {type(self)._metrics_requests}\n"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/metrics":
                self._send_prometheus()
                return
            status, payload = service.handle_get(parsed.path, parse_qs(parsed.query))
            self._send(status, payload)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            body: Any = None
            if length > 0:
                raw = self.rfile.read(min(length, 1_000_000))
                try:
                    body = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    body = None
            status, payload = service.handle_post(parsed.path, body)
            self._send(status, payload)

        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
            return

    return Handler


def serve_reports(
    host: str = "127.0.0.1",
    port: int = 8500,
    reports_dir: str | Path = "./reports",
    baseline_path: str | Path = "./baselines/current_baseline.json",
) -> None:
    """启动轻量报表 HTTP 服务（阻塞）。"""
    import sys
    from pathlib import Path as _Path
    _root = str(_Path(__file__).resolve().parents[2])
    if _root not in sys.path: sys.path.insert(0, _root)
    from platform_bridge.log_config import configure_logging
    configure_logging("L5", "l5-eval")
    service = ReportHTTPService(Path(reports_dir), Path(baseline_path))
    server = ThreadingHTTPServer((host, port), make_handler(service))
    print(f"[INFO] L5 eval report service on http://{host}:{port} (reports={reports_dir})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:  # pragma: no cover - 手动停止
        pass
    finally:
        server.server_close()


__all__ = [
    "ReportHTTPService",
    "list_reports",
    "find_latest_report_path",
    "load_report_file",
    "resolve_report_path",
    "promote_baseline",
    "compute_diff",
    "serve_reports",
    "make_handler",
]
