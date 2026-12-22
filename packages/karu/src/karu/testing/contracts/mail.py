"""Reusable backend-agnostic contract suite for ``karu.mail.Transport`` drivers."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from karu.mail.message import Address, Attachment, Message
from karu.mail.transports import Transport
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_mail_transport"]


async def contract_mail_transport(
    transport: Transport,
    *,
    inspect_sent: Callable[[], Sequence[Message]] | None = None,
) -> None:
    """Verify ``Transport.send()`` handles plain, multipart, attachment, and header deliveries."""
    check(isinstance(transport, Transport), "transport must satisfy karu.mail.Transport")

    plain = Message(
        from_address=Address("noreply@example.test", "Karu"),
        to=(Address("alice@example.test", "Alice"),),
        subject="Contract Plain",
        text="Hello from Karu mail contract.",
    )
    await transport.send(plain)

    rich = Message(
        from_address=Address("noreply@example.test", "Karu"),
        to=(Address("bob@example.test"),),
        cc=(Address("cc@example.test"),),
        bcc=(Address("bcc@example.test"),),
        reply_to=Address("support@example.test", "Support"),
        subject="Contract Rich",
        text="Plain fallback body.",
        html="<p>HTML body.</p>",
        attachments=(
            Attachment(
                filename="report.txt",
                content=b"contract-attachment",
                content_type="text/plain",
            ),
        ),
        headers={"X-Contract-Id": "mail-001"},
    )
    await transport.send(rich)

    if inspect_sent is not None:
        recorded = list(inspect_sent())
        check(len(recorded) >= 2, "inspect_sent() must return at least 2 recorded messages")
        tail = recorded[-2:]
        check(tail[0].subject == "Contract Plain", "first message subject mismatch")
        check(
            (tail[0].text or "").strip() == "Hello from Karu mail contract.",
            "first message plain body mismatch",
        )
        check(
            tail[0].all_recipients() == ("alice@example.test",),
            "first message recipients mismatch",
        )
        check(tail[1].subject == "Contract Rich", "second message subject mismatch")
        check(
            (tail[1].text or "").strip() == "Plain fallback body.",
            "second message plain body mismatch",
        )
        check(
            (tail[1].html or "").strip() == "<p>HTML body.</p>",
            "second message html body mismatch",
        )
        check(
            tail[1].reply_to is not None and tail[1].reply_to.email == "support@example.test",
            "second message reply_to mismatch",
        )
        check(
            tail[1].all_recipients() == ("bob@example.test", "cc@example.test", "bcc@example.test"),
            "second message recipients mismatch",
        )
        check(tail[1].headers.get("X-Contract-Id") == "mail-001", "custom header mismatch")
        check(len(tail[1].attachments) == 1, "attachment count mismatch")
        check(tail[1].attachments[0].filename == "report.txt", "attachment filename mismatch")
        check(
            tail[1].attachments[0].content == b"contract-attachment",
            "attachment content mismatch",
        )
