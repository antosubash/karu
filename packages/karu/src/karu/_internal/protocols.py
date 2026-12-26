"""Runtime-checkable internal protocols preventing sibling import cycles."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any, ClassVar, Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    """Source of current UTC time bound to an application or test scope."""

    def now(self) -> datetime: ...


@runtime_checkable
class RouteKeyable(Protocol):
    """Contract implemented by models or objects usable as named route parameters."""

    def route_key(self) -> str | int: ...

    def route_key_name(self) -> str: ...


@runtime_checkable
class EncrypterProtocol(Protocol):
    """Authenticated encryption contract with domain-separated subkeys."""

    def encrypt_bytes(
        self,
        plaintext: bytes,
        *,
        domain: str = "crypt",
        aad: bytes | None = None,
    ) -> str: ...

    def decrypt_bytes(
        self,
        payload: str,
        *,
        domain: str = "crypt",
        aad: bytes | None = None,
    ) -> bytes: ...

    def sign_keys(self, *, domain: str = "signed-url") -> tuple[bytes, ...]: ...


@runtime_checkable
class TelemetrySpan(Protocol):
    """Minimal span handle protocol used across Karu tracing adapters."""

    def set_attribute(self, key: str, value: Any) -> None: ...

    def record_exception(self, exc: BaseException) -> None: ...


@runtime_checkable
class TelemetryTracer(Protocol):
    """Per-App tracer protocol used by HTTP, DB, HTTP client, queue, and background tasks."""

    def start_span(
        self,
        name: str,
        attributes: dict[str, Any] | None = None,
    ) -> AbstractAsyncContextManager[TelemetrySpan]: ...


class NoOpSpan:
    """Zero-overhead no-op span used when tracing is not configured."""

    __slots__ = ()

    def set_attribute(self, key: str, value: Any) -> None:
        return None

    def record_exception(self, exc: BaseException) -> None:
        return None


class _NoOpSpanContext:
    __slots__ = ("_span",)

    def __init__(self, span: NoOpSpan) -> None:
        self._span = span

    async def __aenter__(self) -> NoOpSpan:
        return self._span

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class NoOpTracer:
    """Zero-overhead no-op tracer used when tracing is disabled."""

    __slots__ = ()
    _SPAN: ClassVar[NoOpSpan] = NoOpSpan()
    _CONTEXT: ClassVar[_NoOpSpanContext] = _NoOpSpanContext(_SPAN)

    def start_span(
        self,
        name: str,
        attributes: dict[str, Any] | None = None,
    ) -> AbstractAsyncContextManager[TelemetrySpan]:
        return self._CONTEXT


@runtime_checkable
class TransactionScopeProtocol(Protocol):
    """Seam allowing after_commit() and background() without importing karu.db."""

    def after_commit(
        self, fn: Callable[[], Awaitable[Any] | Any]
    ) -> Awaitable[Any] | Any | None: ...


@runtime_checkable
class ErrorReporterProtocol(Protocol):
    """Receives unexpected errors from finish callbacks and background work."""

    async def report(self, exc: BaseException, **context: Any) -> None: ...


@runtime_checkable
class JsonSecretRefusal(Protocol):
    """Marker protocol forcing the shared JSON encoder to fail closed."""

    __karu_refuse_json__: ClassVar[bool]


@runtime_checkable
class RegistrarProtocol(Protocol):
    """Minimal package registrar seam."""

    @property
    def env(self) -> Any: ...

    @property
    def config(self) -> Any: ...


@runtime_checkable
class Package(Protocol):
    """First-class Karu package contract registered during application boot."""

    def register(self, app: Any, /) -> None: ...
