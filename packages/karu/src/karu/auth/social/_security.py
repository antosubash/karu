"""Security helpers for OAuth2 id_token validation and atomic pendingLogin consumption."""

from __future__ import annotations

import base64
import hashlib
import hmac
import inspect
import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from karu._internal.errors import HttpError
from karu._internal.scope import get_attr_without_masking
from karu.session.stores import CookieSessionStore
from karu.web.request import Request

type IdTokenVerifier = Callable[[str, Any], Mapping[str, Any] | Awaitable[Mapping[str, Any]]]


class OAuthError(HttpError):
    """Raised when an OAuth2 redirect, callback binding, or token exchange fails.

    Uses HTTP 400 by contract for all OAuth failures (including state, replay, and
    client binding mismatches). Callers wanting HTTP 403 for state/binding checks
    can catch ``OAuthError`` and re-raise ``karu.web.ForbiddenError``.
    """

    status_code = 400
    default_detail = "OAuth authentication failed."


def _decode_jwt_payload(id_token: str) -> dict[str, Any]:
    parts = id_token.split(".")
    if len(parts) != 3 or not all(parts):
        raise OAuthError("Malformed OAuth id_token.")
    payload_b64 = parts[1]
    padding = "=" * (-len(payload_b64) % 4)
    try:
        raw = base64.urlsafe_b64decode(payload_b64 + padding)
        claims = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise OAuthError("Failed to decode OAuth id_token payload.") from exc
    if not isinstance(claims, dict):
        raise OAuthError("OAuth id_token payload must be a JSON object.")
    return claims


async def verify_id_token(
    id_token: Any,
    cfg: Any,
    expected_nonce: str,
    now: float,
    *,
    verifier: IdTokenVerifier | None = None,
    allow_unverified: bool = False,
) -> Mapping[str, Any]:
    """Verify OIDC id_token signature (fail-closed unless allow_unverified), aud, exp, nonce."""
    if not isinstance(id_token, str) or not id_token.strip():
        raise OAuthError("OAuth token response contains an invalid id_token.")
    if not expected_nonce:
        raise OAuthError("Missing expected OAuth nonce for id_token verification.")

    if verifier is not None:
        try:
            result = verifier(id_token, cfg)
            claims = await result if inspect.isawaitable(result) else result
        except OAuthError:
            raise
        except Exception as exc:
            raise OAuthError("OAuth id_token signature verification failed.") from exc
        if not isinstance(claims, Mapping):
            raise OAuthError("OAuth id_token verifier returned non-mapping claims.")
    elif allow_unverified:
        claims = _decode_jwt_payload(id_token)
    else:
        raise OAuthError(
            "OAuth id_token requires an id_token_verifier "
            "(pass allow_unverified_id_token=True only for direct-TLS or trusted token endpoints)."
        )

    exp = claims.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)) or float(exp) <= now:
        raise OAuthError("OAuth id_token has expired or is missing exp.")

    aud = claims.get("aud")
    aud_ok = (
        isinstance(aud, str)
        and hmac.compare_digest(aud.encode("utf-8"), cfg.client_id.encode("utf-8"))
    ) or (
        isinstance(aud, (list, tuple))
        and any(
            isinstance(item, str)
            and hmac.compare_digest(item.encode("utf-8"), cfg.client_id.encode("utf-8"))
            for item in aud
        )
    )
    if not aud_ok:
        raise OAuthError("OAuth id_token audience mismatch.")

    provided_nonce = claims.get("nonce")
    if not isinstance(provided_nonce, str) or not provided_nonce:
        raise OAuthError("OAuth id_token is missing nonce claim.")
    if not hmac.compare_digest(provided_nonce.encode("utf-8"), expected_nonce.encode("utf-8")):
        raise OAuthError("OAuth id_token nonce mismatch.")

    return claims


async def consume_pending_atomic(
    request: Request,
    pending_key: str,
    provider_name: str,
    client_id: str,
    now: float,
) -> dict[str, Any]:
    """Validate, single-use pop, persist removal, and replay-guard OAuth pendingLogin."""
    sess = request.session
    if sess is None:
        raise OAuthError("OAuth callback requires an active session.")
    pending = sess.pull(pending_key)
    if not isinstance(pending, Mapping):
        raise OAuthError("Missing or already-consumed OAuth pending login state.")
    if pending.get("provider") != provider_name:
        raise OAuthError("OAuth provider mismatch.")
    if pending.get("client_id") != client_id:
        raise OAuthError("OAuth client_id mismatch.")
    expires_at = pending.get("expires_at")
    if not isinstance(expires_at, (int, float)) or now > float(expires_at):
        raise OAuthError("OAuth pending login state has expired.")
    expected_state = str(pending.get("state", ""))
    provided_state = request.query_params.get("state", "")
    if not expected_state or not hmac.compare_digest(
        expected_state.encode("utf-8"), provided_state.encode("utf-8")
    ):
        raise OAuthError("Invalid OAuth state parameter.")

    remaining_ttl = max(1.0, float(expires_at) - now)
    app = request.app
    if app is not None:
        from karu.session._resolve import request_session_store

        store = request_session_store(request)
        if store is not None and not isinstance(store, CookieSessionStore):
            app_cfg = getattr(app, "config", None)
            lifetime = float(getattr(getattr(app_cfg, "session", None), "lifetime", 7200.0))
            if not await store.write(
                sess.id, sess.all(), lifetime, existing=sess.is_stored, user_id=sess.user_id
            ):
                raise OAuthError("The session of this OAuth login has ended.")

        cache = get_attr_without_masking(app, "cache")
        if cache is not None and callable(getattr(cache, "add", None)):
            state_hash = hashlib.sha256(expected_state.encode("utf-8")).hexdigest()
            if not await cache.add(f"oauth_state:{state_hash}", True, ttl=remaining_ttl):
                raise OAuthError("OAuth state has already been consumed.")

    return dict(pending)
