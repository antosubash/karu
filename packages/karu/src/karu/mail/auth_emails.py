"""Auth email bridge callbacks for PasswordBroker and email verification."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from karu.i18n._translate import preferred_locale, tr, use_locale
from karu.mail._auth_html import notice_html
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


async def _deliver(mailer: Mailer, email: Email, *, queue: bool) -> Any:
    return await (mailer.queue(email) if queue else mailer.send(email))


def make_password_reset_sender(
    mailer: Mailer,
    *,
    subject: str | None = None,
    template: str | None = None,
    queue: bool = False,
) -> Callable[[Any, str, str], Awaitable[Any]]:
    """Return an async ``PasswordBroker`` ``on_send_reset`` callback using ``mailer``.

    The mail has a plain text and an HTML version in the colors of the app's brand. ``template``
    names a view of your own for the HTML.

    With ``queue=True`` a queue worker sends the mail, so that a slow or broken mail server
    doesn't hold up or fail the request. The ``sync`` queue still sends it during the request.
    """

    async def _send_reset(user: Any, token: str, url: str) -> Any:
        with use_locale(preferred_locale(user)):
            email = Email().to(_extract_user_email(user))
            title = subject if subject is not None else tr("Reset Password")
            email.subject(title)
            email.text(
                tr("Use the following link to reset your password:\n{url}", url=url)
                if url
                else tr("Your password reset token is: {token}", token=token)
            )
            if template is not None:
                email.view(template, {"user": user, "token": token, "url": url})
            else:
                email.html(
                    notice_html(
                        title,
                        tr("Someone asked for a new password for your account.")
                        if url
                        else tr("This is the code to choose a new password:"),
                        tr("If that wasn't you, ignore this mail. Your password stays the same."),
                        button=tr("Choose a new password"),
                        url=url,
                        code="" if url else token,
                    )
                )
            return await _deliver(mailer, email, queue=queue)

    return _send_reset


def make_verification_sender(
    mailer: Mailer,
    *,
    subject: str | None = None,
    template: str | None = None,
    queue: bool = False,
) -> Callable[[Any, str], Awaitable[Any]]:
    """Return an async ``send_verification_email`` callback using ``mailer``.

    The mail has a plain text and an HTML version in the colors of the app's brand. ``template``
    names a view of your own for the HTML.

    With ``queue=True`` a queue worker sends the mail, so that a slow or broken mail server
    doesn't hold up or fail the request. The ``sync`` queue still sends it during the request.
    """

    async def _send_verification(user: Any, url: str) -> Any:
        with use_locale(preferred_locale(user)):
            email = Email().to(_extract_user_email(user))
            title = subject if subject is not None else tr("Verify Email Address")
            email.subject(title)
            email.text(tr("Verify your email address by visiting:\n{url}", url=url))
            if template is not None:
                email.view(template, {"user": user, "url": url})
            else:
                email.html(
                    notice_html(
                        title,
                        tr("Confirm that this email address is yours."),
                        tr("If you didn't create an account, ignore this mail."),
                        button=tr("Verify email address"),
                        url=url,
                    )
                )
            return await _deliver(mailer, email, queue=queue)

    return _send_verification
