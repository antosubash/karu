"""What the mail of an invitation says, when it goes out, and what its failure leaves."""

from __future__ import annotations

import traceback
from dataclasses import replace
from pathlib import Path

import pytest
from karu import StartupError, db
from karu.i18n import use_locale
from karu.mail import MemoryTransport, Message
from teams_app import Browser, add_user
from teams_models import TEAM_ROLES, new_team, team_options

from karu_teams import (
    TeamsPackage,
    accept_invitation,
    find_invitation,
    invitations_of,
    invite,
    rename_team,
    resend_invitation,
)

GUEST = "guest@example.com"
FLAG = "\U0001f3f4\U000e0067\U000e0062\U000e0077\U000e006c\U000e0073\U000e007f"  # of Wales


async def _mail_for(name: str, *, language: str = "en", locales: Path | None = None) -> Message:
    """Return the mail of an invitation to a team with this name."""
    options = replace(
        team_options(APP_URL="https://shop.example/app"),
        configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, name="Shop & Co")),
    )
    if locales is not None:
        (locales / language / "LC_MESSAGES").mkdir(parents=True)
        (locales / language / "LC_MESSAGES" / "messages.po").write_text('msgid ""\nmsgstr ""\n')
        options = replace(options, locales_path=str(locales))
    async with Browser(options) as client, client.refresh_database():
        with client.fake_mail() as mail, use_locale(language):
            team, users = await new_team()
            await rename_team(team, name)
            await invite(team, GUEST, "member", by=users["olga"])
            await client.wait_background()
        (message,) = mail.queued_messages()
    return message


async def test_the_mail_says_who_asks_and_links_to_the_app() -> None:
    message = await _mail_for("Acme")
    assert message.all_recipients() == (GUEST,)
    assert message.subject == "Shop & Co: invitation to the team “Acme”"
    assert message.text is not None
    assert message.html is not None
    assert "You are invited to the team “Acme” on Shop & Co." in message.text
    assert "https://shop.example/app/join?token=" in message.text
    assert "works for 7 days" in message.text
    assert 'href="https://shop.example/app/join?token=' in message.html
    assert "on Shop &amp; Co." in message.html
    assert "olga" not in message.text + message.html
    assert "Shop &amp; Co</p>" in message.html  # the name above the card of branded mails


async def test_the_mail_is_in_the_language_of_who_invites(tmp_path: Path) -> None:
    message = await _mail_for("Acme", language="es", locales=tmp_path)
    assert message.subject == "Shop & Co: invitación al equipo «Acme»"
    assert message.text is not None
    assert message.html is not None
    for english in ("You are", "Open this", "The link works", "If you", "See the"):
        assert english not in message.text + message.html
    assert '<html lang="es"' in message.html


async def test_the_name_of_a_team_can_not_pass_for_something_else() -> None:
    message = await _mail_for("<a href='//evil.example'>Log in</a> www.evil.example ok@evil.co")
    assert message.html is not None
    assert "<a href='" not in message.html
    assert message.html.count("<a href=") == 2
    for body in (message.html, message.text or ""):
        assert "evil.example" not in body
        assert "ok@evil" not in body
    # A line break would end a header, and the others break or turn around the text.
    message = await _mail_for("A\r\nBcc: b@example.com\x00\u202e Inc.")
    assert message.subject == "Shop & Co: invitation to the team “A Bcc: b@example.com Inc.”"
    assert "\x00" not in (message.text or "")
    message.to_email_message()


@pytest.mark.parametrize(
    "name", ["\U0001fae9", FLAG + " Cymru", "\u05e6\u05d5\u05d5\u05ea C++\u200f"]
)
async def test_the_mail_has_the_whole_name(name: str) -> None:
    message = await _mail_for(name)
    for text in (message.subject, message.text, message.html):
        assert name in (text or "")


async def test_a_url_of_the_apps_own() -> None:
    package = TeamsPackage(team_roles=TEAM_ROLES, invitation_url="https://my.example/#/t/{token}")
    async with Browser(team_options(package)) as client, client.refresh_database():
        with client.fake_mail() as mail:
            team, users = await new_team()
            await invite(team, GUEST, "member", by=users["olga"])
            await client.wait_background()
            (message,) = mail.queued_messages()
            assert "\nhttps://my.example/#/t/" in (message.text or "")


@pytest.mark.parametrize(
    "url",
    [
        "/join",
        "/join/{token}",  # the logs keep the path
        "/{token}?t={token}",
        "/join?a={token}&b={token}",
        "join?token={token}",
        "//evil.example?t={token}",
        "javascript:x?{token}",
    ],
)
async def test_a_url_that_can_not_work_stops_the_app(url: str) -> None:
    with pytest.raises(StartupError, match="invitation_url"):
        async with Browser(team_options(TeamsPackage(invitation_url=url))):
            pass


async def test_nothing_is_mailed_if_the_transaction_fails() -> None:
    async with Browser(team_options()) as client, client.refresh_database():
        with client.fake_mail() as mail:
            team, users = await new_team()
            with pytest.raises(RuntimeError):
                async with db.transaction():
                    await invite(team, GUEST, "member", by=users["olga"])
                    await client.wait_background()
                    mail.assert_nothing_outgoing()
                    raise RuntimeError
            await client.wait_background()
            mail.assert_nothing_outgoing()
            assert await invitations_of(team) == ()


def _token(message: Message) -> str:
    return (message.text or "").partition("token=")[2].split()[0]


async def test_a_mail_that_fails_can_be_sent_again(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken(MemoryTransport):
        """A mail server that is down at first."""

        lost: Message | None = None
        is_down = True

        async def send(self, message: Message) -> None:
            if self.is_down:
                self.lost = message
                raise OSError("The mail server is down.")
            await super().send(message)

    class Reporter:
        """Keeps what the app would log."""

        def __init__(self) -> None:
            self.errors: list[BaseException] = []

        async def report(self, exc: BaseException, **_context: object) -> None:
            self.errors.append(exc)

    server, reporter = Broken(), Reporter()
    options = replace(team_options(MAIL_MAILER="post"), mailers={"post": server})
    async with Browser(options) as client, client.refresh_database():
        monkeypatch.setattr(client.app, "error_reporter", reporter)
        team, users = await new_team()
        sent = await invite(team, GUEST, "member", by=users["olga"])
        await client.wait_background()
        assert server.messages == []
        assert len(await invitations_of(team)) == 1
        assert server.lost is not None
        (error,) = reporter.errors
        assert str(error) == "The mail server is down."
        assert _token(server.lost) not in "".join(traceback.format_exception(error))
        server.is_down = False
        await resend_invitation(team, sent.id, by=users["olga"])
        await client.wait_background()
        (message,) = server.messages
        token = _token(message)
        assert await find_invitation(token) is not None
        assert (await accept_invitation(token, await add_user(GUEST))).id == team.id
