"""Core queue exceptions, envelope, events, protocols, and middleware."""

from __future__ import annotations

import hashlib
import json
import traceback
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol, runtime_checkable

from karu._internal.checks import positive_seconds
from karu._internal.clock import clock_timestamp
from karu._internal.errors import KaruError
from karu._internal.json import decode_json, encode_json_str
from karu._internal.strings import escape_redis_glob

DEFAULT_UNIQUE_FOR_SECONDS: float = 3600.0
UNREADABLE_JOB = "karu.queue.unreadable"

__all__ = [
    "DEFAULT_UNIQUE_FOR_SECONDS",
    "BulkPusher",
    "Driver",
    "Failer",
    "Job",
    "JobEnvelope",
    "JobFailed",
    "JobMiddleware",
    "JobProcessed",
    "JobProcessing",
    "JobReleasedError",
    "JobTimeoutError",
    "NextJobMiddleware",
    "QueueCounts",
    "QueueError",
    "Renewer",
    "Sizer",
    "UnknownJobError",
    "UnknownListenerError",
    "decode_reserved",
    "escape_redis_glob",
    "failed_record",
    "format_job_exception",
    "job_cache_key",
    "make_receipt",
    "now_ts",
    "runs_inline",
    "split_receipt",
    "validate_unique_for",
]


class QueueError(KaruError):
    """Base exception for all Karu queue errors."""


class UnknownJobError(QueueError):
    """Raised when a job name is not registered in the QueueManager allowlist."""


class UnknownListenerError(UnknownJobError):
    """Raised when a worker's code has no such queued listener, or no such event."""


class JobTimeoutError(QueueError):
    """Raised when a job exceeds its configured execution timeout."""


class JobReleasedError(QueueError):
    """Control-flow signal raised by job middleware to release a job back to the queue."""

    def __init__(self, delay: float = 1.0, reason: str = "") -> None:
        self.delay = max(0.0, float(delay))
        self.reason = reason
        super().__init__(reason or f"Job released for {self.delay}s.")


def validate_unique_for(seconds: float) -> float:
    """Validate a bounded positive finite TTL for unique-job deduplication locks."""
    return positive_seconds("unique_for", seconds)


now_ts = clock_timestamp


def format_job_exception(exc: BaseException) -> str:
    """Format a failed job exception with traceback as text."""
    return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))


def failed_record(
    envelope: JobEnvelope, exc: BaseException, *, connection: str, failed_at: float
) -> dict[str, Any]:
    """Build the record a driver stores for a permanently failed job."""
    return {
        "uuid": uuid.uuid4().hex,
        "connection": connection,
        "queue": envelope.queue,
        "payload": envelope.to_json(),
        "exception": format_job_exception(exc),
        "failed_at": failed_at,
    }


def decode_reserved(raw: str, *, job_id: str, queue: str, attempts: int) -> JobEnvelope:
    """Decode the stored envelope of a job a driver just reserved.

    A record that can't be decoded must not stop the worker, so it becomes an envelope for a job
    that no registry knows. The worker moves it to the failed jobs, with the record in its payload.
    """
    try:
        return replace(JobEnvelope.from_json(raw), attempts=attempts)
    except (ValueError, TypeError, KeyError, AttributeError):
        return JobEnvelope(
            id=job_id,
            job_name=UNREADABLE_JOB,
            payload={"raw": raw},
            queue=queue,
            attempts=attempts,
        )


def job_cache_key(kind: str, *parts: Any) -> str:
    """Return the cache key of a job's lock or state; ``parts`` are JSON values."""
    raw = json.dumps(parts, sort_keys=True)
    return f"karu:q:{kind}:{hashlib.sha256(raw.encode('utf-8')).hexdigest()}"


def make_receipt(*parts: object) -> str:
    """Join receipt components with ':' separators."""
    return ":".join(str(part) for part in parts)


def split_receipt(receipt_id: str, count: int, *, label: str = "receipt_id") -> tuple[str, ...]:
    """Split a colon-delimited receipt from the right into ``count`` non-empty parts."""
    parts = receipt_id.rsplit(":", count - 1) if count > 1 else [receipt_id]
    if len(parts) != count or any(not part for part in parts):
        raise ValueError(f"Invalid {label}: {receipt_id!r}.")
    return tuple(parts)


@runtime_checkable
class Job(Protocol):
    """Protocol implemented by Karu queue jobs."""

    async def handle(self) -> Any: ...


