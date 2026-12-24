"""Atomic, single-use consumption of the pending social login kept in the session."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from typing import Any

from karu._internal.scope import get_attr_without_masking
from karu.session.stores import CookieSessionStore
from karu.web.request import Request


async def consume_pending_atomic(
    request: Request,
    pending_key: str,
    provider_name: str,
    client_id: str,
    now: float,
    error_cls: type[Exception],
) -> dict[str, Any]:
    """Validate, single-use pop, persist removal, and replay-guard OAuth pendingLogin."""
    sess = request.session
    if sess is None:
        raise error_cls("OAuth callback requires an active session.")
    pending = sess.pull(pending_key)
    if not isinstance(pending, Mapping):
        raise error_cls("Missing or already-consumed OAuth pending login state.")
    if pending.get("provider") != provider_name:
        raise error_cls("OAuth provider mismatch.")
    if pending.get("client_id") != client_id:
        raise error_cls("OAuth client_id mismatch.")
    expires_at = pending.get("expires_at")
    if not isinstance(expires_at, (int, float)) or now > float(expires_at):
        raise error_cls("OAuth pending login state has expired.")
    expected_state = str(pending.get("state", ""))
    provided_state = request.query_params.get("state", "")
    if not expected_state or not hmac.compare_digest(
        expected_state.encode("utf-8"), provided_state.encode("utf-8")
    ):
        raise error_cls("Invalid OAuth state parameter.")

    remaining_ttl = max(1.0, float(expires_at) - now)
    app = request.app
    if app is not None:
        from karu.session._resolve import request_session_store

        store = request_session_store(request)
        if (
            store is not None
            and not isinstance(store, CookieSessionStore)
            and callable(getattr(store, "write", None))
        ):
            app_cfg = getattr(app, "config", None)
            lifetime = float(getattr(getattr(app_cfg, "session", None), "lifetime", 7200.0))
            await store.write(sess.id, sess.all(), lifetime, user_id=sess.user_id)

        cache = get_attr_without_masking(app, "cache")
        if cache is not None and callable(getattr(cache, "add", None)):
            state_hash = hashlib.sha256(expected_state.encode("utf-8")).hexdigest()
            if not await cache.add(f"oauth_state:{state_hash}", True, ttl=remaining_ttl):
                raise error_cls("OAuth state has already been consumed.")

    return dict(pending)
