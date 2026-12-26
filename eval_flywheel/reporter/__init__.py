"""报告包：JSON/Markdown 格式化、基线比对与回归门禁判定。"""

from __future__ import annotations

from eval_flywheel.reporter.baseline import BaselineComparator
from eval_flywheel.reporter.formatter_json import JsonReporter
from eval_flywheel.reporter.formatter_md import MarkdownReporter
from eval_flywheel.reporter.gate import RegressionGate

__all__ = [
    "BaselineComparator",
    "JsonReporter",
    "MarkdownReporter",
    "RegressionGate",
]
