"""Mail transport protocol and implementations (log, discard, memory, SMTP)."""

from __future__ import annotations

import logging
import sys
import unicodedata
from typing import Any, Protocol, runtime_checkable

from karu._internal.json import SecretStr
from karu.mail.message import MailError, Message

__all__ = [
    "DiscardTransport",
    "LogTransport",
    "MemoryTransport",
    "SmtpTransport",
    "Transport",
]


@runtime_checkable
class Transport(Protocol):
    """Async delivery backend for finalized mail Messages."""

    async def send(self, message: Message) -> None: ...


class LogTransport:
    """Write outbound mail summaries to a structured/stdlib logger without sending.

    With ``show_body`` it also prints the whole message to stderr, so that the links in it can
    be opened in local development. They are secrets: never turn it on where stderr is kept.
    The body is not given to the logger, whose redaction would break the links and whose
    handlers may send records elsewhere.
    """

    def __init__(self, logger: Any = None, *, show_body: bool = False) -> None:
        self._logger: Any = logger if logger is not None else logging.getLogger("karu.mail")
        self._show_body = show_body

    async def send(self, message: Message) -> None:
        to_list = ", ".join(a.email for a in message.to)
        if hasattr(self._logger, "bind"):
            self._logger.info(
                "mail.sent",
                from_address=message.from_address.email,
                to=to_list,
                subject=message.subject,
                attachments=len(message.attachments),
            )
        else:
            self._logger.info(
                "mail.sent from=%s to=%s subject=%r attachments=%d",
                message.from_address.email,
                to_list,
                message.subject,
                len(message.attachments),
            )
        if self._show_body:
            sys.stderr.write(_preview(message))


def _preview(message: Message) -> str:
    """The message as printed for a developer; mail can hold user input, so no control codes."""
    body = message.text if message.text is not None else (message.html or "")
    text = "\n".join(
        (
            "----- mail (not sent) -----",
            f"To: {', '.join(message.all_recipients())}",
            f"Subject: {message.subject}",
            "",
            body.rstrip(),
            "----- end of mail -----",
        )
    )
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) != "Cc") + "\n"


class DiscardTransport:
    """No-op mail transport that silently discards every message."""

    async def send(self, message: Message) -> None:
        return None


class MemoryTransport:
    """In-memory mail transport storing sent Messages for inspection in tests."""

    def __init__(self) -> None:
        self.messages: list[Message] = []

    async def send(self, message: Message) -> None:
        self.messages.append(message)

    def clear(self) -> None:
        self.messages.clear()


class SmtpTransport:
    """Async SMTP transport lazy-importing ``aiosmtplib`` only when sending."""

    def __init__(
        self,
        host: str,
        port: int = 587,
        *,
        username: str | None = None,
        password: SecretStr | None = None,
        use_tls: bool = False,
        start_tls: bool = True,
        timeout: float = 30.0,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.username = username.strip() if isinstance(username, str) and username.strip() else None
        self._password = password
        self.use_tls = bool(use_tls)
        # Implicit TLS already encrypts the connection; the client library refuses both.
        self.start_tls = bool(start_tls) and not self.use_tls
        self.timeout = float(timeout)

    async def send(self, message: Message) -> None:
        try:
            import aiosmtplib
        except ImportError as exc:
            raise ImportError(
                "SmtpTransport requires the optional 'mail' extra: pip install 'karu[mail]'."
            ) from exc

        email_msg = message.to_email_message()
        raw_pw = self._password.get_secret_value() if self._password is not None else ""
        password = raw_pw or None
        recipients = list(message.all_recipients())
        if not recipients:
            raise MailError("Cannot send email with no recipients.")

        try:
            await aiosmtplib.send(
                email_msg,
                sender=message.from_address.email,
                recipients=recipients,
                hostname=self.host,
                port=self.port,
                username=self.username,
                password=password,
                use_tls=self.use_tls,
                start_tls=self.start_tls,
                timeout=self.timeout,
            )
        except (aiosmtplib.SMTPException, OSError) as exc:
            raise MailError(f"SMTP delivery failed: {exc}") from exc
