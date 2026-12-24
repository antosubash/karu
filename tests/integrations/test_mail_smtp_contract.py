"""Live TCP SMTP contract tests for ``karu.mail.SmtpTransport``."""

from __future__ import annotations

import asyncio
import contextlib
import email.policy
import os
from dataclasses import dataclass
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses
from typing import Self

import httpx2
import pytest

from karu.mail import Address, Attachment, MailError, Message, SmtpTransport
from karu.testing.contracts import contract_mail_transport

_STANDARD_HEADERS = frozenset(
    {
        "from",
        "to",
        "cc",
        "bcc",
        "reply-to",
        "subject",
        "mime-version",
        "content-type",
        "content-transfer-encoding",
        "date",
        "message-id",
    }
)


def _extract_envelope_address(arg: str) -> str:
    """Parse an SMTP angle-bracket address from ``MAIL FROM:<...>`` or ``RCPT TO:<...>``."""
    colon_idx = arg.find(":")
    value = arg[colon_idx + 1 :].strip() if colon_idx != -1 else arg.strip()
    if value.startswith("<"):
        end = value.find(">")
        if end != -1:
            return value[1:end].strip()
    return value.split(" ", 1)[0].strip("<>")


@dataclass(frozen=True, slots=True)
class _CapturedSmtp:
    mail_from: str
    rcpt_tos: tuple[str, ...]
    raw_data: bytes
    parsed: EmailMessage


def _parse_addresses(header_values: list[str]) -> tuple[Address, ...]:
    result: list[Address] = []
    for name, addr in getaddresses(header_values):
        if addr:
            result.append(Address(email=addr, name=name))
    return tuple(result)


def _captured_to_message(item: _CapturedSmtp) -> Message:
    mime = item.parsed
    from_addrs = _parse_addresses(mime.get_all("From", []))
    from_addr = from_addrs[0] if from_addrs else Address(item.mail_from)
    to_addrs = _parse_addresses(mime.get_all("To", []))
    cc_addrs = _parse_addresses(mime.get_all("Cc", []))
    visible_emails = {a.email.lower() for a in (*to_addrs, *cc_addrs)}
    bcc_addrs = tuple(Address(rcpt) for rcpt in item.rcpt_tos if rcpt.lower() not in visible_emails)
    reply_addrs = _parse_addresses(mime.get_all("Reply-To", []))
    reply_to = reply_addrs[0] if reply_addrs else None

    text_body: str | None = None
    html_body: str | None = None
    attachments: list[Attachment] = []

    if mime.is_multipart():
        for part in mime.walk():
            if part.is_multipart():
                continue
            disposition = part.get_content_disposition()
            filename = part.get_filename()
            content_type = part.get_content_type()
            if disposition == "attachment" or filename is not None:
                payload = part.get_payload(decode=True)
                raw_bytes = payload if isinstance(payload, bytes) else b""
                cid = part.get("Content-ID")
                attachments.append(
                    Attachment(
                        filename=filename or "attachment.bin",
                        content=raw_bytes,
                        content_type=content_type,
                        inline=(disposition == "inline"),
                        content_id=str(cid).strip("<>") if cid else None,
                    )
                )
            elif content_type == "text/plain" and text_body is None:
                text_body = str(part.get_content())
            elif content_type == "text/html" and html_body is None:
                html_body = str(part.get_content())
    else:
        content_type = mime.get_content_type()
        content = str(mime.get_content())
        if content_type == "text/html":
            html_body = content
        else:
            text_body = content

    custom_headers = {k: str(v) for k, v in mime.items() if k.lower() not in _STANDARD_HEADERS}
    return Message(
        from_address=from_addr,
        to=to_addrs,
        cc=cc_addrs,
        bcc=bcc_addrs,
        reply_to=reply_to,
        subject=str(mime.get("Subject", "")),
        text=text_body,
        html=html_body,
        attachments=tuple(attachments),
        headers=custom_headers,
    )


