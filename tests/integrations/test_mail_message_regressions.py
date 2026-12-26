"""Regression tests: address and header validation, MIME structure, SMTP TLS and MailFake."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from email import message_from_bytes, policy
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, cast

import pytest

from karu import App, Options
from karu.config.env import read_testing_env
from karu.mail import (
    Address,
    Attachment,
    Email,
    Mailer,
    MemoryTransport,
    Message,
    SmtpTransport,
)
from karu.notification import DatabaseNotificationChannel, notifications_migration
from karu.testing import MailFake, TestClient

SENDER = Address("noreply@example.test", "Karu")
LOGO = Attachment("logo.png", b"png", "image/png", inline=True, content_id="logo")
REPORT = Attachment("report.csv", b"a;b", "text/csv; charset=latin-1")


@pytest.mark.parametrize(
    "bad",
    [
        "a,b@example.test",
        "Bob <bob@example.test>",
        "bob@example.test> SIZE=1",
        "bob smith@example.test",
        "a@b@example.test",
        "bob@",
        "@example.test",
        "é@example.test (hi)",
        "",
    ],
)
def test_address_accepts_exactly_one_mailbox(bad: str) -> None:
    with pytest.raises(ValueError, match="Invalid email address"):
        Address(bad)


def test_address_keeps_only_the_mailbox() -> None:
    assert Address("bob@example.test (hi)").email == "bob@example.test"
    assert Address("zoë@example.test").email == "zoë@example.test"


def test_malformed_content_type_parameter_keeps_the_type() -> None:
    for given, expected in (
        ("application/pdf; name=my report.pdf", "application/pdf"),
        ("nonsense", "application/octet-stream"),
        ("text/;x", "application/octet-stream"),
    ):
        built = Message(SENDER, attachments=(Attachment("a", b"x", given),)).to_email_message()
        assert [part.get_content_type() for part in built.iter_attachments()] == [expected]


def test_explicit_name_replaces_the_one_in_the_string() -> None:
    message = Mailer().resolve(Email().from_("Bob <bob@example.test>", "Robert"))
    assert message.from_address == Address("bob@example.test", "Robert")


def test_named_recipient_on_an_international_domain_can_be_built() -> None:
    message = Message(SENDER, to=(Address("zoe@bücher.test", 'Zoë "Z", K'),), text="Hi")
    assert message.to_email_message()["To"].addresses[0].display_name == 'Zoë "Z", K'


@pytest.mark.parametrize("name", ["Subject", "bcc", "Content-Type", "MIME-Version", "X Bad", "X:"])
def test_custom_headers_cannot_replace_built_ones(name: str) -> None:
    with pytest.raises(ValueError, match="header"):
        Email().header(name, "x")
    with pytest.raises(ValueError, match="header"):
        Message(SENDER, headers={name: "x"})


async def test_messages_carry_a_date_and_message_id() -> None:
    async with TestClient(Options()) as client:
        client.travel(3600)
        async with client.app.scope():
            built = Message(SENDER, text="Hi").to_email_message()
    sent_at = parsedate_to_datetime(built["Date"])
    assert (sent_at - datetime.now(UTC)).total_seconds() > 3000  # the app clock, not the system's
    assert built["Message-ID"].endswith("@example.test>")

    own = {"Message-ID": "<1@example.test>", "Date": "Thu, 24 Dec 2026 10:00:00 +0000"}
    built = Message(SENDER, text="Hi", headers=own).to_email_message()
    assert built.get_all("Message-ID") == ["<1@example.test>"]
    assert len(built.get_all("Date") or []) == 1


@pytest.mark.parametrize("text", [None, "Hi"])
@pytest.mark.parametrize("attachments", [(REPORT, LOGO), (LOGO, REPORT)])
def test_inline_images_work_in_any_attachment_order(
    text: str | None, attachments: tuple[Attachment, ...]
) -> None:
    message = Message(SENDER, text=text, html="<img src='cid:logo'>", attachments=attachments)
    built = message.to_email_message()
    parts = {part.get_content_type(): part for part in built.walk()}
    assert "multipart/related" in parts
    assert parts["image/png"]["Content-ID"] == "<logo>"
    assert [part.get_filename() for part in built.iter_attachments()] == ["report.csv"]
    assert parts["text/csv"].get_param("charset") == "latin-1"


def test_inline_part_without_an_id_does_not_block_related_images() -> None:
    plain = Attachment("a.png", b"a", "image/png", inline=True)
    built = Message(SENDER, html="<p>", attachments=(plain, LOGO)).to_email_message()
    assert "multipart/related" in [part.get_content_type() for part in built.walk()]


def test_lists_are_accepted_and_serialized_like_tuples() -> None:
    lists: dict[str, Any] = {"to": [SENDER], "attachments": [LOGO]}
    message = Message(SENDER, **lists)
    assert message == Message(SENDER, to=(SENDER,), attachments=(LOGO,))
    assert Message.from_json_dict(message.to_json_dict()) == message


def test_queued_message_round_trips_and_is_validated_again() -> None:
    message = Message(SENDER, to=(SENDER,), text="Hi", attachments=(LOGO,), headers={"X-A": "1"})
    payload = json.loads(json.dumps(message.to_json_dict()))
    assert Message.from_json_dict(payload) == message
    with pytest.raises(ValueError, match="control character"):
        Message.from_json_dict({**payload, "subject": "a\r\nBcc: x@example.test"})


async def test_implicit_tls_needs_no_second_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    aiosmtplib = pytest.importorskip("aiosmtplib")
    seen: dict[str, Any] = {}

    async def send(_message: Any, **options: Any) -> None:
        seen.update(options)

    monkeypatch.setattr(aiosmtplib, "send", send)
    await SmtpTransport("mail.test", 465, use_tls=True).send(Message(SENDER, to=(SENDER,)))
    assert (seen["use_tls"], seen["start_tls"]) == (True, False)


async def test_mail_fake_treats_sent_and_queued_mail_alike() -> None:
    mailer = Mailer({"memory": MemoryTransport()}, default="memory")
    with MailFake(mailer) as fake:
        await mailer.to("bob@example.test").queue(Email().subject("Later"))
        fake.assert_queued(Message)
        fake.assert_queued(to="BOB@example.test")
        with pytest.raises(AssertionError, match=r"mailable Email to 'eve@example.test'"):
            fake.assert_queued(Email, to="eve@example.test")
        with pytest.raises(TypeError):
            fake.assert_queued(cast("Any", "Later"))


async def test_retried_database_notification_is_stored_once(tmp_path: Path) -> None:
    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'n.db'}"}),
            migrations=(notifications_migration(),),
        )
    )
    async with app, app.scope():
        await app.migrator().run()
        channel = DatabaseNotificationChannel(app)
        payload = {
            "id": "3f1c",
            "type": "OrderShipped",
            "notifiable_type": "User",
            "notifiable_id": "1",
            "data": "{}",
        }
        await channel.send_queued(payload)
        await channel.send_queued(payload)
        assert await app.db.table("notifications").count() == 1


@pytest.mark.parametrize("word", ["=?utf-8?b?4oCu?=", "=?UTF-8?Q?evil=2Eexample?="])
def test_a_header_shows_what_someone_typed_and_decodes_nothing(word: str) -> None:
    """Python reads such words as other characters, here one that turns the text around."""
    message = Message(
        from_address=Address("noreply@example.test", f"{word} at Karu"),
        to=(Address("bob@example.test", word),),
        subject=f"Hello {word} {word}",
        text="Hi",
        attachments=(Attachment(word, b"1"),),
    )
    sent = message_from_bytes(message.to_email_message().as_bytes(), policy=policy.default)
    (attached,) = sent.iter_attachments()
    shown = [str(sent["From"]), str(sent["To"]), str(sent["Subject"]), attached.get_filename()]
    typed = [
        f"{word} at Karu <noreply@example.test>",
        f"{word} <bob@example.test>",
        f"Hello {word} {word}",
        word,
    ]
    assert [(text or "").replace("\u200b", "") for text in shown] == typed


def test_a_question_in_a_subject_stays_as_it_is() -> None:
    message = Message(from_address=SENDER, to=(SENDER,), subject="Is 1+1=? or 3?", text="Hi")
    assert message.to_email_message()["Subject"] == "Is 1+1=? or 3?"


@pytest.mark.parametrize("name", ["List-Unsubscribe", "list-help"])
def test_a_long_link_in_a_header_stays_a_link(name: str) -> None:
    links = f"<https://example.test/{'a' * 300}>, <mailto:leave@example.test>"
    message = Message(from_address=SENDER, subject="Hi", text="x", headers={name: links})

    raw = message.to_email_message().as_bytes()

    unfolded = raw.replace(b"\n ", b" ")
    assert f"\n{name}: {links}\n".encode() in unfolded


def test_a_header_with_many_links_breaks_between_them() -> None:
    links = [f"<https://example.test/{'a' * 60}/{number}>" for number in range(16)]
    message = Message(SENDER, text="Hi", headers={"List-Unsubscribe": ", ".join(links)})
    raw = message.to_email_message().as_bytes().decode()
    header = raw[raw.index("List-Unsubscribe:") :].split("\nMIME", 1)[0]
    assert all(link in header for link in links)
    assert max(map(len, raw.splitlines())) < 120
