"""Public import path for Karu's exception types.

>>> from karu.errors import NotFoundError, StartupError
"""

from __future__ import annotations

from karu._internal.errors import (
    BadRequestError,
    ClientDisconnectedError,
    CSRFTokenMismatchError,
    ExpiredSignatureError,
    ForbiddenError,
    HttpError,
    InvalidSignatureError,
    KaruError,
    MethodNotAllowedError,
    NotFoundError,
    PayloadTooLargeError,
    RequestTimeoutError,
    ScopeError,
    ServiceUnavailableError,
    ShutdownError,
    StartupError,
    TooManyAttemptsError,
    UnauthorizedError,
    ValidationError,
)

__all__ = [
    "BadRequestError",
    "CSRFTokenMismatchError",
    "ClientDisconnectedError",
    "ExpiredSignatureError",
    "ForbiddenError",
    "HttpError",
    "InvalidSignatureError",
    "KaruError",
    "MethodNotAllowedError",
    "NotFoundError",
    "PayloadTooLargeError",
    "RequestTimeoutError",
    "ScopeError",
    "ServiceUnavailableError",
    "ShutdownError",
    "StartupError",
    "TooManyAttemptsError",
    "UnauthorizedError",
    "ValidationError",
]
