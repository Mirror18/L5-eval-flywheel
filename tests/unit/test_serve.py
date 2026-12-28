"""L5 轻量报表服务测试：报告列表、基线固化、Diff 计算与 HTTP 端到端。"""
from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from eval_flywheel.serve import (
    ReportHTTPService,
    compute_diff,
    list_reports,
    make_handler,
    promote_baseline,
)

BASELINES = Path(__file__).resolve().parents[2] / "baselines"


def _make_report(score: float, case_score: float | None = None) -> dict:
    report = json.loads((BASELINES / "l2_baseline.json").read_text(encoding="utf-8"))
    report["summary"]["total_score"] = score
    report["generated_at"] = "2026-12-27T10:00:00Z"
    if case_score is not None:
        report["case_results"][0]["total_score"] = case_score
    return report


def _write_report(reports_dir: Path, name: str, report: dict) -> Path:
    path = reports_dir / name / "report.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return path


def test_list_reports_latest_promote_and_diff(tmp_path: Path):
    reports_dir = tmp_path / "reports"
    _write_report(reports_dir, "older", _make_report(0.5))
    _write_report(reports_dir, "latest", _make_report(0.9))
    entries = list_reports(reports_dir)
    assert {e["name"] for e in entries} == {"older", "latest"}
    assert all(e["suite_name"] == "standard-l2-suite" for e in entries)

    baseline_path = tmp_path / "baselines" / "current.json"
    promoted = promote_baseline(reports_dir, baseline_path, "older")
    assert promoted["total_score"] == 0.5 and baseline_path.is_file()
    diff = compute_diff(reports_dir, baseline_path, "latest")
    assert diff is not None and diff["delta"] == pytest.approx(0.4)
    assert diff["improved_cases"] == []


def test_report_http_service_endpoints(tmp_path: Path):
    reports_dir = tmp_path / "reports"
    _write_report(reports_dir, "latest", _make_report(0.9, 0.9))
    baseline_path = tmp_path / "baselines" / "current.json"
    service = ReportHTTPService(reports_dir, baseline_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        with httpx.Client(base_url=base, timeout=5.0) as client:
            assert client.get("/healthz").json()["data"]["status"] == "ok"
            reports = client.get("/reports").json()["data"]["reports"]
            assert reports[0]["name"] == "latest"
            latest = client.get("/reports/latest").json()["data"]
            assert latest["summary"]["total_score"] == 0.9
            assert client.get("/reports/missing").status_code == 404
            assert client.get("/baseline/diff").status_code == 404

            promoted = client.post("/baseline/promote", json={"report": "latest"})
            assert promoted.status_code == 200 and promoted.json()["data"]["total_score"] == 0.9
            baseline = client.get("/baseline").json()["data"]
            assert baseline["baseline"]["suite_name"] == "standard-l2-suite"
            diff = client.get("/baseline/diff?current=latest").json()["data"]
            assert diff["diff"]["delta"] == 0.0
            bad = client.get("/reports/../secret")
            assert bad.status_code == 404
    finally:
        server.shutdown()
        server.server_close()
