"""Direct behavioral tests for ``karu.mail.auth_emails`` senders."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from karu.mail.auth_emails import make_password_reset_sender, make_verification_sender
from karu.mail.manager import Mailer
from karu.mail.message import Address
from karu.mail.transports import MemoryTransport
from karu.view.engine import ViewEngine


@dataclass
class _AttrUser:
    email: str


@dataclass
class _MethodUser:
    raw: str

    def auth_email(self) -> str:
        return self.raw


@dataclass
class _NoEmailUser:
    name: str


def _make_mailer(tmp_path: Path | None = None) -> tuple[Mailer, MemoryTransport]:
    transport = MemoryTransport()
    views = ViewEngine(tmp_path) if tmp_path is not None else None
    mailer = Mailer(
        {"default": transport},
        default="default",
        default_from=Address("noreply@example.test", "Karu"),
        views=views,
    )
    return mailer, transport


async def test_password_reset_sender_url_and_token_fallback() -> None:
    mailer, transport = _make_mailer()
    sender = make_password_reset_sender(mailer, subject="Reset Now")

    await sender(_AttrUser("alice@example.test"), "tok-123", "https://app.test/reset/tok-123")
    await sender(_MethodUser("bob@example.test"), "tok-456", "")

    assert len(transport.messages) == 2
    first, second = transport.messages
    assert first.subject == "Reset Now"
    assert first.all_recipients() == ("alice@example.test",)
    assert first.text is not None and "https://app.test/reset/tok-123" in first.text
    assert first.html is None

    assert second.all_recipients() == ("bob@example.test",)
    assert second.text is not None and "tok-456" in second.text


async def test_password_reset_sender_renders_html_template(tmp_path: Path) -> None:
    (tmp_path / "reset.html").write_text(
        "<p>Reset {{ token }} at <a href='{{ url }}'>link</a></p>",
        encoding="utf-8",
    )
    mailer, transport = _make_mailer(tmp_path)
    sender = make_password_reset_sender(mailer, template="reset.html")

    await sender(_AttrUser("alice@example.test"), "tok-789", "https://app.test/reset/tok-789")

    assert len(transport.messages) == 1
    msg = transport.messages[0]
    assert msg.html is not None and "tok-789" in msg.html
    assert "https://app.test/reset/tok-789" in msg.html
    assert msg.text is not None and "https://app.test/reset/tok-789" in msg.text


async def test_verification_sender_text_and_html_template(tmp_path: Path) -> None:
    (tmp_path / "verify.html").write_text(
        "<a href='{{ url }}'>Verify {{ user.email }}</a>",
        encoding="utf-8",
    )
    mailer, transport = _make_mailer(tmp_path)
    plain_sender = make_verification_sender(mailer)
    html_sender = make_verification_sender(
        mailer, subject="Confirm Account", template="verify.html"
    )

    user = _AttrUser("carol@example.test")
    await plain_sender(user, "https://app.test/verify/1")
    await html_sender(user, "https://app.test/verify/2")

    assert len(transport.messages) == 2
    plain_msg, html_msg = transport.messages
    assert plain_msg.subject == "Verify Email Address"
    assert plain_msg.html is None
    assert plain_msg.text is not None and "https://app.test/verify/1" in plain_msg.text

    assert html_msg.subject == "Confirm Account"
    assert html_msg.html is not None
    assert "Verify carol@example.test" in html_msg.html
    assert "https://app.test/verify/2" in html_msg.html


async def test_auth_emails_can_be_sent_by_a_queue_worker() -> None:
    mailer, transport = _make_mailer()
    calls: list[tuple[str, str]] = []
    mailer.set_interceptor(lambda how, call: calls.append((how, call["message"].subject)))
    user = _AttrUser("alice@example.test")
    for queue in (True, False):
        await make_password_reset_sender(mailer, subject="Reset", queue=queue)(user, "t", "url")
        await make_verification_sender(mailer, subject="Verify", queue=queue)(user, "url")

    assert calls == [("queue", "Reset"), ("queue", "Verify"), ("send", "Reset"), ("send", "Verify")]
    assert not transport.messages


async def test_auth_email_senders_reject_users_without_email() -> None:
    mailer, _ = _make_mailer()
    reset_sender = make_password_reset_sender(mailer)
    verify_sender = make_verification_sender(mailer)

    with pytest.raises(ValueError, match="Cannot determine email address"):
        await reset_sender(_NoEmailUser("ghost"), "tok", "https://app.test/reset")

    with pytest.raises(ValueError, match="Cannot determine email address"):
        await verify_sender(_AttrUser(""), "https://app.test/verify")
