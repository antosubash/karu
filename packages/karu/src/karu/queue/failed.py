"""A failed job, as code outside the queue reads it."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from karu.queue._failed_fmt import error_message
from karu.queue.contracts import UNREADABLE_JOB, JobEnvelope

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
    job_name: str = ""
    """The name of the job, or an empty text if the stored one can't be read."""

    arguments: Mapping[str, Any] = field(default_factory=dict[str, Any])

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> FailedJob:
        """Read what a driver stored."""
        name, arguments, failed_at = "", dict[str, Any](), None
        with suppress(ValueError, TypeError, KeyError, AttributeError):
            # The rest stays out: it has log attributes that are hidden for a reason.
            envelope = JobEnvelope.from_json(str(record["payload"]))
            if envelope.job_name != UNREADABLE_JOB:
                name, arguments = envelope.job_name, envelope.payload
        with suppress(ValueError, TypeError, KeyError, OverflowError, OSError):
            failed_at = datetime.fromtimestamp(float(record["failed_at"]), tz=UTC)
        return cls(
            uuid=str(record.get("uuid", "")),
            connection=str(record.get("connection", "")),
            queue=str(record.get("queue", "")),
            exception=str(record.get("exception", "")),
            failed_at=failed_at,
            job_name=name,
            arguments=arguments,
        )

    @property
    def error(self) -> str:
        """The error without its traceback, such as ``ValueError: no such invoice``."""
        return error_message(self.exception)