class _SmtpCaptureServer:
    """Minimal RFC 5321 in-process asyncio TCP SMTP server capturing deliveries."""

    def __init__(self) -> None:
        self._server: asyncio.Server | None = None
        self.host: str = "127.0.0.1"
        self.port: int = 0
        self.captured: list[_CapturedSmtp] = []

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._handle_client, self.host, 0)
        sock = self._server.sockets[0]
        self.port = int(sock.getsockname()[1])
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    def to_messages(self) -> list[Message]:
        return [_captured_to_message(item) for item in self.captured]

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        mail_from = ""
        rcpt_tos: list[str] = []
        try:
            writer.write(b"220 localhost ESMTP KaruCapture\r\n")
            await writer.drain()

            while True:
                raw_line = await reader.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                upper = line.upper()

                if upper.startswith("EHLO"):
                    writer.write(
                        b"250-localhost\r\n250-SIZE 33554432\r\n250-8BITMIME\r\n250 SMTPUTF8\r\n"
                    )
                elif upper.startswith("HELO"):
                    writer.write(b"250 localhost\r\n")
                elif upper.startswith("MAIL FROM:"):
                    mail_from = _extract_envelope_address(line)
                    rcpt_tos = []
                    writer.write(b"250 2.1.0 OK\r\n")
                elif upper.startswith("RCPT TO:"):
                    rcpt_tos.append(_extract_envelope_address(line))
                    writer.write(b"250 2.1.5 OK\r\n")
                elif upper == "DATA":
                    writer.write(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                    await writer.drain()
                    data_chunks: list[bytes] = []
                    while True:
                        chunk = await reader.readline()
                        if not chunk or chunk in (b".\r\n", b".\n"):
                            break
                        if chunk.startswith(b".."):
                            chunk = chunk[1:]
                        data_chunks.append(chunk)
                    raw_data = b"".join(data_chunks)
                    parsed = BytesParser(policy=email.policy.default).parsebytes(raw_data)
                    self.captured.append(
                        _CapturedSmtp(
                            mail_from=mail_from,
                            rcpt_tos=tuple(rcpt_tos),
                            raw_data=raw_data,
                            parsed=parsed,
                        )
                    )
                    mail_from = ""
                    rcpt_tos = []
                    writer.write(b"250 2.0.0 OK\r\n")
                elif upper == "RSET":
                    mail_from = ""
                    rcpt_tos = []
                    writer.write(b"250 2.0.0 OK\r\n")
                elif upper == "NOOP":
                    writer.write(b"250 2.0.0 OK\r\n")
                elif upper == "STARTTLS":
                    writer.write(b"454 4.7.0 TLS not available\r\n")
                elif upper == "QUIT":
                    writer.write(b"221 2.0.0 Bye\r\n")
                    await writer.drain()
                    break
                else:
                    writer.write(b"502 5.5.1 Command not implemented\r\n")
                await writer.drain()
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()


async def test_mail_contract_smtp_inprocess() -> None:
    async with _SmtpCaptureServer() as server:
        transport = SmtpTransport(server.host, server.port, use_tls=False, start_tls=False)
        await contract_mail_transport(transport, inspect_sent=server.to_messages)

        assert len(server.captured) == 2
        plain, rich = server.captured
        assert plain.mail_from == "noreply@example.test"
        assert plain.rcpt_tos == ("alice@example.test",)
        assert rich.mail_from == "noreply@example.test"
        assert rich.rcpt_tos == ("bob@example.test", "cc@example.test", "bcc@example.test")
        assert "Bcc" not in rich.parsed


async def test_smtp_dot_unstuffing_over_real_tcp() -> None:
    async with _SmtpCaptureServer() as server:
        transport = SmtpTransport(server.host, server.port, use_tls=False, start_tls=False)
        body = ".leading dot\n..double dot\nplain line"
        await transport.send(
            Message(
                from_address=Address("sender@example.test"),
                to=(Address("dest@example.test"),),
                subject="Dot Stuffing",
                text=body,
            )
        )
        msgs = server.to_messages()
        assert len(msgs) == 1
        assert (msgs[0].text or "").strip().splitlines() == body.splitlines()


async def test_smtp_starttls_refusal_raises_mail_error() -> None:
    async with _SmtpCaptureServer() as server:
        transport = SmtpTransport(server.host, server.port, use_tls=False, start_tls=True)
        msg = Message(
            from_address=Address("sender@example.test"),
            to=(Address("dest@example.test"),),
            subject="TLS Required",
            text="Should fail when server does not support STARTTLS.",
        )
        with pytest.raises(MailError, match="SMTP delivery failed"):
            await transport.send(msg)


async def test_mail_contract_smtp_live_mailpit() -> None:
    host = os.environ.get("KARU_TEST_SMTP_HOST", "").strip()
    if not host:
        pytest.skip("KARU_TEST_SMTP_HOST not set")

    port = int(os.environ.get("KARU_TEST_SMTP_PORT", "51025"))
    transport = SmtpTransport(host, port, use_tls=False, start_tls=False)
    await contract_mail_transport(transport)

    mailpit_url = (
        os.environ.get("KARU_TEST_MAILPIT_API") or os.environ.get("KARU_TEST_MAILPIT_URL") or ""
    ).strip()
    if not mailpit_url:
        return

    base = mailpit_url.rstrip("/")
    async with httpx2.AsyncClient(timeout=5.0) as client:
        resp = await client.get(f"{base}/api/v1/messages", params={"limit": 50})
        resp.raise_for_status()
        messages = resp.json().get("messages", [])
        subjects = {m.get("Subject") for m in messages}
        assert "Contract Plain" in subjects
        assert "Contract Rich" in subjects
        rich_meta = next(m for m in messages if m.get("Subject") == "Contract Rich")
        detail_resp = await client.get(f"{base}/api/v1/message/{rich_meta['ID']}")
        detail_resp.raise_for_status()
        detail = detail_resp.json()
        assert "Plain fallback body." in detail.get("Text", "")
        assert "<p>HTML body.</p>" in detail.get("HTML", "")
        assert any(a.get("FileName") == "report.txt" for a in detail.get("Attachments", []))
