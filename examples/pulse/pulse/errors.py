"""Stateless JSON error envelope for the whole API."""

from __future__ import annotations

from typing import Any

from karu import log
from karu.web import Errors, HttpError, Request, Response, ValidationError
from karu.web import json as json_response

__all__ = ["api_errors", "render_api_error"]

_CODES = {
    400: "bad_request",
    401: "unauthenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    413: "payload_too_large",
    422: "validation_failed",
    429: "rate_limited",
}


def render_api_error(r: Request, exc: BaseException) -> Response | None:
    """``{"error": {"code", "message", "request_id", "details"?}}`` for every API failure."""
    if not (r.path == "/api" or r.path.startswith("/api/")):
        return None
    status = exc.status_code if isinstance(exc, HttpError) else 500
    message = exc.detail if isinstance(exc, HttpError) else "Internal Server Error"
    body: dict[str, Any] = {
        "code": _CODES.get(status, "server_error" if status >= 500 else "error"),
        "message": message,
        "request_id": r.request_id,
    }
    if isinstance(exc, ValidationError):
        body["details"] = exc.errors
    headers = exc.headers if isinstance(exc, HttpError) else {}
    return json_response({"error": body}, status=status, headers=headers)


def report_api_error(exc: BaseException, r: Request) -> None:
    """Only 5xx reach here (framework skips reporting 4xx ``HttpError``)."""
    log.error("api.error", error=type(exc).__name__, path=r.path, method=r.method)


def api_errors() -> Errors:
    return Errors(render=render_api_error, report=report_api_error)
