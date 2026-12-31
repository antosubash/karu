"""Mail watcher capturing ``MailSent`` events with scrubbed preview metadata."""

from __future__ import annotations

from karu.mail import MailSent

from karu_monitor.privacy import family_hash_of
from karu_monitor.recorder import PendingEntry, ensure_batch, is_recording_paused

__all__ = ["on_mail_sent"]


def on_mail_sent(event: MailSent) -> None:
    """Record a delivered email (subject, recipients, mailer, and scrubbed text/HTML preview)."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return
    batch.add(
        PendingEntry(
            type="mail",
            summary=event.subject or "(no subject)",
            status="sent",
            family_hash=family_hash_of("mail", event.mailer, event.subject),
            tags=[f"mailer:{event.mailer}"],
            content={
                "subject": event.subject,
                "to": list(event.to),
                "from": event.from_address,
                "mailer": event.mailer,
                "text": event.text,
                "html": event.html,
            },
        )
    )
