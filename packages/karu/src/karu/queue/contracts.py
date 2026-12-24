"""Core queue exceptions, envelope, events, protocols, and middleware."""

from __future__ import annotations

import math
import traceback
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from karu._internal.clock import clock_timestamp
from karu._internal.errors import KaruError
from karu._internal.json import decode_json, encode_json_str
from karu._internal.strings import escape_redis_glob

DEFAULT_UNIQUE_FOR_SECONDS: float = 3600.0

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
    "QueueError",
    "Sizer",
    "UnknownJobError",
    "escape_redis_glob",
    "format_job_exception",
    "make_receipt",
    "now_ts",
    "split_receipt",
    "validate_unique_for",
]


class QueueError(KaruError):
    """Base exception for all Karu queue errors."""


class UnknownJobError(QueueError):
    """Raised when a job name is not registered in the QueueManager allowlist."""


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
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise ValueError(f"unique_for must be a positive finite number, got {seconds!r}.")
    value = float(seconds)
    if math.isnan(value) or math.isinf(value) or value <= 0.0:
        raise ValueError(f"unique_for must be a positive finite number, got {seconds!r}.")
    return value


now_ts = clock_timestamp


def format_job_exception(exc: BaseException) -> str:
    """Format a failed job exception with traceback as text."""
    return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))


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
    chain: tuple[dict[str, Any], ...] = ()
    chain_id: str | None = None
    batch_id: str | None = None
    hidden_log_attrs: tuple[tuple[str, Any], ...] = ()
    chain_catch: tuple[dict[str, Any], ...] = ()
    debounce_key: str | None = None
    locale: str | None = None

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
            "chain": list(self.chain),
            "chain_id": self.chain_id,
            "batch_id": self.batch_id,
            "hidden_log_attrs": [[k, v] for k, v in self.hidden_log_attrs],
            "chain_catch": list(self.chain_catch),
            "debounce_key": self.debounce_key,
            "locale": self.locale,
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
            chain=chain,
            chain_id=None if data.get("chain_id") is None else str(data["chain_id"]),
            batch_id=None if data.get("batch_id") is None else str(data["batch_id"]),
            hidden_log_attrs=tuple(hidden),
            chain_catch=chain_catch,
            debounce_key=None if data.get("debounce_key") is None else str(data["debounce_key"]),
            locale=None if data.get("locale") is None else str(data["locale"]),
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


@dataclass(frozen=True, slots=True)
class JobFailed:
    """Dispatched when a job fails permanently (or fails closed as unknown)."""

    envelope: JobEnvelope
    err: BaseException


@runtime_checkable
class Driver(Protocol):
    """Minimal queue driver contract."""

    async def push(self, envelope: JobEnvelope) -> str: ...

    async def pop(self, queues: Sequence[str]) -> tuple[str, JobEnvelope] | None: ...

    async def ack(self, receipt_id: str) -> None: ...

    async def release(self, receipt_id: str, envelope: JobEnvelope, delay: float = 0.0) -> None: ...


@runtime_checkable
class BulkPusher(Protocol):
    """Optional bulk-enqueue capability for queue drivers."""

    async def bulk(self, envelopes: Sequence[JobEnvelope]) -> list[str]: ...


@runtime_checkable
class Sizer(Protocol):
    """Optional queue inspection and clear capability."""

    async def size(self, queue: str = "default") -> int: ...

    async def clear(self, queue: str = "default") -> int: ...


@runtime_checkable
class Failer(Protocol):
    """Optional failed-job storage capability."""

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
