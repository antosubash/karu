"""A failed job, as code outside the queue reads it."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any

from karu.log.scrubber import scrub_value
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
    job_id: str = ""
    """The ``job_id`` of the log lines that the job wrote."""

    attempts: int = 0
    request_id: str | None = None
    """The ``request_id`` of the request that the job was dispatched for, if there was one."""

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> FailedJob:
        """Read what a driver stored."""
        job = cls(
            uuid=str(record.get("uuid", "")),
            connection=str(record.get("connection", "")),
            queue=str(record.get("queue", "")),
            exception=str(record.get("exception", "")),
            failed_at=None,
        )
        with suppress(ValueError, TypeError, KeyError, OverflowError, OSError):
            job = replace(job, failed_at=datetime.fromtimestamp(float(record["failed_at"]), tz=UTC))
        with suppress(ValueError, TypeError, KeyError, AttributeError):
            # The rest stays out: it has log attributes that are hidden for a reason.
            envelope = JobEnvelope.from_json(str(record["payload"]))
            if envelope.job_name != UNREADABLE_JOB:
                job = replace(
                    job,
                    job_name=envelope.job_name,
                    arguments=envelope.payload,
                    job_id=envelope.id,
                    attempts=envelope.attempts,
                    request_id=envelope.request_id,
                )
        return job

    @property
    def is_from_karu(self) -> bool:
        """Whether Karu made the job, such as a queued mail, which can have private links in it."""
        return self.job_name.startswith("karu.")

    def without_secrets(self, secret_keys: Collection[str] = ()) -> FailedJob:
        """Return the job as people may see it: redacted as a log line is.

        ``secret_keys`` adds names to the built-in ones; pass the app's ``log_secret_keys``. A job
        that Karu made loses its arguments.
        """
        scrub = partial(scrub_value, extra_secret_keys=secret_keys)
        return replace(
            self,
            arguments={} if self.is_from_karu else scrub(self.arguments),
            exception=scrub(self.exception),
            request_id=self.request_id and scrub(self.request_id, key="request_id"),
        )

    @property
    def error(self) -> str:
        """The error without its traceback, such as ``ValueError: no such invoice``."""
        return error_message(self.exception)
