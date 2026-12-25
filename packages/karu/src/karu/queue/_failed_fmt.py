"""Formatting helpers for `queue:failed` table and JSON output."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from itertools import takewhile
from typing import Any

from karu.queue.contracts import JobEnvelope

__all__ = [
    "error_message",
    "extract_job_name",
    "format_failed_at",
    "format_failed_records",
    "format_failed_table_rows",
    "printable",
]


_HEADER = re.compile(r"(?: *\+ Exception Group )?Traceback \(most recent call last\):$")
_CHAINED = (
    "The above exception was the direct cause of the following exception:",
    "During handling of the above exception, another exception occurred:",
)


def extract_job_name(payload: Any) -> str:
    if not payload:
        return "-"
    try:
        return JobEnvelope.from_json(str(payload)).job_name
    except Exception:
        return "-"


def printable(text: str) -> str:
    """``text`` without control characters, which could rewrite what a terminal shows."""
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) != "Cc")


def error_message(raw: Any) -> str:
    """The error of a stored exception: what follows the frames of its last traceback."""
    lines = [line.rstrip() for line in printable(str(raw or "")).strip().splitlines()]
    # Any other line like this belongs to a message that quotes a traceback.
    starts = [
        i
        for i, line in enumerate(lines)
        if _HEADER.match(line) and (i == 0 or (i > 1 and lines[i - 2] in _CHAINED))
    ]
    if starts:
        after = lines[starts[-1] + 1 :]
        if lines[starts[-1]].lstrip().startswith("+"):  # a group, whose lines are in a frame
            own = takewhile(lambda line: line.startswith(("  | ", "  |")), after)
            after = [line[4:] for line in own]
        first = next((i for i, line in enumerate(after) if line[:1].strip()), None)
        lines = after[first:] if first is not None else lines[-1:]
    return "\n".join(lines).strip() or "-"


def _summarize_exception(raw: Any, max_len: int = 60) -> str:
    summary = error_message(raw).splitlines()[0]
    if len(summary) > max_len:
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
            "exception": error_message(r.get("exception")).splitlines()[0],
            "failed_at": format_failed_at(r.get("failed_at")),
        }
        for r in rows
    ]
