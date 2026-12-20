"""Mail transport protocol and implementations (log, discard, memory, SMTP, Resend)."""

from __future__ import annotations

import base64
import logging
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

import httpx

from karu._internal.fakes import active_http_fake
from karu._internal.json import SecretStr
from karu.mail.message import MailError, Message

__all__ = [
    "DiscardTransport",
    "LogTransport",
    "MemoryTransport",
    "ResendTransport",
    "SmtpTransport",
    "Transport",
]


@runtime_checkable
class Transport(Protocol):
    """Async delivery backend for finalized mail Messages."""

    async def send(self, message: Message) -> None: ...


class LogTransport:
    """Write outbound mail summaries to a structured/stdlib logger without sending."""

    def __init__(self, logger: Any = None) -> None:
        self._logger: Any = logger if logger is not None else logging.getLogger("karu.mail")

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
        self.start_tls = bool(start_tls)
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


class ResendTransport:
    """HTTPS-only Resend API transport with redirects disabled."""

    def __init__(
        self,
        api_key: SecretStr,
        *,
        endpoint: str = "https://api.resend.com/emails",
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
        allow_http_for_testing: bool = False,
    ) -> None:
        scheme = urlsplit(endpoint).scheme.lower()
        if scheme != "https" and not (allow_http_for_testing and scheme == "http"):
            raise ValueError(f"ResendTransport requires an https:// endpoint (got {endpoint!r}).")
        self._api_key = api_key
        self._endpoint = endpoint
        self._timeout = float(timeout)
        self._transport = transport

    @staticmethod
    def _build_payload(message: Message) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "from": message.from_address.format(),
            "to": [a.format() for a in message.to],
            "subject": message.subject,
        }
        if message.cc:
            payload["cc"] = [a.format() for a in message.cc]
        if message.bcc:
            payload["bcc"] = [a.format() for a in message.bcc]
        if message.reply_to is not None:
            payload["reply_to"] = message.reply_to.format()
        if message.text is not None:
            payload["text"] = message.text
        if message.html is not None:
            payload["html"] = message.html
        if message.headers:
            payload["headers"] = dict(message.headers)
        if message.attachments:
            payload["attachments"] = [
                {
                    "filename": att.filename,
                    "content": base64.b64encode(att.content).decode("ascii"),
                    "content_type": att.content_type,
                    **({"content_id": att.content_id} if att.content_id is not None else {}),
                }
                for att in message.attachments
            ]
        return payload

    async def send(self, message: Message) -> None:
        api_key = self._api_key.get_secret_value().strip()
        if not api_key:
            raise MailError("ResendTransport requires a non-empty API key.")
        payload = self._build_payload(message)
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        transport = self._transport
        if transport is None:
            fake = active_http_fake()
            if fake is not None:
                transport = fake.transport()
        try:
            async with httpx.AsyncClient(
                follow_redirects=False,
                timeout=self._timeout,
                transport=transport,
            ) as client:
                response = await client.post(self._endpoint, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise MailError(f"Resend API request failed: {type(exc).__name__}") from exc
        if response.status_code < 200 or response.status_code >= 300:
            raise MailError(f"Resend API rejected message with HTTP {response.status_code}.")
