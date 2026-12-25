"""Mails the link that sets a new password."""

from __future__ import annotations

from karu import require_app
from karu.auth import PasswordBroker
from karu.mail import make_password_reset_sender


async def send_password_reset_link(email: str) -> None:
    """Queue the mail, or do nothing for an unknown address or one that just got a link."""
    app = require_app()
    sender = make_password_reset_sender(app.mail, queue=True)
    broker = PasswordBroker(app.db, app.users, app.hasher, on_send_reset=sender)
    await broker.send_reset_link(
        email, lambda token: app.url_for("password.reset", token=token, email=email)
    )
