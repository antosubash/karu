"""Core exception hierarchy and HTTP error types for Karu."""

from __future__ import annotations

import traceback
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Self, overload


class KaruError(Exception):
    """Base exception for all Karu framework errors."""


class ScopeError(KaruError):
    """Raised when framework code requires an active UnitScope and none is bound."""


class ShutdownError(KaruError):
    """Raised or used as a cancellation cause when the application shuts down."""


class ClientDisconnectedError(KaruError):
    """Raised when the client disconnects before the request body stream completes."""


class StartupError(KaruError, ExceptionGroup[Exception]):
    """Every configuration and registration error found at boot, as an ``ExceptionGroup``.

    Handle single kinds with ``except*``; ``errors`` is the same tuple as ``exceptions``.
    """

    @overload
    def __new__(cls, errors: str, /) -> Self: ...
    @overload
    def __new__(cls, errors: Exception, /) -> Self: ...
    @overload
    def __new__(cls, errors: Iterable[Exception], /) -> Self: ...
    def __new__(cls, errors: str | Exception | Iterable[Exception], /) -> Self:
        """Accept a message, a single exception, or a non-empty sequence of exceptions."""
        items: tuple[Exception, ...]
        if isinstance(errors, str):
            items = (ValueError(errors),)
        elif isinstance(errors, StartupError):
            items = _flatten_startup_errors(errors.errors)
        elif isinstance(errors, Exception):
            items = (errors,)
        else:
            items = _flatten_startup_errors(errors)
        return super().__new__(cls, _startup_message(items), items)

    def __init__(self, errors: str | Exception | Iterable[Exception], /) -> None:
        """Everything is set in ``__new__``, as for any ``ExceptionGroup``."""

    @property
    def errors(self) -> tuple[Exception, ...]:
        return self.exceptions

    def __str__(self) -> str:
        return self.message

    def derive(self, excs: Sequence[Exception], /) -> StartupError:
        return StartupError(excs)

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self.exceptions,))


def _flatten_startup_errors(errors: Iterable[Exception]) -> tuple[Exception, ...]:
    flat: list[Exception] = []
    for err in errors:
        if isinstance(err, StartupError):
            flat.extend(_flatten_startup_errors(err.errors))
        else:
            flat.append(err)
    return tuple(flat)


def _startup_message(errors: Sequence[Exception]) -> str:
    count = len(errors)
    noun = "error" if count == 1 else "errors"
    lines = [f"Karu failed to start ({count} {noun}):"]
    for idx, err in enumerate(errors, start=1):
        loc = ""
        if err.__traceback__ is not None:
            frames = traceback.extract_tb(err.__traceback__)
            if frames:
                top = frames[-1]
                loc = f" ({top.filename}:{top.lineno} in {top.name})"
        lines.append(f"  {idx}. {type(err).__name__}: {err}{loc}")
    return "\n".join(lines)


class HttpError(KaruError):
    """HTTP error carrying status code, safe public detail, and optional headers.

    With ``values``, ``detail`` is a template such as ``"{model} not found."``, which can be
    translated before the values are filled in.
    """

    status_code: int = 500
    default_detail: str = "Internal Server Error"
    #: Machine-readable code surfaced as ``X-Karu-Reason`` in debug/testing mode only.
    reason: str | None = None

    def __init__(
        self,
        detail: str | None = None,
        *,
        status_code: int | None = None,
        headers: Mapping[str, str] | None = None,
        reason: str | None = None,
        values: Mapping[str, Any] | None = None,
    ) -> None:
        self.status_code = self.status_code if status_code is None else status_code
        self.template = self.default_detail if detail is None else detail
        self.values: dict[str, Any] = dict(values) if values else {}
        self.detail = self.template.format(**self.values) if self.values else self.template
        self.headers: dict[str, str] = dict(headers) if headers else {}
        if reason is not None:
            self.reason = reason
        super().__init__(self.detail)


class BadRequestError(HttpError):
    reason = "bad-request"
    status_code = 400
    default_detail = "Bad Request"


