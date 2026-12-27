"""Direct behavioral tests for ``karu.mail.auth_emails`` senders."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from karu import Options
from karu.brand import Brand, ColorPair, ColorValue, ThemeTokens
from karu.config.env import read_testing_env
from karu.mail.auth_emails import make_password_reset_sender, make_verification_sender
from karu.mail.manager import Mailer
from karu.mail.message import Address
from karu.mail.transports import MemoryTransport
from karu.testing import TestClient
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
    assert first.html is not None and 'href="https://app.test/reset/tok-123"' in first.html

    assert second.all_recipients() == ("bob@example.test",)
    assert second.text is not None and "tok-456" in second.text
    assert second.html is not None and "tok-456" in second.html
    assert "<a " not in second.html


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
    assert plain_msg.html is not None and 'href="https://app.test/verify/1"' in plain_msg.html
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


@pytest.mark.parametrize(
    ("accent", "expected"),
    [
        (ColorPair("#990000", "#ff9999"), "#990000"),
        ("oklch(45% 0.2 25)", "#0b6072"),  # many mail apps only know plain colors
    ],
)
async def test_auth_emails_have_the_name_and_light_colors_of_the_brand(
    accent: ColorValue, expected: str
) -> None:
    brand = Brand(name="Bread & Co", tokens=ThemeTokens(accent=accent))
    async with TestClient(Options(env=read_testing_env({}), brand=brand)) as client:
        with client.fake_mail() as mail:
            async with client.app.scope():
                send = make_verification_sender(client.app.mail)
                await send(_AttrUser("ada@example.test"), "https://app.test/v?a=1&b=2")
        page = mail.sent_messages()[0].html or ""
    assert "Bread &amp; Co" in page
    assert f'<td bgcolor="{expected}"' in page
    assert 'href="https://app.test/v?a=1&amp;b=2"' in page
    assert "light-dark(" not in page
    assert "oklch(" not in page
    assert "<style" not in page


async def _mail_of(brand: Brand, locale: str = "en", subject: str | None = None) -> str:
    import dataclasses

    async with TestClient(
        Options(
            env=read_testing_env({}),
            configure=lambda cfg, _: dataclasses.replace(
                cfg, app=dataclasses.replace(cfg.app, locale=locale)
            ),
            brand=brand,
        )
    ) as client:
        with client.fake_mail() as mail:
            async with client.app.scope():
                send = make_verification_sender(client.app.mail, subject=subject)
                await send(_AttrUser("ada@example.test"), "https://app.test/v")
        return mail.sent_messages()[0].html or ""


@pytest.mark.parametrize(
    ("tokens", "ink", "surface", "accent"),
    [
        # The accent can't be used, the dark surfaces can.
        (
            ThemeTokens(
                bg="#111",
                surface="#181818",
                ink="#eee",
                ink_muted="#bbb",
                border="#333",
                accent="oklch(80% 0.1 200)",
                color_scheme="dark",
            ),
            "#eee",
            "#181818",
            "#0b6072",
        ),
        # One border can't be used, so all colors of the page are Karu's.
        (
            ThemeTokens(
                surface="#181818",
                ink="#eee",
                border="rgb(51 51 51)",
                accent="#6fc9dc",
                on_accent="#000",
            ),
            "#10201f",
            "#ffffff",
            "#6fc9dc",
        ),
    ],
)
async def test_auth_emails_replace_colors_that_belong_together(
    tokens: ThemeTokens, ink: str, surface: str, accent: str
) -> None:
    page = await _mail_of(Brand(tokens=tokens))
    assert f'bgcolor="{surface}" style="border' in page
    assert f'<a href="https://app.test/v" dir="ltr" style="color:{ink};' in page
    assert f'<td bgcolor="{accent}"' in page


async def test_auth_emails_escape_the_subject_and_follow_the_direction_of_the_language() -> None:
    page = await _mail_of(Brand(), "ar", subject="Verify <b>now</b>")
    assert "Verify &lt;b&gt;now&lt;/b&gt;" in page and "<b>" not in page
    assert '<table role="presentation" dir="rtl"' in page
    assert '<td align="right">' in page
