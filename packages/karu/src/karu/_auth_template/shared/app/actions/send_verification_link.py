"""Mails a user the link that verifies their address."""

from __future__ import annotations

from karu import require_app
from karu.auth import send_verification_email
from karu.mail import make_verification_sender

from app.models import User


async def send_verification_link(user: User) -> None:
    """Queue the mail with a signed link that works for an hour."""
    app = require_app()
    sender = make_verification_sender(app.mail, queue=True)
    await send_verification_email(app, user, "verification.verify", sender)
