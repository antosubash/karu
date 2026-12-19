"""@job decorator, metadata extraction, and explicit allowlist JobRegistry."""

from __future__ import annotations

import dataclasses
import inspect
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Any, get_type_hints
from uuid import UUID

from karu._internal.json import decode_json, encode_json
from karu.queue.contracts import DEFAULT_UNIQUE_FOR_SECONDS, UnknownJobError, validate_unique_for

__all__ = [
    "FunctionJob",
    "JobRegistry",
    "job",
    "job_name_of",
    "job_options_of",
]


class FunctionJob:
    """Wrapper turning a registered sync/async function into a JSON-serializable Job."""

    __slots__ = ("_fn", "_kwargs")
    __karu_is_function_job__ = True

    def __init__(self, fn: Any, kwargs: Mapping[str, Any]) -> None:
        self._fn = fn
        self._kwargs = dict(kwargs)

    @property
    def fn(self) -> Any:
        return self._fn

    @property
    def kwargs(self) -> dict[str, Any]:
        return dict(self._kwargs)

    def to_payload(self) -> dict[str, Any]:
        return dict(self._kwargs)

    async def handle(self) -> Any:
        result = self._fn(**self._kwargs)
        if inspect.isawaitable(result):
            return await result
        return result


def _wrap_function_job(
    fn: Any,
    *,
    name: str | None = None,
    queue: str = "default",
    tries: int = 3,
    backoff: tuple[float, ...] = (1.0, 5.0, 30.0),
    timeout: float = 60.0,
    unique: bool = False,
    unique_for: float = DEFAULT_UNIQUE_FOR_SECONDS,
    middleware: tuple[Any, ...] = (),
    after_commit: bool = True,
) -> type[FunctionJob]:
    resolved_name = name or f"{fn.__module__}.{fn.__qualname__}"
    attrs: dict[str, Any] = {
        "__module__": fn.__module__,
        "__qualname__": fn.__qualname__,
        "__doc__": fn.__doc__,
        "__karu_job_name__": resolved_name,
        "__karu_job_fn__": staticmethod(fn),
        "queue": queue,
        "tries": int(tries),
        "backoff": tuple(float(x) for x in backoff),
        "timeout": float(timeout),
        "unique": bool(unique),
        "unique_for": validate_unique_for(unique_for),
        "middleware": tuple(middleware),
        "after_commit": bool(after_commit),
    }

    def _init(self: FunctionJob, **kwargs: Any) -> None:
        FunctionJob.__init__(self, fn, kwargs)

    attrs["__init__"] = _init
    return type(fn.__name__, (FunctionJob,), attrs)


def job(
    target: Any = None,
    *,
    name: str | None = None,
    queue: str = "default",
    tries: int = 3,
    backoff: tuple[float, ...] = (1.0, 5.0, 30.0),
    timeout: float = 60.0,
    unique: bool = False,
    unique_for: float = DEFAULT_UNIQUE_FOR_SECONDS,
    middleware: tuple[Any, ...] = (),
    after_commit: bool = True,
) -> Any:
    """Decorate a job class or async/sync function with default queue metadata."""
    validated_unique_for = validate_unique_for(unique_for)

    def decorator(obj: Any) -> Any:
        if inspect.isclass(obj):
            obj.queue = getattr(obj, "queue", queue)
            if name is not None:
                obj.__karu_job_name__ = name
            obj.tries = int(tries) if not hasattr(obj, "tries") or tries != 3 else obj.tries
            obj.backoff = (
                tuple(float(x) for x in backoff)
                if not hasattr(obj, "backoff") or backoff != (1.0, 5.0, 30.0)
                else tuple(float(x) for x in obj.backoff)
            )
            obj.timeout = (
                float(timeout) if not hasattr(obj, "timeout") or timeout != 60.0 else obj.timeout
            )
            obj.unique = bool(unique) if not hasattr(obj, "unique") or unique else bool(obj.unique)
            obj.unique_for = (
                validated_unique_for
                if not hasattr(obj, "unique_for") or unique_for != DEFAULT_UNIQUE_FOR_SECONDS
                else validate_unique_for(obj.unique_for)
            )
            if middleware or not hasattr(obj, "middleware"):
                obj.middleware = tuple(middleware)
            if not hasattr(obj, "after_commit") or not after_commit:
                obj.after_commit = bool(after_commit)
            return obj
        if callable(obj):
            return _wrap_function_job(
                obj,
                name=name,
                queue=queue,
                tries=tries,
                backoff=backoff,
                timeout=timeout,
                unique=unique,
                unique_for=validated_unique_for,
                middleware=middleware,
                after_commit=after_commit,
            )
        raise TypeError(f"@job expects a class or callable, got {type(obj).__name__}.")

    if target is not None:
        return decorator(target)
    return decorator


def job_name_of(job_cls_or_instance: Any) -> str:
    """Return the canonical registry name for a job class, wrapped function, or instance."""
    cls = job_cls_or_instance if inspect.isclass(job_cls_or_instance) else type(job_cls_or_instance)
    explicit = getattr(cls, "__karu_job_name__", None)
    if isinstance(explicit, str) and explicit:
        return explicit
    return f"{cls.__module__}.{cls.__qualname__}"


