"""@job decorator, metadata extraction, and explicit allowlist JobRegistry."""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, overload

from karu._internal.callables import await_if_needed
from karu._internal.payload import check_payload, from_payload, to_payload
from karu.queue._job_options import (
    _UNSET,
    apply_class_options,
    job_middleware_of,
    job_options_of,
    unset_options,
)
from karu.queue.contracts import (
    DEFAULT_UNIQUE_FOR_SECONDS,
    UnknownJobError,
    validate_unique_for,
)

__all__ = [
    "FunctionJob",
    "JobMeta",
    "JobRegistry",
    "job",
    "job_meta",
    "job_middleware_of",
    "job_name_of",
    "job_options_of",
]


class FunctionJob:
    """Wrapper turning a registered sync/async function into a JSON-serializable Job."""

    __slots__ = ("_fn", "_kwargs")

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

    @property
    def body(self) -> Callable[[], Any]:
        """The function with its arguments, still sync or async as it was written."""
        return functools.partial(self._fn, **self._kwargs)

    async def handle(self) -> Any:
        return await await_if_needed(self.body())


def _function_job_class(fn: Any, *, name: str | None = None) -> type[FunctionJob]:
    """Create the job class of a function; its options are applied afterwards."""
    attrs: dict[str, Any] = {
        "__module__": fn.__module__,
        "__qualname__": fn.__qualname__,
        "__doc__": fn.__doc__,
        "__karu_job_name__": name or f"{fn.__module__}.{fn.__qualname__}",
        "__karu_job_fn__": staticmethod(fn),
    }

    def _init(self: FunctionJob, *args: Any, **kwargs: Any) -> None:
        if args:
            # Payloads are keyed by parameter name.
            signature = inspect.signature(fn)
            by_name = signature.bind_partial(*args).arguments
            for key in by_name:
                kind = signature.parameters[key].kind
                if kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.POSITIONAL_ONLY):
                    raise TypeError(
                        f"{fn.__name__}() can't be queued with a value for {key!r}: job arguments "
                        "are stored by name, so it can't be *args or positional-only"
                    )
            if repeated := by_name.keys() & kwargs.keys():
                raise TypeError(f"{fn.__name__}() got multiple values for {sorted(repeated)}")
            kwargs = {**by_name, **kwargs}
        FunctionJob.__init__(self, fn, kwargs)

    attrs["__init__"] = _init
    return type(fn.__name__, (FunctionJob,), attrs)


class JobDecorator(Protocol):
    """What ``@job(...)`` returns: keeps a class's type; a function becomes a job factory."""

    @overload
    def __call__[C](self, obj: type[C], /) -> type[C]: ...
    @overload
    def __call__[**P](self, obj: Callable[P, Any], /) -> Callable[P, FunctionJob]: ...


