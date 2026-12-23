"""Karu mail subsystem: safe Email builder, pluggable transports, Mailer, and auth bridges."""

from karu.mail.auth_emails import make_password_reset_sender, make_verification_sender
from karu.mail.builder import Email, Mailable
from karu.mail.manager import Mailer, MailInterceptorFn, PendingMail, SendMailJob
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
    ResendTransport,
    SESTransport,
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
    "Mailable",
    "Mailer",
    "MemoryTransport",
    "Message",
    "PendingMail",
    "ResendTransport",
    "SESTransport",
    "SendMailJob",
    "SmtpTransport",
    "Transport",
    "guard_header",
    "make_password_reset_sender",
    "make_verification_sender",
]
