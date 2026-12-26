"""引用评分器：校验答案中的 [n] 引用标注是否存在对应来源并匹配期望来源。"""

from __future__ import annotations

import re

from eval_flywheel.models.case import EvalCase
from eval_flywheel.models.result import ScoreDetail
from eval_flywheel.models.trace import TraceTree
from eval_flywheel.runner.targets.base import (
    TargetResponse,
    extract_citations,
    parse_citations,
)
from eval_flywheel.scorers.base import BaseScorer

MARKER_RE = re.compile(r"\[(\d+)\]")
REF_LINE_RE = re.compile(r"^\s*\[(\d+)\]\s*(.+?)\s*$")


def _extract_markers(answer: str) -> list[int]:
    """提取正文中的 [n] 标注（排除参考来源列表行），按首次出现顺序去重。"""
    body_lines = [
        line for line in answer.splitlines() if not REF_LINE_RE.match(line)
    ]
    body = "\n".join(body_lines)
    markers: list[int] = []
    for match in MARKER_RE.finditer(body):
        index = int(match.group(1))
        if index not in markers:
            markers.append(index)
    return markers


def _extract_reference_lines(answer: str) -> dict[int, str]:
    refs: dict[int, str] = {}
    for line in answer.splitlines():
        match = REF_LINE_RE.match(line)
        if not match:
            continue
        index = int(match.group(1))
        text = match.group(2).strip()
        if text and index not in refs:
            refs[index] = text
    return refs


def _trace_sources(trace: TraceTree | None) -> list[str]:
    if trace is None:
        return []
    collected: list[str] = []
    for event in trace.events():
        for key in ("citations", "sources", "references"):
            for item in parse_citations(event.attrs.get(key)):
                if item not in collected:
                    collected.append(item)
    return collected


class CitationScorer(BaseScorer):
    """引用准确性评分器。"""

    dimension = "citation"
    pass_threshold = 0.80

    async def score(
        self,
        case: EvalCase,
        response: TargetResponse,
        trace: TraceTree | None,
    ) -> ScoreDetail:
        answer = response.final_answer
        markers = _extract_markers(answer)
        sources: dict[int, str] = {}
        # 1) response.citations / trace sources 按 1-based 序号作为可用来源表
        available = list(response.citations)
        for item in _trace_sources(trace):
            if item not in available:
                available.append(item)
        for index, text in enumerate(available, start=1):
            if text and text.strip():
                sources[index] = text.strip()
        # 2) 答案内的参考来源列表行优先覆盖同序号文本
        for index, text in _extract_reference_lines(answer).items():
            sources[index] = text

        dangling = [index for index in markers if index not in sources]

        if not case.requires_citation and not markers:
            return ScoreDetail(
                dimension=self.dimension,
                score=1.0,
                passed=True,
                reason="未要求引用且回答未包含引用标注",
                metrics={
                    "mode": "not_required",
                    "markers": [],
                    "valid_markers": [],
                    "dangling_markers": [],
                    "sources_count": len(sources),
                },
                failure_tags=[],
            )

        if not case.requires_citation:
            validity = (len(markers) - len(dangling)) / len(markers)
            tags = ["dangling_citation"] if dangling else []
            return ScoreDetail(
                dimension=self.dimension,
                score=round(validity, 6),
                passed=not dangling and validity >= self.pass_threshold,
                reason=(
                    f"引用标注 {len(markers)} 个，悬空 {dangling}"
                    if dangling
                    else "可选引用标注全部有效"
                ),
                metrics={
                    "mode": "optional",
                    "markers": markers,
                    "valid_markers": [m for m in markers if m not in dangling],
                    "dangling_markers": dangling,
                    "sources_count": len(sources),
                    "validity": round(validity, 6),
                },
                failure_tags=tags,
            )

        # requires_citation = True
        if not markers:
            return ScoreDetail(
                dimension=self.dimension,
                score=0.0,
                passed=False,
                reason="用例要求引用标注，但回答未包含任何 [n] 引用",
                metrics={
                    "mode": "required",
                    "markers": [],
                    "valid_markers": [],
                    "dangling_markers": [],
                    "sources_count": len(sources),
                    "validity": 0.0,
                    "source_coverage": 0.0,
                    "expected_sources": list(case.expected_sources),
                    "matched_sources": [],
                    "unmatched_sources": list(case.expected_sources),
                },
                failure_tags=["missing_citation"],
            )

        valid_markers = [index for index in markers if index not in dangling]
        validity = len(valid_markers) / len(markers)
        cited_texts = [sources[index] for index in valid_markers]
        expected_sources = list(case.expected_sources)
        matched_sources: list[str] = []
        unmatched_sources: list[str] = []
        for expected_source in expected_sources:
            needle = expected_source.casefold()
            if any(needle in text.casefold() for text in cited_texts):
                matched_sources.append(expected_source)
            else:
                unmatched_sources.append(expected_source)
        if expected_sources:
            source_coverage = len(matched_sources) / len(expected_sources)
            score = validity * (0.4 + 0.6 * source_coverage)
        else:
            source_coverage = 1.0
            score = validity

        tags: list[str] = []
        if dangling:
            tags.append("dangling_citation")
        if unmatched_sources:
            tags.append("citation_source_mismatch")
        passed = (
            not dangling
            and not unmatched_sources
            and score >= self.pass_threshold
        )
        reason_parts = [
            f"有效引用 {len(valid_markers)}/{len(markers)}",
            f"来源覆盖率={source_coverage:.3f}",
        ]
        if dangling:
            reason_parts.append(f"悬空引用: {dangling}")
        if unmatched_sources:
            reason_parts.append(f"未匹配期望来源: {unmatched_sources}")
        return ScoreDetail(
            dimension=self.dimension,
            score=round(max(0.0, min(1.0, score)), 6),
            passed=passed,
            reason="；".join(reason_parts),
            metrics={
                "mode": "required",
                "markers": markers,
                "valid_markers": valid_markers,
                "dangling_markers": dangling,
                "sources_count": len(sources),
                "validity": round(validity, 6),
                "source_coverage": round(source_coverage, 6),
                "expected_sources": expected_sources,
                "matched_sources": matched_sources,
                "unmatched_sources": unmatched_sources,
            },
            failure_tags=tags,
        )
