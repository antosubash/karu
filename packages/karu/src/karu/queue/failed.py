"""A failed job, as code outside the queue reads it."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from karu.queue._failed_fmt import error_message
from karu.queue.contracts import JobEnvelope

__all__ = ["FailedJob"]


@dataclass(frozen=True, slots=True)
class FailedJob:
    """A job that failed for good, with its error."""

    uuid: str
    """Names this failure, for ``retry_failed()`` and ``forget_failed()``."""

    connection: str
    queue: str
    exception: str
    """The whole traceback."""

    failed_at: datetime | None
    envelope: JobEnvelope | None
    """The job with its arguments, or None if the stored one can't be read."""

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> FailedJob:
        """Read what a driver stored."""
        envelope = failed_at = None
        with suppress(ValueError, TypeError, KeyError, AttributeError):
            envelope = JobEnvelope.from_json(str(record["payload"]))
        with suppress(ValueError, TypeError, KeyError, OverflowError, OSError):
            failed_at = datetime.fromtimestamp(float(record["failed_at"]), tz=UTC)
        return cls(
            uuid=str(record.get("uuid", "")),
            connection=str(record.get("connection", "")),
            queue=str(record.get("queue", "")),
            exception=str(record.get("exception", "")),
            failed_at=failed_at,
            envelope=envelope,
        )

    @property
    def job_name(self) -> str:
        """The name of the job, or an empty text if the stored one can't be read."""
        return self.envelope.job_name if self.envelope else ""

    @property
    def error(self) -> str:
        """The error without its traceback, such as ``ValueError: no such invoice``."""
        return error_message(self.exception)