def job_options_of(job_obj: Any) -> dict[str, Any]:
    """Extract normalized dispatch options from a job instance or class."""
    raw_backoff = getattr(job_obj, "backoff", (1.0, 5.0, 30.0))
    backoff = (
        (float(raw_backoff),)
        if isinstance(raw_backoff, (int, float))
        else tuple(float(x) for x in raw_backoff)
    )
    unique = bool(getattr(job_obj, "unique", False))
    raw_unique_for = getattr(job_obj, "unique_for", DEFAULT_UNIQUE_FOR_SECONDS)
    unique_for = validate_unique_for(raw_unique_for) if unique else DEFAULT_UNIQUE_FOR_SECONDS
    raw_middleware = getattr(job_obj, "middleware", ())
    middleware = tuple(raw_middleware) if isinstance(raw_middleware, (list, tuple)) else ()
    return {
        "queue": str(getattr(job_obj, "queue", "default")),
        "tries": max(1, int(getattr(job_obj, "tries", 3))),
        "backoff": backoff,
        "timeout": float(getattr(job_obj, "timeout", 60.0)),
        "unique": unique,
        "unique_for": unique_for,
        "middleware": middleware,
        "after_commit": bool(getattr(job_obj, "after_commit", True)),
    }


def _json_roundtrip_dict(raw: Mapping[str, Any]) -> dict[str, Any]:
    encoded = encode_json(dict(raw))
    decoded = decode_json(encoded)
    if not isinstance(decoded, dict):
        raise ValueError("Serialized job payload must be a JSON object.")
    return decoded


def _coerce_value(value: Any, hint: Any) -> Any:
    if value is None or hint is None or hint is Any:
        return value
    if hint is datetime and isinstance(value, str):
        return datetime.fromisoformat(value)
    if hint is date and isinstance(value, str):
        return date.fromisoformat(value)
    if hint is UUID and isinstance(value, str):
        return UUID(value)
    if hint is Decimal and isinstance(value, (str, int, float)):
        return Decimal(str(value))
    origin = getattr(hint, "__origin__", None)
    if origin is tuple and isinstance(value, list):
        return tuple(value)
    return value


def _extract_payload(job_obj: Any) -> dict[str, Any]:
    if hasattr(job_obj, "to_payload") and callable(job_obj.to_payload):
        return _json_roundtrip_dict(job_obj.to_payload())
    if dataclasses.is_dataclass(job_obj) and not isinstance(job_obj, type):
        raw = {f.name: getattr(job_obj, f.name) for f in dataclasses.fields(job_obj)}
        return _json_roundtrip_dict(raw)
    if hasattr(job_obj, "__dict__"):
        raw = {k: v for k, v in vars(job_obj).items() if not k.startswith("_") and not callable(v)}
        return _json_roundtrip_dict(raw)
    return {}


def _construct_job(cls: Any, payload: Mapping[str, Any]) -> Any:
    if hasattr(cls, "from_payload") and callable(cls.from_payload):
        return cls.from_payload(dict(payload))
    if dataclasses.is_dataclass(cls):
        try:
            hints = get_type_hints(cls)
        except Exception:
            hints = {}
        kwargs: dict[str, Any] = {}
        for field in dataclasses.fields(cls):
            if field.name in payload:
                kwargs[field.name] = _coerce_value(payload[field.name], hints.get(field.name))
        return cls(**kwargs)
    return cls(**dict(payload))


class JobRegistry:
    """Per-QueueManager explicit job allowlist with JSON-only serialization."""

    def __init__(self) -> None:
        self._jobs: dict[str, type[Any]] = {}
        self._names: dict[type[Any], str] = {}

    def register(self, job_cls_or_fn: Any, *, name: str | None = None) -> Any:
        """Register a job class or callable; rejects duplicate names with ValueError."""
        target = job_cls_or_fn
        if not inspect.isclass(target):
            if not callable(target):
                raise TypeError(f"Expected a job class or callable, got {type(target).__name__}.")
            target = _wrap_function_job(target, name=name)
        resolved = name or job_name_of(target)
        if resolved in self._jobs:
            raise ValueError(f"Job name {resolved!r} is already registered.")
        self._jobs[resolved] = target
        self._names[target] = resolved
        return target

    def is_registered(self, job_name: str) -> bool:
        return job_name in self._jobs

    def names(self) -> tuple[str, ...]:
        return tuple(self._jobs)

    def resolve(self, job_name: str) -> type[Any]:
        """Look up a registered job class or fail closed with UnknownJobError."""
        cls = self._jobs.get(job_name)
        if cls is None:
            raise UnknownJobError(
                f"Unknown job {job_name!r}; register it in the QueueManager allowlist."
            )
        return cls

    def serialize(self, job_obj: Any) -> tuple[str, dict[str, Any]]:
        """Verify job is allowlisted and serialize its state strictly to JSON."""
        cls = job_obj if inspect.isclass(job_obj) else type(job_obj)
        name = self._names.get(cls) or job_name_of(job_obj)
        if name not in self._jobs:
            raise UnknownJobError(f"Job {name!r} is not registered in the QueueManager allowlist.")
        return name, _extract_payload(job_obj)

    def deserialize(self, job_name: str, payload: Mapping[str, Any]) -> Any:
        """Instantiate an allowlisted job from JSON payload (never imports modules)."""
        cls = self.resolve(job_name)
        return _construct_job(cls, payload)
