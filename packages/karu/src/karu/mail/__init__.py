"""Karu mail subsystem: safe Email builder, pluggable transports, Mailer, and auth bridges."""

from karu.mail._auth_html import branded_html, notice_html
from karu.mail.auth_emails import make_password_reset_sender, make_verification_sender
from karu.mail.builder import Email, Mailable
from karu.mail.manager import Mailer, MailInterceptorFn, MailSent, PendingMail, SendMailJob
from karu.mail.message import (
    Address,
    Attachment,
    MailError,
    Message,
    guard_header,
)
from karu.mail.transports import (
    DiscardTransport,
    LogTransport,
    MemoryTransport,
    SmtpTransport,
    Transport,
)

__all__ = [
    "Address",
    "Attachment",
    "DiscardTransport",
    "Email",
    "LogTransport",
    "MailError",
    "MailInterceptorFn",
    "MailSent",
    "Mailable",
    "Mailer",
    "MemoryTransport",
    "Message",
    "PendingMail",
    "SendMailJob",
    "SmtpTransport",
    "Transport",
    "branded_html",
    "guard_header",
    "make_password_reset_sender",
    "make_verification_sender",
    "notice_html",
]
