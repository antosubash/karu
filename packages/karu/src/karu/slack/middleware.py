"""Fail-closed Slack webhook/command signature verification middleware."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable

from karu import date as karu_date
from karu._internal.json import SecretStr
from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response
from karu.web.response import json as json_response

__all__ = [
    "VerifySlackSignature",
    "sign_slack_request",
]

_SIGNATURE_VERSION = "v0"


def sign_slack_request(
    signing_secret: str | SecretStr,
    timestamp: int | str,
    body: bytes | str,
) -> str:
    """Compute a Slack ``v0=<hmac-sha256>`` request signature."""
    secret = (
        signing_secret.get_secret_value()
        if isinstance(signing_secret, SecretStr)
        else str(signing_secret)
    )
    raw_body = body.encode("utf-8") if isinstance(body, str) else bytes(body)
    basestring = f"{_SIGNATURE_VERSION}:{timestamp}:".encode() + raw_body
    digest = hmac.new(secret.encode("utf-8"), basestring, hashlib.sha256).hexdigest()
    return f"{_SIGNATURE_VERSION}={digest}"


def _reject(r: Request, reason: str) -> Response:
    r.set_reason(reason)
    return json_response({"message": "Invalid Slack signature."}, status=401)


class VerifySlackSignature:
    """Middleware verifying ``X-Slack-Signature`` and ``X-Slack-Request-Timestamp``.

    Uses ``hmac.compare_digest`` and ``karu.date.now()`` with a configurable replay
    window (default 300s). Fails closed with HTTP 401 on missing secret, missing or
    malformed headers, expired/future timestamps outside the tolerance window, or
    signature mismatch.
    """

    def __init__(
        self,
        signing_secret: str | SecretStr | Callable[[Request], str | SecretStr | None] | None = None,
        *,
        tolerance: float = 300.0,
    ) -> None:
        if tolerance < 0:
            raise ValueError("VerifySlackSignature tolerance must be >= 0 seconds.")
        self._signing_secret = signing_secret
        self._tolerance = float(tolerance)

    def _resolve_secret(self, r: Request) -> str:
        raw = self._signing_secret(r) if callable(self._signing_secret) else self._signing_secret
        if raw is None:
            return ""
        if isinstance(raw, SecretStr):
            return raw.get_secret_value().strip()
        return str(raw).strip()

    async def handle(self, r: Request, next: Next) -> Response:
        secret = self._resolve_secret(r)
        if not secret:
            return _reject(r, "slack-signature-missing-secret")

        provided_sig = r.headers.get("x-slack-signature", "").strip()
        raw_ts = r.headers.get("x-slack-request-timestamp", "").strip()
        if not provided_sig or not raw_ts:
            return _reject(r, "slack-signature-missing-headers")

        try:
            req_ts = int(raw_ts)
        except ValueError:
            return _reject(r, "slack-signature-invalid-timestamp")

        now_ts = karu_date.now().timestamp()
        if abs(now_ts - req_ts) > self._tolerance:
            return _reject(r, "slack-signature-expired")

        raw_body = await r.body()
        expected = sign_slack_request(secret, raw_ts, raw_body)
        if not hmac.compare_digest(expected, provided_sig):
            return _reject(r, "slack-signature-mismatch")

        return await next(r)
