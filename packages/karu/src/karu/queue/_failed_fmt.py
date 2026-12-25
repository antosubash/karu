"""Formatting helpers for `queue:failed` table and JSON output."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from datetime import datetime
from itertools import takewhile
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from karu.queue.failed import FailedJob

__all__ = [
    "error_message",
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


def printable(text: str) -> str:
    """``text`` without control characters, which could rewrite what a terminal shows."""
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) != "Cc")


def _unwrap_group(lines: list[str]) -> list[str]:
    own = takewhile(lambda line: line.startswith(("  | ", "  |")), lines)
    return [line[4:] for line in own]


def _is_chain_boundary(lines: list[str], index: int) -> bool:
    return (
        not lines[index]
        and index + 3 < len(lines)
        and lines[index + 1] in _CHAINED
        and not lines[index + 2]
    )


def _extract_block(block: list[str]) -> list[str]:
    first_line = block[0]
    if _HEADER.match(first_line):
        after = block[1:]
        if first_line.lstrip().startswith("+"):  # a group, whose lines are in a frame
            after = _unwrap_group(after)
        first = next((i for i, line in enumerate(after) if line[:1].strip()), None)
        return after[first:] if first is not None else block[-1:]
    if first_line.startswith(("  | ", "  |")):
        return _unwrap_group(block)
    return block


def error_message(raw: Any) -> str:
    """The error of a stored exception: what follows the frames of its last traceback."""
    lines = [line.rstrip() for line in printable(str(raw or "")).splitlines()]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    if not lines:
        return "-"

    start = 0
    i = 0
    n = len(lines)
    while i < n:
        if i == start and _HEADER.match(lines[i]):
            is_group = lines[i].lstrip().startswith("+")
            i += 1
            if is_group:
                while i < n and (lines[i].startswith("  ") or not lines[i]):
                    if _is_chain_boundary(lines, i):
                        break
                    i += 1
            else:
                while i < n and not lines[i][:1].strip():
                    i += 1
        elif i == start and lines[i].startswith(("  | ", "  |")):
            while i < n and (lines[i].startswith("  ") or not lines[i]):
                if _is_chain_boundary(lines, i):
                    break
                i += 1

        # Once a message quotes a traceback, any chained header inside it belongs to that quote.
        quoted = False
        while i < n:
            if not quoted and _is_chain_boundary(lines, i):
                start = i + 3
                i = start
                break
            if "Traceback (most recent call last):" in lines[i]:
                quoted = True
            i += 1

    return "\n".join(_extract_block(lines[start:])).strip() or "-"


def _summarize_exception(raw: Any, max_len: int = 60) -> str:
    summary = error_message(raw).splitlines()[0]
    if len(summary) > max_len:
        return summary[: max_len - 1] + "…"
    return summary


def format_failed_at(failed_at: datetime | None) -> str:
    return "-" if failed_at is None else failed_at.strftime("%Y-%m-%d %H:%M:%SZ")


def format_failed_table_rows(jobs: Sequence[FailedJob]) -> list[tuple[str, ...]]:
    """Build display tuples for `queue:failed` Rich table output."""
    return [
        (
            job.uuid,
            job.job_name or "-",
            job.connection,
            job.queue,
            _summarize_exception(job.exception),
            format_failed_at(job.failed_at),
        )
        for job in jobs
    ]


def format_failed_records(jobs: Sequence[FailedJob]) -> list[dict[str, Any]]:
    """Build structured JSON-serializable dicts for `queue:failed --json`."""
    return [
        {
            "uuid": job.uuid,
            "job": job.job_name or "-",
            "job_id": job.job_id,
            "attempts": job.attempts,
            "request_id": job.request_id,
            "connection": job.connection,
            "queue": job.queue,
            "exception": job.error.splitlines()[0],
            "failed_at": format_failed_at(job.failed_at),
        }
        for job in jobs
    ]
