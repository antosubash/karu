"""Formatting helpers for `queue:failed` table and JSON output."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from karu.queue.contracts import JobEnvelope

__all__ = [
    "extract_job_name",
    "format_failed_at",
    "format_failed_records",
    "format_failed_table_rows",
]


def extract_job_name(payload: Any) -> str:
    if not payload:
        return "-"
    try:
        return JobEnvelope.from_json(str(payload)).job_name
    except Exception:
        return "-"


def _summarize_exception(raw: Any, max_len: int | None = 60) -> str:
    text = str(raw or "").strip()
    if not text:
        return "-"
    raw_lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    if not raw_lines:
        return "-"
    if raw_lines[0].lstrip().startswith("Traceback ("):
        last_frame = max(
            (i for i, line in enumerate(raw_lines) if line.startswith((" ", "\t"))),
            default=-1,
        )
        summary = (
            raw_lines[last_frame + 1].strip()
            if last_frame + 1 < len(raw_lines)
            else raw_lines[-1].strip()
        )
    else:
        summary = raw_lines[0].strip()
    if max_len is not None and len(summary) > max_len:
        return summary[: max_len - 1] + "…"
    return summary


def format_failed_at(raw: Any) -> str:
    if raw is None or raw == "":
        return "-"
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(float(raw), tz=UTC).strftime("%Y-%m-%d %H:%M:%SZ")
    return str(raw)


def format_failed_table_rows(rows: Sequence[Mapping[str, Any]]) -> list[tuple[str, ...]]:
    """Build display tuples for `queue:failed` Rich table output."""
    return [
        (
            str(r.get("uuid", "")),
            extract_job_name(r.get("payload")),
            str(r.get("connection", "")),
            str(r.get("queue", "")),
            _summarize_exception(r.get("exception")),
            format_failed_at(r.get("failed_at")),
        )
        for r in rows
    ]


def format_failed_records(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Build structured JSON-serializable dicts for `queue:failed --json`."""
    return [
        {
            "uuid": str(r.get("uuid", "")),
            "job": extract_job_name(r.get("payload")),
            "connection": str(r.get("connection", "")),
            "queue": str(r.get("queue", "")),
            "exception": _summarize_exception(r.get("exception"), max_len=None),
            "failed_at": format_failed_at(r.get("failed_at")),
        }
        for r in rows
    ]
