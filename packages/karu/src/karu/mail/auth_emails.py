"""Auth email bridge callbacks for PasswordBroker and email verification."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from karu.mail.builder import Email
from karu.mail.manager import Mailer

__all__ = [
    "make_password_reset_sender",
    "make_verification_sender",
]


def _extract_user_email(user: Any) -> str:
    if hasattr(user, "auth_email") and callable(user.auth_email):
        return str(user.auth_email())
    raw = getattr(user, "email", "")
    if isinstance(raw, str) and raw:
        return raw
    raise ValueError(f"Cannot determine email address for user {user!r}.")


def make_password_reset_sender(
    mailer: Mailer,
    *,
    subject: str = "Reset Password",
    template: str | None = None,
) -> Callable[[Any, str, str], Awaitable[Any]]:
    """Return an async ``PasswordBroker`` ``on_send_reset`` callback using ``mailer``."""

    async def _send_reset(user: Any, token: str, url: str) -> Any:
        recipient = _extract_user_email(user)
        email = Email().to(recipient).subject(subject)
        text_body = (
            f"Use the following link to reset your password:\n{url}"
            if url
            else f"Your password reset token is: {token}"
        )
        if template is not None:
            email.view(template, {"user": user, "token": token, "url": url}).text(text_body)
        else:
            email.text(text_body)
        return await mailer.send(email)

    return _send_reset


def make_verification_sender(
    mailer: Mailer,
    *,
    subject: str = "Verify Email Address",
    template: str | None = None,
) -> Callable[[Any, str], Awaitable[Any]]:
    """Return an async ``send_verification_email`` callback using ``mailer``."""

    async def _send_verification(user: Any, url: str) -> Any:
        recipient = _extract_user_email(user)
        email = Email().to(recipient).subject(subject)
        text_body = f"Verify your email address by visiting:\n{url}"
        if template is not None:
            email.view(template, {"user": user, "url": url}).text(text_body)
        else:
            email.text(text_body)
        return await mailer.send(email)

    return _send_verification
