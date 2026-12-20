"""@job decorator, metadata extraction, and explicit allowlist JobRegistry."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any

from karu.queue._job_serde import construct_job as _construct_job
from karu.queue._job_serde import extract_payload as _extract_payload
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
            if not hasattr(obj, "tries") or tries != 3:
                obj.tries = int(tries)
            raw_bo = (
                obj.backoff if hasattr(obj, "backoff") and backoff == (1.0, 5.0, 30.0) else backoff
            )
            obj.backoff = tuple(float(x) for x in raw_bo)
            if not hasattr(obj, "timeout") or timeout != 60.0:
                obj.timeout = float(timeout)
            obj.unique = bool(unique) if not hasattr(obj, "unique") or unique else bool(obj.unique)
            raw_uf = (
                validated_unique_for
                if not hasattr(obj, "unique_for") or unique_for != DEFAULT_UNIQUE_FOR_SECONDS
                else validate_unique_for(obj.unique_for)
            )
            obj.unique_for = raw_uf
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
    """Return canonical registry name for a job class, function, wrapped job, or instance."""
    if inspect.isclass(job_cls_or_instance):
        target = job_cls_or_instance
    elif inspect.isfunction(job_cls_or_instance) or inspect.ismethod(job_cls_or_instance):
        explicit = getattr(job_cls_or_instance, "__karu_job_name__", None)
        if isinstance(explicit, str) and explicit:
            return explicit
        return f"{job_cls_or_instance.__module__}.{job_cls_or_instance.__qualname__}"
    else:
        target = type(job_cls_or_instance)
    explicit = getattr(target, "__karu_job_name__", None)
    if isinstance(explicit, str) and explicit:
        return explicit
    return f"{target.__module__}.{target.__qualname__}"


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


class JobRegistry:
    """Per-QueueManager explicit job allowlist with JSON-only serialization."""

    def __init__(self) -> None:
        self._jobs: dict[str, type[Any]] = {}
        self._names: dict[type[Any], str] = {}
        self._fn_names: dict[Any, str] = {}

    def register(self, job_cls_or_fn: Any, *, name: str | None = None) -> Any:
        """Register a job class or callable; rejects duplicate names with ValueError."""
        target = job_cls_or_fn
        orig_fn: Any = None
        if not inspect.isclass(target):
            if not callable(target):
                raise TypeError(f"Expected a job class or callable, got {type(target).__name__}.")
            orig_fn = target
            target = _wrap_function_job(target, name=name)
        resolved = name or job_name_of(target)
        if resolved in self._jobs:
            raise ValueError(f"Job name {resolved!r} is already registered.")
        self._jobs[resolved] = target
        self._names[target] = resolved
        if orig_fn is not None:
            self._fn_names[orig_fn] = resolved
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
        """Verify job is allowlisted by exact identity and serialize its state to JSON."""
        cls = job_obj if inspect.isclass(job_obj) else type(job_obj)
        name = self._names.get(cls)
        if name is None and not inspect.isclass(job_obj):
            fn_ref = job_obj.fn if isinstance(job_obj, FunctionJob) else job_obj
            try:
                name = self._fn_names.get(fn_ref)
            except TypeError:
                name = None
        if name is None:
            candidate = job_name_of(job_obj)
            raise UnknownJobError(
                f"Job {candidate!r} is not registered in the QueueManager allowlist."
            )
        return name, _extract_payload(job_obj)

    def function_name(self, fn: Any) -> str | None:
        """Return the allowlisted name of a registered function (or ``@job`` function class)."""
        if inspect.isclass(fn):
            name = self._names.get(fn)
            return name if name is not None and hasattr(fn, "__karu_job_fn__") else None
        try:
            return self._fn_names.get(fn)
        except TypeError:
            return None

    def resolve_function(self, name: str) -> Any:
        """Return the original callable registered under ``name`` or fail closed."""
        cls = self.resolve(name)
        fn = getattr(cls, "__karu_job_fn__", None)
        if fn is None:
            raise UnknownJobError(f"{name!r} is a job class, not a registered callback function.")
        return fn

    def deserialize(self, job_name: str, payload: Mapping[str, Any]) -> Any:
        """Instantiate an allowlisted job from JSON payload (never imports modules)."""
        cls = self.resolve(job_name)
        return _construct_job(cls, payload)
