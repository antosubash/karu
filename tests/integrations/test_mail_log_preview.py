"""The log mailer shows mail bodies only in local development."""

from __future__ import annotations

import pytest

from karu import App, Options
from karu.config import AppConfig, Config
from karu.mail import Email, LogTransport

LINK = "http://localhost/reset-password?token=abc123&email=a%40example.com"


def _email() -> Email:
    return Email().to("a@example.com").subject("Reset Password").text(f"Open:\n{LINK}")


@pytest.mark.parametrize("env", ["local", " LOCAL "])
async def test_local_app_prints_the_link_unredacted(
    env: str, capsys: pytest.CaptureFixture[str]
) -> None:
    app = App(Options(config=Config(app=AppConfig(env=env))))

    await app.mail.send(_email())

    out = capsys.readouterr()
    assert LINK in out.err
    assert "To: a@example.com" in out.err
    assert LINK not in out.out


@pytest.mark.parametrize("env", ["production", "prod", "staging", "testing", ""])
async def test_other_environments_never_write_the_body(
    env: str, capsys: pytest.CaptureFixture[str]
) -> None:
    app = App(Options(config=Config(app=AppConfig(env=env))))

    await app.mail.send(_email())

    out = capsys.readouterr()
    assert "abc123" not in out.out + out.err


async def test_preview_drops_terminal_control_codes(capsys: pytest.CaptureFixture[str]) -> None:
    message = Email().to("a@example.com").subject("Hi").text("a\x1b[2Jb\r\nc")
    app = App()

    await LogTransport(show_body=True).send(app.mail.resolve(message))

    err = capsys.readouterr().err
    assert "\x1b" not in err
    assert "a[2Jb\nc" in err