@dataclass(frozen=True, slots=True)
class JobEnvelope:
    """JSON-only immutable envelope transporting a serialized job through a queue driver."""

    id: str
    job_name: str
    payload: dict[str, Any]
    queue: str = "default"
    attempts: int = 0
    max_tries: int = 3
    backoff: tuple[float, ...] = (1.0, 5.0, 30.0)
    timeout: float = 60.0
    available_at: float = 0.0
    created_at: float = 0.0
    unique_key: str | None = None
    unique_owner: str | None = None
    unique_for: float = DEFAULT_UNIQUE_FOR_SECONDS
    chain: tuple[dict[str, Any], ...] = ()
    chain_id: str | None = None
    batch_id: str | None = None
    hidden_log_attrs: tuple[tuple[str, Any], ...] = ()
    chain_catch: tuple[dict[str, Any], ...] = ()
    debounce_key: str | None = None
    locale: str | None = None
    traceparent: str | None = None
    """The trace that the job continues, as a W3C ``traceparent``."""
    request_id: str | None = None
    """The request that the job was dispatched for, also through other jobs."""
    unknown_since: float | None = None
    """When a worker first took the job and its code didn't know it."""

    def to_dict(self) -> dict[str, Any]:
        """Convert envelope into a strictly JSON-serializable dictionary."""
        return {
            "id": self.id,
            "job_name": self.job_name,
            "payload": self.payload,
            "queue": self.queue,
            "attempts": self.attempts,
            "max_tries": self.max_tries,
            "backoff": list(self.backoff),
            "timeout": self.timeout,
            "available_at": self.available_at,
            "created_at": self.created_at,
            "unique_key": self.unique_key,
            "unique_owner": self.unique_owner,
            "unique_for": self.unique_for,
            "chain": list(self.chain),
            "chain_id": self.chain_id,
            "batch_id": self.batch_id,
            "hidden_log_attrs": [[k, v] for k, v in self.hidden_log_attrs],
            "chain_catch": list(self.chain_catch),
            "debounce_key": self.debounce_key,
            "locale": self.locale,
            "traceparent": self.traceparent,
            "request_id": self.request_id,
            "unknown_since": self.unknown_since,
        }

    def to_json(self) -> str:
        """Encode envelope to JSON string via karu._internal.json."""
        return encode_json_str(self.to_dict())

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> JobEnvelope:
        """Construct a JobEnvelope from a decoded JSON mapping."""
        raw_backoff = data.get("backoff", (1.0, 5.0, 30.0))
        backoff = tuple(float(x) for x in raw_backoff) if isinstance(raw_backoff, Sequence) else ()
        raw_chain = data.get("chain", ())
        chain = tuple(dict(item) for item in raw_chain) if isinstance(raw_chain, Sequence) else ()
        raw_hidden = data.get("hidden_log_attrs", ())
        hidden: list[tuple[str, Any]] = []
        if isinstance(raw_hidden, Sequence):
            for entry in raw_hidden:
                if isinstance(entry, Sequence) and len(entry) == 2:
                    hidden.append((str(entry[0]), entry[1]))
        raw_catch = data.get("chain_catch", ())
        chain_catch = (
            tuple(dict(item) for item in raw_catch if isinstance(item, Mapping))
            if isinstance(raw_catch, Sequence) and not isinstance(raw_catch, str)
            else ()
        )
        payload = data.get("payload")
        if not isinstance(payload, Mapping):
            raise ValueError("JobEnvelope payload must be a mapping.")
        return cls(
            id=str(data["id"]),
            job_name=str(data["job_name"]),
            payload=dict(payload),
            queue=str(data.get("queue", "default")),
            attempts=int(data.get("attempts", 0)),
            max_tries=int(data.get("max_tries", 3)),
            backoff=backoff,
            timeout=float(data.get("timeout", 60.0)),
            available_at=float(data.get("available_at", 0.0)),
            created_at=float(data.get("created_at", 0.0)),
            unique_key=None if data.get("unique_key") is None else str(data["unique_key"]),
            unique_owner=None if data.get("unique_owner") is None else str(data["unique_owner"]),
            unique_for=float(data.get("unique_for", DEFAULT_UNIQUE_FOR_SECONDS)),
            chain=chain,
            chain_id=None if data.get("chain_id") is None else str(data["chain_id"]),
            batch_id=None if data.get("batch_id") is None else str(data["batch_id"]),
            hidden_log_attrs=tuple(hidden),
            chain_catch=chain_catch,
            debounce_key=None if data.get("debounce_key") is None else str(data["debounce_key"]),
            locale=None if data.get("locale") is None else str(data["locale"]),
            traceparent=None if data.get("traceparent") is None else str(data["traceparent"]),
            request_id=None if data.get("request_id") is None else str(data["request_id"]),
            unknown_since=(
                None if data.get("unknown_since") is None else float(data["unknown_since"])
            ),
        )

    @classmethod
    def from_json(cls, raw: str | bytes) -> JobEnvelope:
        """Decode a JSON string/bytes into a JobEnvelope via karu._internal.json."""
        decoded = decode_json(raw)
        if not isinstance(decoded, Mapping):
            raise ValueError("JobEnvelope JSON must decode to an object.")
        return cls.from_dict(decoded)


