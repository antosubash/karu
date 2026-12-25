"""``X-Karu-Reason`` diagnostics: machine-readable causes for guard-produced responses."""

from __future__ import annotations

from karu.web.request import Request
from karu.web.response import Response

__all__ = ["REASON_CODES", "REASON_HEADER", "apply_reason", "diagnostics_enabled"]

REASON_HEADER = "X-Karu-Reason"

#: Every code the framework may emit (documented in ``http-and-routing.md``).
REASON_CODES: frozenset[str] = frozenset(
    {
        "asset-not-found",
        "asset-prefix-not-allowed",
        "authorization-not-awaited",
        "bad-request",
        "conflict",
        "csrf-session-missing",
        "csrf-token-mismatch",
        "email-unverified",
        "expired-signature",
        "forbidden",
        "inertia-location",
        "inertia-version-mismatch",
        "invalid-signature",
        "method-not-allowed",
        "not-found",
        "payload-too-large",
        "precognition-success",
        "precognition-validation-failed",
        "request-timeout",
        "throttled",
        "unauthenticated",
        "untrusted-host",
        "validation-failed",
        "websocket-origin-not-allowed",
    }
)


def diagnostics_enabled(*, debug: bool, env: str) -> bool:
    """Diagnostics headers are emitted in debug or testing mode, never in production."""
    return bool(debug) or env.strip().lower() == "testing"


def apply_reason(resp: Response, request: Request, *, debug: bool, env: str) -> Response:
    """Attach ``X-Karu-Reason`` when diagnostics are enabled and a guard recorded a cause."""
    if not diagnostics_enabled(debug=debug, env=env):
        return resp
    code = request.reason
    if (
        resp.status in (204, 422)
        and request.precognitive
        and request.headers.get("precognition", "").strip().lower() == "true"
    ):
        code = "precognition-success" if resp.status == 204 else "precognition-validation-failed"
    if code is None or REASON_HEADER.lower() in resp.headers:
        return resp
    return resp.with_header(REASON_HEADER, code)
