"""JSON 报告导出器：将 EvalReport 序列化为规范化机器可读 JSON 文件。"""

from __future__ import annotations

import json
from pathlib import Path

from eval_flywheel.models.report import EvalReport


class JsonReporter:
    """EvalReport → `report.json` 导出器。"""

    def render(self, report: EvalReport) -> str:
        """返回格式化 JSON 文本（UTF-8 非转义、缩进 2）。"""
        return json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n"

    def export(self, report: EvalReport, output_path: str | Path) -> Path:
        """写出 JSON 报告；`output_path` 无 `.json` 后缀时视为目录并写入 `report.json`。"""
        path = Path(output_path)
        if path.suffix.lower() != ".json":
            path = path / "report.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.render(report), encoding="utf-8")
        return path