@dataclass(frozen=True, slots=True)
class JobProcessing:
    """Dispatched right before a job executes."""

    envelope: JobEnvelope
    job: Any


@dataclass(frozen=True, slots=True)
class JobProcessed:
    """Dispatched after a job finishes executing (err is set on failure/release)."""

    envelope: JobEnvelope
    job: Any
    err: BaseException | None = None
    duration_ms: float | None = None


@dataclass(frozen=True, slots=True)
class JobFailed:
    """Dispatched when a job fails permanently (or fails closed as unknown)."""

    envelope: JobEnvelope
    err: BaseException
    duration_ms: float | None = None


@runtime_checkable
class Driver(Protocol):
    """Minimal queue driver contract.

    A reservation lapses when its worker doesn't settle or renew it in time, and then another
    worker gets the job. ``ack`` and ``release`` return False for a lapsed reservation, so that the
    worker leaves the job's chain, batch and unique lock to the new holder.

    A driver whose ``push`` runs the job before it returns sets ``runs_inline = True``. It can't
    keep a job for later, so its jobs are neither retried nor released.
    """

    async def push(self, envelope: JobEnvelope) -> str: ...

    async def pop(self, queues: Sequence[str]) -> tuple[str, JobEnvelope] | None: ...

    async def ack(self, receipt_id: str) -> bool: ...

    async def release(self, receipt_id: str, envelope: JobEnvelope, delay: float = 0.0) -> bool: ...


def runs_inline(driver: Any) -> bool:
    """Whether a push to ``driver`` runs the job before it returns."""
    return bool(getattr(driver, "runs_inline", False))


@runtime_checkable
class BulkPusher(Protocol):
    """Optional bulk-enqueue capability for queue drivers."""

    async def bulk(self, envelopes: Sequence[JobEnvelope]) -> list[str]: ...


@runtime_checkable
class Renewer(Protocol):
    """Optional capability to extend the reservation of a job that is still running."""

    @property
    def retry_after(self) -> float:
        """Seconds until a reservation that isn't renewed lapses."""
        ...

    async def renew(self, receipt_id: str) -> bool:
        """Restart the reservation's ``retry_after``; False when it has already lapsed."""
        ...


@dataclass(frozen=True, slots=True)
class QueueCounts:
    """How many jobs one queue has."""

    waiting: int = 0
    """Jobs that a worker could take now, also those whose worker died."""
    delayed: int = 0
    """Jobs that are due later, such as a delayed job or the next try of one that failed."""
    running: int = 0


@runtime_checkable
class Sizer(Protocol):
    """Optional queue inspection and clear capability.

    ``clear`` deletes waiting jobs and those of dead workers, and returns how many. It leaves jobs
    that are running, which still have to settle their batch, chain and unique lock.

    A driver may also have ``waiting_since()``. For each queue with a job that a worker could take
    now, it returns the time from which the first of them could be taken, in seconds since 1970.
    For a job whose reservation lapsed, that is the time of the lapse.

    A driver may also have ``counts()``, which returns the ``QueueCounts`` of each queue that has
    jobs. ``queue:status`` and ``/metrics`` use it to find the queues.
    """

    async def size(self, queue: str = "default") -> int: ...

    async def clear(self, queue: str = "default") -> int: ...


@runtime_checkable
class Failer(Protocol):
    """Optional failed-job storage capability.

    ``fail`` returns the failed job's UUID, or an empty string for a lapsed reservation.
    ``failed_jobs`` returns the oldest first. A driver that can do so without reading them all may
    also have ``failed_count()``, which ``/metrics`` reports, and ``latest_failed(limit)``, which
    returns the newest first.
    """

    async def fail(
        self,
        receipt_id: str,
        envelope: JobEnvelope,
        exc: BaseException,
        *,
        connection: str = "default",
    ) -> str: ...

    async def failed_jobs(self) -> list[dict[str, Any]]: ...

    async def find_failed(self, uuid: str) -> dict[str, Any] | None: ...

    async def forget_failed(self, uuid: str) -> bool: ...

    async def flush_failed(self) -> int: ...


type NextJobMiddleware = Callable[[], Awaitable[Any]]


@runtime_checkable
class JobMiddleware(Protocol):
    """Middleware wrapping execution of a dequeued job."""

    async def handle(self, job: Any, envelope: JobEnvelope, next: NextJobMiddleware) -> Any: ...
