"""Authentication and security event watcher (never stores typed passwords or emails)."""

from __future__ import annotations

from typing import Any

from karu.auth import (
    LoggedIn,
    LoggedOut,
    LoginFailed,
    LoginThrottled,
    PasswordReset,
    TwoFactorFailed,
    TwoFactorThrottled,
    Verified,
)

from karu_monitor.privacy import family_hash_of
from karu_monitor.recorder import PendingEntry, ensure_batch, is_recording_paused

__all__ = ["AUTH_EVENTS", "on_auth_event"]

AUTH_EVENTS: tuple[type[Any], ...] = (
    LoggedIn,
    LoggedOut,
    LoginFailed,
    LoginThrottled,
    PasswordReset,
    Verified,
    TwoFactorFailed,
    TwoFactorThrottled,
)

_WARN_EVENTS = (LoginFailed, LoginThrottled, TwoFactorFailed, TwoFactorThrottled)


def _extract_user_id(user_obj: Any) -> str | None:  # noqa: ANN401
    if user_obj is None:
        return None
    get_id = getattr(user_obj, "auth_id", None)
    if callable(get_id):
        val = get_id()
        return None if val is None else str(val)
    raw = getattr(user_obj, "id", None)
    return None if raw is None else str(raw)


def on_auth_event(event: Any) -> None:  # noqa: ANN401
    """Record an auth/security lifecycle event without storing raw typed credentials or emails."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return
    kind = type(event).__name__
    uid = _extract_user_id(getattr(event, "user", None))
    is_warn = isinstance(event, _WARN_EVENTS)
    tags = [f"auth:{kind}"]
    if is_warn:
        tags.append("warning")

    details: dict[str, Any] = {"event": kind, "user_id": uid}
    if isinstance(event, LoggedIn):
        details["remember"] = event.remember
    elif isinstance(event, (LoginThrottled, TwoFactorThrottled)):
        details["retry_after"] = event.retry_after

    batch.add(
        PendingEntry(
            type="auth",
            summary=f"auth.{kind}" + (f" (user {uid})" if uid else ""),
            status="warning" if is_warn else "ok",
            family_hash=family_hash_of("auth", kind),
            user_id=uid,
            tags=tags,
            is_error=False,
            content=details,
        )
    )
