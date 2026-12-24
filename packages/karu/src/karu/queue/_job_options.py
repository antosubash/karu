"""Shared ``@job`` option precedence and job middleware/option resolution."""

from __future__ import annotations

import inspect
import math
from typing import Any

from karu.queue.contracts import DEFAULT_UNIQUE_FOR_SECONDS, validate_unique_for

__all__ = [
    "apply_class_options",
    "job_middleware_of",
    "job_options_of",
    "resolve_debounce_options",
]


class _Unset:
    """Sentinel type marking an ``@job`` argument the caller did not pass."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<unset>"


_UNSET: Any = _Unset()

_DEFAULTS: dict[str, Any] = {
    "queue": "default",
    "tries": 3,
    "backoff": (1.0, 5.0, 30.0),
    "timeout": 60.0,
    "unique": False,
    "unique_for": DEFAULT_UNIQUE_FOR_SECONDS,
    "after_commit": True,
}

_NORMALIZERS: dict[str, Any] = {
    "queue": str,
    "tries": int,
    "backoff": lambda v: (float(v),) if isinstance(v, (int, float)) else tuple(float(x) for x in v),
    "timeout": float,
    "unique": bool,
    "unique_for": validate_unique_for,
    "after_commit": bool,
}


def _positive_seconds(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a positive finite number, got {value!r}.")
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive finite number, got {value!r}.")
    return float(value)


def resolve_debounce_options(
    debounce_for: Any, max_wait: Any, *, unique: bool, label: str
) -> tuple[float | None, float | None]:
    """Validate ``debounce_for`` and ``max_wait``; ``max_wait`` means nothing on its own."""
    if debounce_for is None:
        return None, None
    window = _positive_seconds("debounce_for", debounce_for)
    if unique:
        raise ValueError(
            f"Job {label!r} can't be both unique and debounced: unique=True keeps the first "
            "dispatch and debounce_for keeps the latest."
        )
    return window, None if max_wait is None else _positive_seconds("max_wait", max_wait)


def _apply_class_debounce(obj: type[Any], explicit: dict[str, Any]) -> None:
    for key in ("debounce_for", "max_wait"):
        if explicit[key] is not _UNSET:
            setattr(obj, key, explicit[key])
    window, unique = getattr(obj, "debounce_for", None), getattr(obj, "unique", False)
    if not inspect.isdatadescriptor(window) and not inspect.isdatadescriptor(unique):
        resolve_debounce_options(
            window, getattr(obj, "max_wait", None), unique=unique, label=_label(obj)
        )


def apply_class_options(obj: type[Any], explicit: dict[str, Any], middleware: Any) -> None:
    """One precedence rule for every option: explicit argument > class attribute > default."""
    for key, default in _DEFAULTS.items():
        if inspect.isdatadescriptor(inspect.getattr_static(obj, key, None)):
            continue  # per-instance slot/property (e.g. a slots dataclass field): read at dispatch
        value = explicit[key]
        if value is _UNSET:
            value = getattr(obj, key, default)
        setattr(obj, key, _NORMALIZERS[key](value))
    _apply_class_debounce(obj, explicit)
    current = getattr(obj, "middleware", None)
    if current is not None and not callable(current) and not isinstance(current, (list, tuple)):
        raise TypeError(
            f"Job {obj.__qualname__}.middleware must be a list/tuple or a method returning one, "
            f"got {type(current).__name__}."
        )
    if callable(current):
        # ``def middleware(self)`` on the job: keep the method, run decorator middleware first.
        obj.__karu_job_middleware__ = tuple(middleware) if middleware is not _UNSET else ()
    elif middleware is not _UNSET or current is None:
        obj.middleware = tuple(middleware) if middleware is not _UNSET else ()


def _label(job_obj: Any) -> str:
    target = job_obj if inspect.isclass(job_obj) else type(job_obj)
    return str(getattr(target, "__karu_job_name__", None) or target.__qualname__)


def job_middleware_of(job_obj: Any) -> tuple[Any, ...]:
    """Resolve a job's middleware: decorator ``middleware=`` then ``middleware`` attr/method.

    A ``middleware`` method is called on instances (it returns a sequence); on a
    class (no instance yet) only the decorator-declared middleware is returned.
    """
    declared = tuple(getattr(job_obj, "__karu_job_middleware__", ()))
    raw = getattr(job_obj, "middleware", ())
    if callable(raw):
        if inspect.isclass(job_obj):
            return declared
        raw = raw()
    if raw is None:
        return declared
    if not isinstance(raw, (list, tuple)):
        raise TypeError(
            f"Job {_label(job_obj)!r} middleware must be a list/tuple, got {type(raw).__name__}."
        )
    return declared + tuple(raw)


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
    debounce_for, max_wait = resolve_debounce_options(
        getattr(job_obj, "debounce_for", None),
        getattr(job_obj, "max_wait", None),
        unique=unique,
        label=_label(job_obj),
    )
    middleware = job_middleware_of(job_obj)
    return {
        "queue": str(getattr(job_obj, "queue", "default")),
        "tries": max(1, int(getattr(job_obj, "tries", 3))),
        "backoff": backoff,
        "timeout": float(getattr(job_obj, "timeout", 60.0)),
        "unique": unique,
        "unique_for": unique_for,
        "debounce_for": debounce_for,
        "max_wait": max_wait,
        "middleware": middleware,
        "after_commit": bool(getattr(job_obj, "after_commit", True)),
    }
