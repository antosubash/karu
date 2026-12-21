"""Phase 6 Slice 6-3 tests: karu.mail, MailFake, auth email bridge, live Mailpit, and App wiring."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from karu._internal.json import SecretStr
from karu.app import App
from karu.auth.passwords import (
    PasswordBroker,
    create_password_reset_tokens_table,
    send_verification_email,
)
from karu.config.env import Env, read_testing_env
from karu.config.models import from_env
from karu.db import open_db
from karu.mail import (
    Address,
    Attachment,
    DiscardTransport,
    Email,
    LogTransport,
    Mailer,
    MailError,
    MemoryTransport,
    Message,
    ResendTransport,
    SendMailJob,
    SmtpTransport,
    guard_header,
    make_password_reset_sender,
    make_verification_sender,
)
from karu.options import Options
from karu.queue.worker import Worker
from karu.schema.runner import Schema
from karu.storage.memory import MemoryDisk
from karu.testing import HttpFake, MailFake, ProcessFake, StorageFake, TestClient
from karu.view.engine import ViewEngine

SMTP_HOST = os.environ.get("KARU_TEST_SMTP_HOST", "127.0.0.1")
SMTP_PORT = int(os.environ.get("KARU_TEST_SMTP_PORT", "51025"))
MAILPIT_API = os.environ.get("KARU_TEST_MAILPIT_API", "http://127.0.0.1:58025")


class _WelcomeMail:
    def __init__(self, name: str, recipient: str) -> None:
        self.name = name
        self.recipient = recipient

    def build(self) -> Email:
        return (
            Email()
            .to(self.recipient)
            .subject(f"Welcome {self.name}")
            .view("emails/welcome", {"name": self.name})
            .text(f"Hello {self.name}!")
            .attach("hello.txt", b"hello-bytes", content_type="text/plain")
        )


class _OtherMail:
    def build(self) -> Email:
        return Email().to("other@example.com").subject("Other").text("Other body")


@dataclass
class _FakeUser:
    id: int
    email: str
    password: str = ""
    verified: bool = False
    _remember: str | None = None

    def auth_id(self) -> int:
        return self.id

    def auth_email(self) -> str:
        return self.email

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self._remember

    def set_remember_token(self, token: str | None) -> None:
        self._remember = token

    def has_verified_email(self) -> bool:
        return self.verified

    def mark_email_as_verified(self) -> None:
        self.verified = True


def _mailpit_available() -> bool:
    try:
        resp = httpx.get(f"{MAILPIT_API}/api/v1/messages", timeout=2.0)
        return resp.status_code == 200
    except httpx.HTTPError:
        return False


def test_import_karu_mail_does_not_import_aiosmtplib() -> None:
    code = (
        "import sys, karu.mail; "
        "assert 'aiosmtplib' not in sys.modules, 'aiosmtplib imported eagerly!'"
    )
    result = subprocess.run(  # noqa: S603 - static inline probe command
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


@pytest.mark.parametrize("bad", ["a\rb", "a\nb", "a\r\nb", "a\x00b"])
def test_header_injection_rejected_everywhere(bad: str) -> None:
    with pytest.raises(ValueError):
        guard_header(bad, "test")

    with pytest.raises(ValueError):
        Address(email=f"user{bad}@example.com")

    with pytest.raises(ValueError):
        Address(email="user@example.com", name=f"Alice{bad}")

    with pytest.raises(ValueError):
        Attachment(filename=f"file{bad}.txt", content=b"x")

    with pytest.raises(ValueError):
        Attachment(filename="file.txt", content=b"x", content_type=f"text/plain{bad}")

    with pytest.raises(ValueError):
        Attachment(filename="file.txt", content=b"x", content_id=f"cid{bad}")

    with pytest.raises(ValueError):
        Email().subject(f"Hello{bad}")

    with pytest.raises(ValueError):
        Email().header(f"X-Test{bad}", "val")

    with pytest.raises(ValueError):
        Email().header("X-Test", f"val{bad}")

    with pytest.raises(ValueError):
        Message(
            from_address=Address("from@example.com"),
            subject=f"Hi{bad}",
        )

    with pytest.raises(ValueError):
        Message(
            from_address=Address("from@example.com"),
            headers={"X-Inject": f"bad{bad}"},
        )


def test_view_rendering_multipart_inline_and_json_roundtrip(tmp_path: Path) -> None:
    email_dir = tmp_path / "emails"
    email_dir.mkdir(parents=True)
    (email_dir / "welcome.html").write_text(
        "<h1>Hello {{ name }}</h1><img src='cid:logo-1'>",
        encoding="utf-8",
    )
    views = ViewEngine(tmp_path)
    mailer = Mailer({"memory": MemoryTransport()}, default="memory", views=views)

    email = (
        Email()
        .to("alice@example.com")
        .cc("cc@example.com")
        .bcc("bcc@example.com")
        .reply_to("reply@example.com", "Support")
        .subject("Welcome aboard")
        .view("emails/welcome", {"name": "Alice & Bob"})
        .text("Plain text fallback")
        .header("X-Tag", "onboarding")
        .attach(
            "logo.png",
            b"\x89PNG\r\n",
            content_type="image/png",
            inline=True,
            content_id="logo-1",
        )
        .attach("note.txt", "attached note", content_type="text/plain")
    )

    rendered = mailer.render(email)
    assert "Alice &amp; Bob" in rendered

    msg = mailer.resolve(email)
    assert msg.all_recipients() == ("alice@example.com", "cc@example.com", "bcc@example.com")

    email_msg = msg.to_email_message()
    assert email_msg["Subject"] == "Welcome aboard"
    assert email_msg["X-Tag"] == "onboarding"
    assert email_msg["Reply-To"] == "Support <reply@example.com>"
    assert "Bcc" not in email_msg

    # Strict JSON round-trip preserves bytes & metadata without pickle
    raw_json = json.dumps(msg.to_json_dict())
    restored = Message.from_json_dict(json.loads(raw_json))
    assert restored == msg
    assert restored.attachments[0].content == b"\x89PNG\r\n"
    assert restored.attachments[1].content == b"attached note"


@pytest.mark.asyncio
async def test_log_and_discard_transports() -> None:
    records: list[str] = []

    class _CaptureLogger:
        def info(self, msg: str, *args: Any, **kwargs: Any) -> None:
            records.append(msg % args if args else msg)

    msg = Message(
        from_address=Address("noreply@example.com", "Karu"),
        to=(Address("bob@example.com"),),
        subject="Ping",
        text="Hello",
    )
    await LogTransport(_CaptureLogger()).send(msg)
    assert len(records) == 1
    assert "bob@example.com" in records[0]
    assert "Ping" in records[0]

    await DiscardTransport().send(msg)


@pytest.mark.asyncio
async def test_resend_transport_hardening_and_payload() -> None:
    with pytest.raises(ValueError, match="https://"):
        ResendTransport(SecretStr("re_test"), endpoint="http://api.resend.com/emails")

    captured: list[httpx.Request] = []

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        assert request.extensions.get("follow_redirects", False) is False
        return httpx.Response(200, json={"id": "msg_123"})

    transport = ResendTransport(
        SecretStr("re_secret_123"),
        endpoint="http://127.0.0.1:9999/emails",
        allow_http_for_testing=True,
        transport=httpx.MockTransport(_ok_handler),
    )
    msg = Message(
        from_address=Address("sender@example.com", "Sender"),
        to=(Address("rcpt@example.com"),),
        cc=(Address("cc@example.com"),),
        bcc=(Address("bcc@example.com"),),
        subject="Resend Test",
        text="Hello text",
        html="<p>Hello html</p>",
        headers={"X-Custom": "1"},
        attachments=(Attachment("doc.bin", b"\x01\x02\x03", "application/octet-stream"),),
    )
    await transport.send(msg)
    assert len(captured) == 1
    req = captured[0]
    assert req.headers["Authorization"] == "Bearer re_secret_123"
    body = json.loads(req.content)
    assert body["from"] == "Sender <sender@example.com>"
    assert body["to"] == ["rcpt@example.com"]
    assert body["cc"] == ["cc@example.com"]
    assert body["bcc"] == ["bcc@example.com"]
    assert body["attachments"][0]["content"] == base64.b64encode(b"\x01\x02\x03").decode("ascii")

    # Redirects must NOT be followed and non-2xx raises MailError without leaking secret
    redirect_transport = ResendTransport(
        SecretStr("re_super_secret"),
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(302, headers={"Location": "https://evil.example/steal"})
        ),
    )
    with pytest.raises(MailError, match="302") as exc_info:
        await redirect_transport.send(msg)
    assert "re_super_secret" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_live_mailpit_smtp_delivery_with_attachment() -> None:
    if not _mailpit_available():
        pytest.skip(f"Mailpit not reachable at {MAILPIT_API}")

    tag = uuid.uuid4().hex[:12]
    rcpt = f"karu-smtp-{tag}@example.test"
    subject = f"Karu Live SMTP {tag}"
    attachment_bytes = f"payload-{tag}".encode()

    smtp = SmtpTransport(SMTP_HOST, SMTP_PORT, use_tls=False, start_tls=False)
    msg = Message(
        from_address=Address("noreply@karu.test", "Karu Test"),
        to=(Address(rcpt),),
        subject=subject,
        text=f"Plain body {tag}",
        html=f"<h1>HTML body {tag}</h1>",
        attachments=(Attachment(f"report-{tag}.txt", attachment_bytes, "text/plain"),),
    )
    await smtp.send(msg)

    async with httpx.AsyncClient(timeout=5.0) as client:
        list_resp = await client.get(f"{MAILPIT_API}/api/v1/messages", params={"limit": 50})
        list_resp.raise_for_status()
        messages = list_resp.json()["messages"]
        matched = next(
            (m for m in messages if any(t.get("Address") == rcpt for t in m.get("To", []))),
            None,
        )
        assert matched is not None, f"Message for {rcpt} not found in Mailpit"
        assert matched["Subject"] == subject
        detail_resp = await client.get(f"{MAILPIT_API}/api/v1/message/{matched['ID']}")
        detail_resp.raise_for_status()
        detail = detail_resp.json()
        assert tag in detail.get("Text", "")
        assert tag in detail.get("HTML", "")
        assert any(a.get("FileName") == f"report-{tag}.txt" for a in detail.get("Attachments", []))


@pytest.mark.asyncio
async def test_queued_mailable_through_worker_to_live_mailpit(tmp_path: Path) -> None:
    if not _mailpit_available():
        pytest.skip(f"Mailpit not reachable at {MAILPIT_API}")

    email_dir = tmp_path / "emails"
    email_dir.mkdir(parents=True)
    (email_dir / "welcome.html").write_text("<p>Queued {{ name }}</p>", encoding="utf-8")

    tag = uuid.uuid4().hex[:12]
    rcpt = f"karu-queued-{tag}@example.test"

    env = read_testing_env(
        {
            "QUEUE_DRIVER": "memory",
            "MAIL_MAILER": "smtp",
            "MAIL_HOST": SMTP_HOST,
            "MAIL_PORT": str(SMTP_PORT),
            "MAIL_START_TLS": "false",
            "MAIL_USE_TLS": "false",
            "MAIL_FROM_ADDRESS": "queue@karu.test",
            "MAIL_FROM_NAME": "Karu Queue",
        }
    )
    app = App(Options(env=env, views_path=str(tmp_path)))
    async with app:
        assert app.queue.registry.is_registered(SendMailJob.__karu_job_name__)
        await app.mail.to(rcpt).queue(_WelcomeMail(name=tag, recipient=rcpt))
        worker = Worker(app.queue, connection="memory", once=True)
        processed = await worker.run()
        assert processed == 1

    async with httpx.AsyncClient(timeout=5.0) as client:
        list_resp = await client.get(f"{MAILPIT_API}/api/v1/messages", params={"limit": 50})
        list_resp.raise_for_status()
        messages = list_resp.json()["messages"]
        matched = next(
            (m for m in messages if any(t.get("Address") == rcpt for t in m.get("To", []))),
            None,
        )
        assert matched is not None, f"Queued message for {rcpt} not found in Mailpit"
        detail = (await client.get(f"{MAILPIT_API}/api/v1/message/{matched['ID']}")).json()
        assert f"Queued {tag}" in detail.get("HTML", "")
        assert any(a.get("FileName") == "hello.txt" for a in detail.get("Attachments", []))


@pytest.mark.asyncio
async def test_mail_fake_assertions(tmp_path: Path) -> None:
    email_dir = tmp_path / "emails"
    email_dir.mkdir(parents=True)
    (email_dir / "welcome.html").write_text("<p>Hi {{ name }}</p>", encoding="utf-8")
    views = ViewEngine(tmp_path)
    mem = MemoryTransport()
    mailer = Mailer({"memory": mem}, default="memory", views=views)

    with MailFake(mailer) as empty_fake:
        empty_fake.assert_nothing_sent()

    with MailFake(mailer) as fake:
        await mailer.send(_WelcomeMail("Alice", "alice@example.com"))
        await mailer.send(_WelcomeMail("Bob", "bob@example.com"))
        await mailer.queue(_WelcomeMail("Carol", "carol@example.com"), queue="mail")

        assert len(fake.sent(_WelcomeMail)) == 2
        assert len(fake.queued(_WelcomeMail)) == 1
        fake.assert_sent(_WelcomeMail)
        fake.assert_sent(_WelcomeMail, lambda m: m.name == "Alice")
        fake.assert_sent(lambda m: m.recipient == "bob@example.com")
        fake.assert_sent_times(_WelcomeMail, 2)
        fake.assert_not_sent(_OtherMail)
        fake.assert_queued(_WelcomeMail, lambda m: m.name == "Carol")
        fake.assert_sent_to("alice@example.com")
        fake.assert_sent_to("BOB@example.com")
        fake.assert_sent(_WelcomeMail, to="alice@example.com")
        fake.assert_sent(Message, to="alice@example.com")
        fake.assert_sent(to="bob@example.com")
        fake.assert_sent(lambda m: m.has_to("ALICE@example.com"))
        fake.assert_not_sent(_WelcomeMail, to="nobody@example.com")
        fake.assert_not_sent(Message, to="nobody@example.com")
        fake.assert_not_sent(to="nobody@example.com")

        with pytest.raises(AssertionError):
            fake.assert_nothing_sent()
        with pytest.raises(AssertionError):
            fake.assert_sent_times(_WelcomeMail, 3)
        with pytest.raises(AssertionError):
            fake.assert_not_sent(_WelcomeMail)
        with pytest.raises(AssertionError):
            fake.assert_not_sent(Message)
        with pytest.raises(AssertionError):
            fake.assert_not_sent(Message, to="alice@example.com")
        with pytest.raises(AssertionError):
            fake.assert_not_sent(_WelcomeMail, to="alice@example.com")
        with pytest.raises(AssertionError):
            fake.assert_sent(_WelcomeMail, to="nobody@example.com")
        with pytest.raises(AssertionError):
            fake.assert_sent_to("nobody@example.com")

    # Interceptor restored on exit
    assert mailer.interceptor is None
    await mailer.send(_OtherMail())
    assert len(mem.messages) == 1


class _FakeUsers:
    def __init__(self, user: _FakeUser) -> None:
        self._user = user

    async def find_by_id(self, user_id: int | str) -> _FakeUser | None:
        return self._user if user_id == self._user.id else None

    async def find_by_email(self, email: str) -> _FakeUser | None:
        return self._user if email == self._user.email else None

    async def find_by_remember_token(self, user_id: int | str, raw_token: str) -> _FakeUser | None:
        _ = (user_id, raw_token)
        return None

    async def update_remember_token(self, user: _FakeUser, raw_token: str | None) -> None:
        _ = (user, raw_token)

    async def update_password(self, user: _FakeUser, hashed_password: str) -> None:
        user.password = hashed_password


@pytest.mark.asyncio
async def test_auth_email_bridge_with_password_broker_and_verification() -> None:
    env = read_testing_env({"APP_KEY": "base64:" + base64.b64encode(b"k" * 32).decode("ascii")})
    app_with_route = App(
        Options(
            env=env,
            routes=type(Options().routes)(
                web=lambda r: r.get("/verify/{id}/{hash}", lambda _req: "ok").name("verify.email")
            ),
        )
    )
    db = open_db(app_with_route.config.database)
    try:
        await create_password_reset_tokens_table(Schema(db))
        user = _FakeUser(id=7, email="alice@example.com")
        users = _FakeUsers(user)
        async with app_with_route:
            with MailFake(app_with_route.mail) as fake:
                broker = PasswordBroker(
                    db,
                    users,
                    app_with_route.hasher,
                    on_send_reset=make_password_reset_sender(app_with_route.mail),
                )
                sent = await broker.send_reset_link(
                    "alice@example.com",
                    lambda tok: f"https://app.test/reset/{tok}",
                )
                assert sent is True
                await send_verification_email(
                    app_with_route,
                    user,
                    "verify.email",
                    make_verification_sender(app_with_route.mail),
                )
                fake.assert_sent_to("alice@example.com")
                msgs = fake.sent_messages()
                assert len(msgs) == 2
                assert msgs[0].subject == "Reset Password"
                assert "https://app.test/reset/" in (msgs[0].text or "")
                assert msgs[1].subject == "Verify Email Address"
                assert "/verify/7/" in (msgs[1].text or "")
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_config_options_registrar_testclient_and_shutdown(tmp_path: Path) -> None:
    env = Env(
        {
            "APP_ENV": "testing",
            "DB_URL": "sqlite+aiosqlite:///:memory:",
            "LOG_CHANNEL": "discard",
            "FILESYSTEM_DISK": "custom",
            "STORAGE_LOCAL_ROOT": str(tmp_path / "local"),
            "STORAGE_PUBLIC_ROOT": str(tmp_path / "public"),
            "S3_BUCKET": "my-bucket",
            "S3_ENDPOINT": "http://127.0.0.1:9000",
            "S3_ALLOW_HTTP": "true",
            "MAIL_MAILER": "custom_mail",
            "MAIL_HOST": "smtp.internal",
            "MAIL_PORT": "2525",
            "MAIL_FROM_ADDRESS": "hello@acme.test",
            "MAIL_FROM_NAME": "Acme",
        }
    )
    cfg = from_env(env)
    assert cfg.filesystems.default == "custom"
    assert cfg.filesystems.s3_bucket == "my-bucket"
    assert cfg.filesystems.s3_allow_http is True
    assert cfg.mail.mailer == "custom_mail"
    assert cfg.mail.port == 2525
    assert cfg.mail.from_address == "hello@acme.test"

    class _FakeHttpClient:
        def __init__(self) -> None:
            self.closed = False

        async def close(self) -> None:
            self.closed = True

    reg_disk = MemoryDisk()
    reg_mail = MemoryTransport()
    custom_disk = MemoryDisk()
    custom_mail = MemoryTransport()
    fake_http_client = _FakeHttpClient()

    class _Pkg:
        def register(self, r: Any) -> None:
            r.disk("pkg_disk", reg_disk)
            r.mailer("pkg_mail", reg_mail)

    opts = Options(
        env=env,
        packages=(_Pkg(),),
        disks={"custom": custom_disk},
        mailers={"custom_mail": custom_mail},
        http_client=fake_http_client,
    )
    async with TestClient(opts) as client:
        assert client.app.storage.disk("pkg_disk") is reg_disk
        assert client.app.storage.disk("custom") is custom_disk
        assert client.app.storage.has("s3")
        assert client.app.mail.use("pkg_mail") is reg_mail
        assert client.app.mail.use("custom_mail") is custom_mail
        assert client.app.http is fake_http_client

        sf = client.fake_disk("local")
        assert isinstance(sf, StorageFake)
        await client.app.storage.disk("local").put("a.txt", b"data")
        sf.assert_exists("a.txt")

        with client.fake_http() as hf:
            assert isinstance(hf, HttpFake)
            hf.fake("https://api.test/*", HttpFake.response(json={"ok": True}))
            hf.assert_nothing_sent()

        with client.fake_process() as pf:
            assert isinstance(pf, ProcessFake)
            pf.fake("echo *", ProcessFake.result(stdout="hi"))
            pf.assert_nothing_ran()

        with client.fake_mail() as mf:
            assert isinstance(mf, MailFake)
            await client.app.mail.to("z@example.com").send(Email().subject("Test").text("Hi"))
            mf.assert_sent_to("z@example.com")

    assert fake_http_client.closed is True
    assert client.app._http is None

    # Default lazy app.http works with fake_http() and closes cleanly on shutdown
    async with TestClient(
        Options(
            env=env,
            disks={"custom": custom_disk},
            mailers={"custom_mail": custom_mail},
        )
    ) as client2:
        with client2.fake_http() as hf2:
            hf2.fake("https://api.test/*", HttpFake.response(json={"ok": True}))
            resp = await client2.app.http.get("https://api.test/ping")
            assert resp.json() == {"ok": True}
            hf2.assert_sent("https://api.test/ping")
    assert client2.app._http is None
