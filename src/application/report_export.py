"""Bounded interview-report export (Capstone P4 / bounded A9, §23/§24).

Serialises an OWNED, already-stored interview report to Markdown or versioned JSON. It
NEVER re-runs the LLM, invents fields, or exposes internal state (system prompts,
chain-of-thought, checkpoint payloads, provider secrets). Ownership is enforced by the
caller (the repository read is user-scoped); a foreign/unknown id yields None.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from html import escape
from typing import Any

__all__ = ["EXPORT_SCHEMA_VERSION", "build_json_export", "build_markdown_export", "build_workspace_report_view"]

EXPORT_SCHEMA_VERSION = 1


def _configuration(detail: dict) -> Mapping[str, Any]:
    config = detail.get("configuration")
    return config if isinstance(config, Mapping) else {}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _items(value: object) -> list[str]:
    # Never stringify nested model data into a download or a shared report.
    return [item for item in value if _text(item)] if isinstance(value, list) else []


def _score(body: dict) -> int | float | None:
    # Current field first, then the two historical spellings. Zero is a score.
    for key in ("overall_readiness_score", "overall_score", "readiness_score"):
        score = body.get(key)
        if type(score) in (int, float) and 0 <= score <= 100:
            return score
    return None


def _evaluation_summary(answer: object) -> str | None:
    evaluation = answer.get("evaluation") if isinstance(answer, dict) else None
    if not isinstance(evaluation, dict):
        return None
    if summary := _text(evaluation.get("summary")):
        return summary

    # AnswerEvaluation has no summary. Limit v1 to stored, customer-facing
    # feedback, without the answer, example answer, metrics or raw evaluation.
    lines = []
    for key, label in (("strengths", "Strengths"), ("improvement_areas", "Improvements")):
        if items := _items(evaluation.get(key)):
            lines.append(f"{label}: {'; '.join(items)}")
    return "\n".join(lines) or None


def _report_overview(detail: dict) -> dict:
    record = detail.get("report")
    report = record.get("report") if isinstance(record, dict) else None
    body = report if isinstance(report, dict) else {}
    return {
        "overall_score": _score(body),
        "summary": _text(body.get("performance_summary")) or _text(body.get("summary")),
        "strengths": _items(body.get("strongest_competencies")) or _items(body.get("strengths")),
        "focus_areas": (
            _items(body.get("development_priorities"))
            or _items(body.get("focus_areas"))
            or _items(body.get("priorities"))
        ),
    }


def build_workspace_report_view(detail: dict) -> dict:
    """Workspace VIEW consents cover the role and report overview only."""
    return {"target_role": _text(_configuration(detail).get("target_role")), **_report_overview(detail)}


def build_json_export(detail: dict) -> dict:
    """Versioned owner download, including customer-facing feedback for each question."""
    config = _configuration(detail)
    return {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "report_id": detail.get("id"),
        "created_at": detail.get("created_at"),
        "ended_at": detail.get("ended_at"),
        "target_role": _text(config.get("target_role")),
        "interview_type": (
            ", ".join(_items(config.get("interview_types")))
            or _text(config.get("interview_type"))
            or _text(detail.get("mode"))
        ),
        **_report_overview(detail),
        "questions": [
            {
                "position": q.get("position"),
                "question": _text(q.get("canonical_question")),
                "question_type": _text(q.get("question_type")),
                "evaluation_summary": _evaluation_summary(q.get("answer")),
            }
            for q in (detail.get("questions") or [])
        ],
    }


_MARKDOWN_ESCAPES = str.maketrans({ch: "\\" + ch for ch in "\\[]`*_~#|"})


def _markdown_text(text: str, *, inline: bool = False) -> str:
    """Keep headings and list items on one line. Escape block syntax on every prose line."""
    lines = []
    for raw in text.splitlines():
        # Indentation can start a code block. Escape stored text before adding our own markup.
        line = escape(raw.strip(), quote=False).translate(_MARKDOWN_ESCAPES)
        if line.startswith(("-", "+", "=")):
            line = "\\" + line
        line = re.sub(r"^([0-9]{1,9})([.)])(?=\s|$)", r"\1\\\2", line)
        lines.append(line)
    return " ".join(filter(None, lines)) if inline else "\n".join(lines)


def build_markdown_export(detail: dict) -> str:
    data = build_json_export(detail)
    lines: list[str] = []
    lines.append(f"# Interview report — {_markdown_text(data.get('target_role') or 'Practice interview', inline=True)}")
    lines.append("")
    if data.get("created_at"):
        lines.append(f"- **Date:** {_markdown_text(data['created_at'], inline=True)}")
    if data.get("interview_type"):
        lines.append(f"- **Type:** {_markdown_text(data['interview_type'], inline=True)}")
    if data.get("overall_score") is not None:
        lines.append(f"- **Overall score:** {data['overall_score']}")
    lines.append("")
    if data.get("summary"):
        lines.append("## Summary")
        lines.append(_markdown_text(data["summary"]))
        lines.append("")
    if data.get("strengths"):
        lines.append("## Strengths")
        for s in data["strengths"]:
            lines.append(f"- {_markdown_text(s, inline=True)}")
        lines.append("")
    if data.get("focus_areas"):
        lines.append("## Focus areas")
        for f in data["focus_areas"]:
            lines.append(f"- {_markdown_text(f, inline=True)}")
        lines.append("")
    if data.get("questions"):
        lines.append("## Questions")
        # History returns questions in order. Only the human-readable headings
        # are one-based; JSON keeps the exact positions of current and older rows.
        for number, q in enumerate(data["questions"], start=1):
            lines.append(f"### {number}. {_markdown_text(q['question'] or '', inline=True)}".rstrip())
            if q.get("evaluation_summary"):
                lines.append(_markdown_text(q["evaluation_summary"]))
            lines.append("")
    return "\n".join(lines).strip() + "\n"