class UnauthorizedError(HttpError):
    reason = "unauthenticated"
    status_code = 401
    default_detail = "Unauthorized"


class ForbiddenError(HttpError):
    reason = "forbidden"
    status_code = 403
    default_detail = "Forbidden"


class NotFoundError(HttpError):
    reason = "not-found"
    status_code = 404
    default_detail = "Not Found"


def model_not_found(model: type[Any]) -> NotFoundError:
    """Return the 404 for a missing row of ``model``."""
    return NotFoundError("{model} not found.", values={"model": model.__name__})


class MethodNotAllowedError(HttpError):
    reason = "method-not-allowed"
    status_code = 405
    default_detail = "Method Not Allowed"

    def __init__(
        self,
        allow: Sequence[str],
        detail: str | None = None,
    ) -> None:
        self.allow: tuple[str, ...] = tuple(allow)
        headers = {"Allow": ", ".join(self.allow)} if self.allow else {}
        super().__init__(detail, headers=headers)


class ConflictError(HttpError):
    reason = "conflict"
    status_code = 409
    default_detail = "Conflict"


class RequestTimeoutError(HttpError):
    reason = "request-timeout"
    status_code = 408
    default_detail = "Request Timeout"


class PayloadTooLargeError(HttpError):
    reason = "payload-too-large"
    status_code = 413
    default_detail = "Payload Too Large"


class ValidationError(HttpError):
    reason = "validation-failed"
    status_code = 422
    default_detail = "The given data was invalid."

    def __init__(
        self,
        errors: Mapping[str, Sequence[str]],
        *,
        bag: str = "default",
        detail: str | None = None,
    ) -> None:
        self.errors: dict[str, list[str]] = {k: list(v) for k, v in errors.items()}
        self.bag = bag
        super().__init__(detail)


class TooManyAttemptsError(HttpError):
    reason = "throttled"
    status_code = 429
    default_detail = "Too Many Requests"

    def __init__(
        self,
        *,
        retry_after: int | None = None,
        limit: int | None = None,
        remaining: int | None = None,
        detail: str | None = None,
        field: str | None = None,
    ) -> None:
        """``field`` names the form field that shows the error on a browser form."""
        self.field = field
        #: What a browser form gets back with the error, as ``ValidationError`` has it.
        #: It is shown again as it is, so never put a secret in it.
        self.old_input: dict[str, str] = {}
        self.retry_after = retry_after
        self.limit = limit
        self.remaining = remaining
        headers: dict[str, str] = {}
        if retry_after is not None:
            headers["Retry-After"] = str(retry_after)
        if limit is not None:
            headers["X-RateLimit-Limit"] = str(limit)
        if remaining is not None:
            headers["X-RateLimit-Remaining"] = str(remaining)
        values: dict[str, Any] | None = None
        if detail is None and retry_after is not None:
            detail = "Too many attempts. Please wait {seconds} s and try again."
            values = {"seconds": retry_after}
        super().__init__(detail, headers=headers, values=values)


class ServiceUnavailableError(HttpError):
    """A service that the request needs, such as Redis, can't be reached."""

    reason = "service-unavailable"
    status_code = 503
    default_detail = "Service Unavailable"


class CSRFTokenMismatchError(HttpError):
    """CSRF check failed: HTTP 419 with ``X-CSRF-Error: token-mismatch``."""

    reason = "csrf-token-mismatch"
    status_code = 419
    default_detail = "This page expired. Please try again."

    def __init__(
        self,
        detail: str | None = None,
        *,
        reason: str | None = None,
        values: Mapping[str, Any] | None = None,
    ) -> None:
        headers = {"X-CSRF-Error": "token-mismatch"}
        super().__init__(detail, headers=headers, reason=reason, values=values)


class InvalidSignatureError(HttpError):
    reason = "invalid-signature"
    status_code = 403
    default_detail = "Invalid signature."


class ExpiredSignatureError(HttpError):
    reason = "expired-signature"
    status_code = 403
    default_detail = "Signature has expired."
