"""Model specification, registration builder, and reference-counted model lease."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Self

from karu_ml.errors import ModelNotReadyError

__all__ = [
    "LoadMode",
    "MLInterceptor",
    "MLModels",
    "ModelLease",
    "ModelSpec",
    "ModelStatus",
    "ReadinessStatus",
]

type LoadMode = Literal["background", "eager", "lazy"]
type ModelStatus = Literal["unloaded", "loading", "ok", "error", "skipped"]
type ReadinessStatus = Literal["ok", "loading", "error"]
type MLInterceptor = Callable[[str, Any, bool], Awaitable[Any]]

_VALID_LOAD_MODES: frozenset[str] = frozenset({"background", "eager", "lazy"})


@dataclass(frozen=True, slots=True)
class ModelSpec[In, Out]:
    """Declarative specification for a model served by :class:`ModelRegistry`."""

    name: str
    loader: Callable[[], Any | Awaitable[Any]]
    predict_fn: Callable[[Any, In], Out] | None = None
    batch_fn: Callable[[Any, Sequence[In]], Sequence[Out]] | None = None
    unloader: Callable[[Any], Any | Awaitable[Any]] | None = None
    load_mode: LoadMode = "lazy"
    groups: tuple[str, ...] = ()
    max_workers: int = 2
    max_queued: int = 64
    timeout: float | None = 30.0
    batch_size: int = 1
    batch_wait_ms: float = 5.0

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("ModelSpec.name must be a non-empty string.")
        if not callable(self.loader):
            raise TypeError(f"ModelSpec.loader for {self.name!r} must be callable.")
        if self.load_mode not in _VALID_LOAD_MODES:
            raise ValueError(
                f"Invalid load_mode {self.load_mode!r} for {self.name!r}; "
                "expected 'background', 'eager', or 'lazy'."
            )
        if self.max_workers < 1:
            raise ValueError(f"max_workers must be >= 1, got {self.max_workers}.")
        if self.max_queued < 0:
            raise ValueError(f"max_queued must be >= 0, got {self.max_queued}.")
        if self.batch_size < 1:
            raise ValueError(f"batch_size must be >= 1, got {self.batch_size}.")
        if self.batch_wait_ms < 0:
            raise ValueError(f"batch_wait_ms must be >= 0, got {self.batch_wait_ms}.")
        if self.timeout is not None and self.timeout <= 0:
            raise ValueError(f"timeout must be > 0, got {self.timeout}.")


class MLModels:
    """Registration-time builder collecting :class:`ModelSpec` declarations."""

    def __init__(self) -> None:
        self._specs: dict[str, ModelSpec[Any, Any]] = {}

    def register(self, spec: ModelSpec[Any, Any]) -> Self:
        """Register a model specification; duplicate names fail fast."""
        key = spec.name.strip()
        if key in self._specs:
            raise ValueError(f"Duplicate ML model name {key!r}.")
        self._specs[key] = spec
        return self

    def specs(self) -> tuple[ModelSpec[Any, Any], ...]:
        """Return all registered model specifications in registration order."""
        return tuple(self._specs.values())


class ModelLease:
    """Reference-counted lease keeping a loaded model alive during in-flight inference."""

    def __init__(self, model: Any) -> None:
        self._model = model
        self._refs = 0
        self._closing = False
        self._drained = asyncio.Event()
        self._drained.set()

    @property
    def model(self) -> Any:
        return self._model

    @property
    def active_refs(self) -> int:
        return self._refs

    @property
    def is_closing(self) -> bool:
        return self._closing

    def acquire(self) -> Any:
        """Acquire a reference to the underlying model; raises if unloading."""
        if self._closing:
            raise ModelNotReadyError("Model is unloading.")
        self._refs += 1
        self._drained.clear()
        return self._model

    def release(self) -> None:
        """Release a previously acquired reference."""
        if self._refs > 0:
            self._refs -= 1
        if self._refs == 0:
            self._drained.set()

    def begin_unload(self) -> None:
        """Stop granting new leases so active callers can drain."""
        self._closing = True

    async def wait_drained(self, timeout: float | None = None) -> bool:
        """Wait until all active leases are released, returning True if drained."""
        if self._refs == 0:
            return True
        try:
            async with asyncio.timeout(timeout):
                await self._drained.wait()
            return True
        except TimeoutError:
            return False