@overload
def job[C](target: type[C], /) -> type[C]: ...
@overload
def job[**P](target: Callable[P, Any], /) -> Callable[P, FunctionJob]: ...
@overload
def job(
    target: None = None,
    *,
    name: str | None = ...,
    queue: str = ...,
    tries: int = ...,
    backoff: float | tuple[float, ...] = ...,
    timeout: float = ...,
    unique: bool = ...,
    unique_for: float = ...,
    debounce_for: float | None = ...,
    max_wait: float | None = ...,
    middleware: tuple[Any, ...] = ...,
    after_commit: bool = ...,
    dont_retry: type[BaseException] | tuple[type[BaseException], ...] = ...,
) -> JobDecorator: ...
def job(
    target: Any = None,
    *,
    name: str | None = None,
    queue: str = _UNSET,
    tries: int = _UNSET,
    backoff: float | tuple[float, ...] = _UNSET,
    timeout: float = _UNSET,
    unique: bool = _UNSET,
    unique_for: float = _UNSET,
    debounce_for: float | None = _UNSET,
    max_wait: float | None = _UNSET,
    middleware: tuple[Any, ...] = _UNSET,
    after_commit: bool = _UNSET,
    dont_retry: type[BaseException] | tuple[type[BaseException], ...] = _UNSET,
) -> Any:
    """Decorate a job class or async/sync function with default queue metadata.

    For classes, an argument passed to ``@job(...)`` always wins over a (possibly inherited)
    class attribute; an omitted argument keeps the class attribute, else the default. A
    ``def middleware(self)`` method is honoured and runs after decorator ``middleware=``.

    ``debounce_for`` waits that many seconds after each dispatch and then runs only the latest one;
    ``max_wait`` caps the wait when dispatches keep coming.

    After an error of a class in ``dont_retry``, the job fails at once, whatever ``tries`` says.
    """
    explicit: dict[str, Any] = {
        "queue": queue,
        "tries": tries,
        "backoff": backoff,
        "timeout": timeout,
        "unique": unique,
        "unique_for": unique_for,
        "debounce_for": debounce_for,
        "max_wait": max_wait,
        "after_commit": after_commit,
        "dont_retry": dont_retry,
    }
    if unique_for is not _UNSET:
        validate_unique_for(unique_for)

    def decorator(obj: Any) -> Any:
        if inspect.isclass(obj):
            if name is not None:
                obj.__karu_job_name__ = name
            apply_class_options(obj, explicit, middleware)
            return obj
        if callable(obj):
            wrapped = _function_job_class(obj, name=name)
            apply_class_options(wrapped, explicit, middleware)
            return wrapped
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


@dataclass(frozen=True, slots=True)
class JobMeta:
    """Typed metadata and normalized dispatch options attached to a ``@job``."""

    name: str
    queue: str | None = None
    tries: int = 3
    backoff: tuple[float, ...] = (1.0, 5.0, 30.0)
    timeout: float | None = None
    unique: bool = False
    unique_for: float = DEFAULT_UNIQUE_FOR_SECONDS
    debounce_for: float | None = None
    max_wait: float | None = None
    middleware: tuple[Any, ...] = ()
    after_commit: bool = True
    dont_retry: tuple[type[BaseException], ...] = ()


def job_meta(job_cls_or_instance: Any) -> JobMeta:
    """Return typed metadata and normalized dispatch options for a job."""
    opts = job_options_of(job_cls_or_instance)
    return JobMeta(
        name=job_name_of(job_cls_or_instance),
        queue=opts["queue"],
        tries=opts["tries"],
        backoff=opts["backoff"],
        timeout=opts["timeout"],
        unique=opts["unique"],
        unique_for=opts["unique_for"],
        debounce_for=opts["debounce_for"],
        max_wait=opts["max_wait"],
        middleware=opts["middleware"],
        after_commit=opts["after_commit"],
        dont_retry=opts["dont_retry"],
    )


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
            target = _function_job_class(target, name=name)
            apply_class_options(target, unset_options(), _UNSET)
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

    def knows(self, job_cls_or_instance: Any) -> bool:
        """Whether this job's class is registered, under whatever name."""
        cls = job_cls_or_instance
        if not inspect.isclass(cls):
            cls = type(cls)
        return cls in self._names or self.is_registered(job_name_of(cls))

    def names(self) -> tuple[str, ...]:
        return tuple(self._jobs)

    def resolve(self, job_name: str) -> type[Any]:
        """Look up a registered job class or fail closed with UnknownJobError."""
        cls = self._jobs.get(job_name)
        if cls is None:
            raise UnknownJobError(
                f"Unknown job {job_name!r}: this process has no job with that name. List it in "
                "Options(jobs=[...]) or registrar.jobs(...). If the code is newer than this "
                "process, restart the process."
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
        payload = to_payload(job_obj, excluded=True)
        try:
            check_payload(self._jobs[name], payload)
        except TypeError as exc:
            raise TypeError(f"Job {name!r} can't be queued: {exc}") from None
        return name, payload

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
        return from_payload(cls, payload)
