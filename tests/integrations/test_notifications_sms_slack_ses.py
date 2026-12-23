"""Integration & contract tests for SigV4, SES, karu.sms, karu.slack, and karu.notification."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

import karu
from karu import App, Options, Routes, notification, slack, sms
from karu._internal.errors import StartupError
from karu._internal.sigv4 import sign_aws_v4
from karu.config.env import read_testing_env
from karu.mail import Address, Email, MailError, MemoryTransport, Message, SESTransport
from karu.notification import (
    Notification,
    SendNotificationJob,
    ShouldQueue,
    notifications_migration,
)
from karu.queue import MemoryDriver, Worker
from karu.slack import (
    ApiSlackDriver,
    LogSlackDriver,
    MemorySlackDriver,
    SlackError,
    SlackMessage,
    VerifySlackSignature,
    WebhookSlackDriver,
    context_block,
    divider_block,
    header_block,
    section_block,
    sign_slack_request,
)
from karu.sms import (
    LogSmsDriver,
    MemorySmsDriver,
    SmsError,
    SmsMessage,
    TwilioSmsDriver,
    VonageSmsDriver,
)
from karu.testing import HttpFake, TestClient
from karu.testing.contracts import (
    contract_notification_channel,
    contract_slack_driver,
    contract_sms_driver,
)
from karu.web import Request, Response
from karu.web import json as json_response

# ---------------------------------------------------------------------------
# 1. AWS SigV4 & SESTransport
# ---------------------------------------------------------------------------


def test_sigv4_signs_request_deterministically() -> None:
    fixed_dt = datetime(2026, 6, 15, 12, 30, 0, tzinfo=UTC)
    headers = sign_aws_v4(
        "POST",
        "https://email.us-east-1.amazonaws.com/v2/email/outbound-emails?b=2&a=1",
        service="ses",
        region="us-east-1",
        access_key_id="AKIAEXAMPLE",
        secret_access_key="super-secret-key",
        session_token="temp-token-123",
        headers={"Content-Type": "application/json"},
        body=b'{"hello":"world"}',
        now=fixed_dt,
    )
    assert headers["x-amz-date"] == "20260615T123000Z"
    assert len(headers["x-amz-content-sha256"]) == 64
    assert headers["x-amz-security-token"] == "temp-token-123"
    auth = headers["Authorization"]
    assert auth.startswith(
        "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20260615/us-east-1/ses/aws4_request, "
    )
    assert (
        "SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date;x-amz-security-token"
        in auth
    )
    assert "Signature=" in auth
    # Deterministic for identical inputs
    again = sign_aws_v4(
        "POST",
        "https://email.us-east-1.amazonaws.com/v2/email/outbound-emails?a=1&b=2",
        service="ses",
        region="us-east-1",
        access_key_id="AKIAEXAMPLE",
        secret_access_key="super-secret-key",
        session_token="temp-token-123",
        headers={"Content-Type": "application/json"},
        body=b'{"hello":"world"}',
        now=fixed_dt,
    )
    assert again["Authorization"] == auth


async def test_ses_transport_sends_signed_raw_mime_and_hides_secrets() -> None:
    transport = SESTransport(
        region="eu-west-1",
        access_key_id="AKIA_TEST",
        secret_access_key="very-secret-aws-key",
        session_token="very-secret-session-token",
    )
    rep = repr(transport)
    assert "very-secret-aws-key" not in rep
    assert "very-secret-session-token" not in rep

    msg = Message(
        from_address=Address("sender@example.com", "Karu"),
        to=(Address("alice@example.com", "Alice"),),
        cc=(Address("cc@example.com"),),
        subject="SES Hello",
        text="Plain body",
        html="<p>HTML body</p>",
    )

    captured: list[Any] = []

    def handler(req: Any) -> Any:
        captured.append(req)
        return HttpFake.response({"MessageId": "ses-msg-001"}, status=200)

    with HttpFake() as http:
        http.fake("https://email.eu-west-1.amazonaws.com/v2/email/outbound-emails", handler)
        await transport.send(msg)
        http.assert_sent_count(1)

    req = captured[0]
    assert req.headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIA_TEST/")
    assert "/eu-west-1/ses/aws4_request" in req.headers["authorization"]
    assert "x-amz-date" in req.headers
    assert "x-amz-content-sha256" in req.headers
    assert req.headers["x-amz-security-token"] == "very-secret-session-token"

    body = json.loads(req.content.decode("utf-8"))
    assert body["FromEmailAddress"] == "Karu <sender@example.com>"
    assert body["Destination"]["ToAddresses"] == ["Alice <alice@example.com>"]
    assert body["Destination"]["CcAddresses"] == ["cc@example.com"]
    raw_mime = base64.b64decode(body["Content"]["Raw"]["Data"]).decode("utf-8")
    assert "Subject: SES Hello" in raw_mime
    assert "Plain body" in raw_mime
    assert "<p>HTML body</p>" in raw_mime


async def test_ses_transport_raises_mail_error_on_http_failure() -> None:
    transport = SESTransport(
        region="us-east-1",
        access_key_id="AKIA_TEST",
        secret_access_key="secret",
    )
    msg = Message(
        from_address=Address("sender@example.com"),
        to=(Address("bob@example.com"),),
        subject="Fail",
        text="Body",
    )
    with HttpFake() as http:
        http.fake(
            "https://email.us-east-1.amazonaws.com/*",
            HttpFake.response({"message": "InvalidClientTokenId"}, status=403),
        )
        with pytest.raises(MailError, match="HTTP 403"):
            await transport.send(msg)


def test_ses_boot_validation_and_wiring() -> None:
    with pytest.raises(StartupError, match="AWS_ACCESS_KEY_ID"):
        App(Options(env=read_testing_env({"MAIL_MAILER": "ses"})))

    app = App(
        Options(
            env=read_testing_env(
                {
                    "MAIL_MAILER": "ses",
                    "AWS_SES_REGION": "us-west-2",
                    "AWS_ACCESS_KEY_ID": "AKIA_BOOT",
                    "AWS_SECRET_ACCESS_KEY": "secret-boot",
                }
            )
        )
    )
    assert isinstance(app.mail.use("ses"), SESTransport)
    assert app.mail.default_name == "ses"


# ---------------------------------------------------------------------------
# 2. karu.sms: contracts, Twilio, Vonage, SmsFake
# ---------------------------------------------------------------------------


async def test_sms_memory_and_log_drivers_satisfy_contract() -> None:
    mem = MemorySmsDriver()
    await contract_sms_driver(mem, inspect_sent=lambda: mem.messages)

    log_drv = LogSmsDriver()
    await contract_sms_driver(log_drv)


async def test_twilio_sms_driver_contract_auth_and_errors() -> None:
    driver = TwilioSmsDriver(
        account_sid="AC123456",
        auth_token="super-secret-twilio-token",
        from_number="+15551112222",
    )
    assert "super-secret-twilio-token" not in repr(driver)

    captured: list[Any] = []

    def handler(req: Any) -> Any:
        captured.append(req)
        return HttpFake.response({"sid": "SM999", "status": "queued"}, status=201)

    with HttpFake() as http:
        http.fake("https://api.twilio.com/2010-04-01/Accounts/AC123456/Messages.json", handler)
        await contract_sms_driver(driver)
        http.assert_sent_count(2)

    expected_basic = base64.b64encode(b"AC123456:super-secret-twilio-token").decode("ascii")
    assert captured[0].headers["authorization"] == f"Basic {expected_basic}"
    assert b"To=%2B15550001111" in captured[0].content
    assert b"From=%2B15551112222" in captured[0].content

    with HttpFake() as http:
        http.fake(
            "https://api.twilio.com/*",
            HttpFake.response({"message": "Unauthorized"}, status=401),
        )
        with pytest.raises(SmsError, match="HTTP 401"):
            await driver.send(SmsMessage(to="+15550001111", body="fail"))


async def test_vonage_sms_driver_contract_and_errors() -> None:
    driver = VonageSmsDriver(
        api_key="vonage-key",
        api_secret="vonage-secret-value",
        from_number="KaruApp",
    )
    assert "vonage-secret-value" not in repr(driver)

    captured: list[Any] = []

    def handler(req: Any) -> Any:
        captured.append(req)
        return HttpFake.response(
            {"messages": [{"status": "0", "message-id": "von-001"}]},
            status=200,
        )

    with HttpFake() as http:
        http.fake("https://rest.nexmo.com/sms/json", handler)
        await contract_sms_driver(driver)
        http.assert_sent_count(2)

    payload = json.loads(captured[0].content.decode("utf-8"))
    assert payload["api_key"] == "vonage-key"
    assert payload["api_secret"] == "vonage-secret-value"
    assert payload["from"] == "KaruApp"
    assert payload["to"] == "+15550001111"

    with HttpFake() as http:
        http.fake(
            "https://rest.nexmo.com/sms/json",
            HttpFake.response(
                {"messages": [{"status": "2", "error-text": "Missing params"}]},
                status=200,
            ),
        )
        with pytest.raises(SmsError, match="Missing params"):
            await driver.send(SmsMessage(to="+15550001111", body="fail"))


async def test_sms_fake_and_module_helper() -> None:
    app = App(Options())
    try:
        async with TestClient(app) as client:
            with client.fake_sms() as fake:
                fake.assert_nothing_sent()
                async with app.scope():
                    await sms.send("+15550009999", "Code: 4242")
                fake.assert_count(1)
                fake.assert_sent(lambda m: "4242" in m.body)
                fake.assert_sent_to("+15550009999")
                with pytest.raises(AssertionError):
                    fake.assert_sent_to("+15550000000")
    finally:
        await app.close()


# ---------------------------------------------------------------------------
# 3. karu.slack: contracts, Webhook, API, VerifySlackSignature, SlackFake
# ---------------------------------------------------------------------------


async def test_slack_memory_and_log_drivers_and_blocks() -> None:
    mem = MemorySlackDriver()
    await contract_slack_driver(mem, inspect_sent=lambda: mem.messages)

    log_drv = LogSlackDriver()
    await contract_slack_driver(log_drv)

    blk_h = header_block("Deploy")
    blk_s = section_block("*Ready*")
    blk_d = divider_block()
    blk_c = context_block("env: prod", markdown=False)
    assert blk_h["type"] == "header"
    assert blk_s["text"]["type"] == "mrkdwn"
    assert blk_d == {"type": "divider"}
    assert blk_c["elements"][0] == {"type": "plain_text", "text": "env: prod"}


async def test_slack_webhook_and_api_drivers_over_http_fake() -> None:
    webhook = WebhookSlackDriver("https://hooks.slack.com/services/T00/B00/SECRETTOKEN")
    assert "SECRETTOKEN" not in repr(webhook)

    with HttpFake() as http:
        http.fake("https://hooks.slack.com/*", HttpFake.response("ok", status=200))
        await contract_slack_driver(webhook)
        http.assert_sent_count(2)

    with HttpFake() as http:
        http.fake("https://hooks.slack.com/*", HttpFake.response("invalid_payload", status=400))
        with pytest.raises(SlackError, match="HTTP 400"):
            await webhook.send(SlackMessage(text="boom"))

    api = ApiSlackDriver("xoxb-super-secret-bot-token", default_channel="#general")
    assert "xoxb-super-secret-bot-token" not in repr(api)

    captured: list[Any] = []

    def api_handler(req: Any) -> Any:
        captured.append(req)
        return HttpFake.response({"ok": True, "channel": "C123", "ts": "1700.1"}, status=200)

    with HttpFake() as http:
        http.fake("https://slack.com/api/chat.postMessage", api_handler)
        await contract_slack_driver(api)
        http.assert_sent_count(2)

    assert captured[0].headers["authorization"] == "Bearer xoxb-super-secret-bot-token"

    with HttpFake() as http:
        http.fake(
            "https://slack.com/api/chat.postMessage",
            HttpFake.response({"ok": False, "error": "channel_not_found"}, status=200),
        )
        with pytest.raises(SlackError, match="channel_not_found"):
            await api.send(SlackMessage(text="hello"))


async def test_verify_slack_signature_middleware() -> None:
    secret = "slack-signing-secret-123"

    def api_routes(router: Any) -> None:
        async def webhook(r: Request) -> Response:
            body = await r.body()
            return json_response({"received": body.decode("utf-8")})

        router.middleware(VerifySlackSignature(secret, tolerance=300.0)).group(
            lambda rt: rt.post("/slack/events", webhook)
        )
        router.middleware(VerifySlackSignature(None)).group(
            lambda rt: rt.post("/slack/no-secret", webhook)
        )

    app = App(Options(routes=Routes(api=api_routes, api_prefix="/api")))
    try:
        async with TestClient(app) as client:
            now_dt = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
            client.freeze_time(now_dt)
            ts = str(int(now_dt.timestamp()))
            payload = b'{"type":"url_verification","challenge":"abc"}'
            valid_sig = sign_slack_request(secret, ts, payload)

            # 1. Valid request succeeds
            res = await client.post(
                "/api/slack/events",
                content=payload,
                headers={
                    "Content-Type": "application/json",
                    "X-Slack-Request-Timestamp": ts,
                    "X-Slack-Signature": valid_sig,
                },
            )
            res.assert_ok()
            assert res.json()["received"] == payload.decode("utf-8")

            # 2. Tampered body -> 401
            bad_body = await client.post(
                "/api/slack/events",
                content=b'{"type":"tampered"}',
                headers={
                    "Content-Type": "application/json",
                    "X-Slack-Request-Timestamp": ts,
                    "X-Slack-Signature": valid_sig,
                },
            )
            bad_body.assert_unauthorized()

            # 3. Expired replay window (> 300s in past) -> 401
            old_ts = str(int((now_dt - timedelta(seconds=301)).timestamp()))
            old_sig = sign_slack_request(secret, old_ts, payload)
            expired = await client.post(
                "/api/slack/events",
                content=payload,
                headers={
                    "X-Slack-Request-Timestamp": old_ts,
                    "X-Slack-Signature": old_sig,
                },
            )
            expired.assert_unauthorized()

            # 4. Future skew (> 300s in future) -> 401
            future_ts = str(int((now_dt + timedelta(seconds=301)).timestamp()))
            future_sig = sign_slack_request(secret, future_ts, payload)
            future = await client.post(
                "/api/slack/events",
                content=payload,
                headers={
                    "X-Slack-Request-Timestamp": future_ts,
                    "X-Slack-Signature": future_sig,
                },
            )
            future.assert_unauthorized()

            # 5. Missing headers -> 401
            missing = await client.post("/api/slack/events", content=payload)
            missing.assert_unauthorized()

            # 6. Missing signing secret -> fail closed 401
            no_secret = await client.post(
                "/api/slack/no-secret",
                content=payload,
                headers={
                    "X-Slack-Request-Timestamp": ts,
                    "X-Slack-Signature": valid_sig,
                },
            )
            no_secret.assert_unauthorized()
    finally:
        await app.close()


async def test_slack_fake_and_module_helper() -> None:
    app = App(Options())
    try:
        async with TestClient(app) as client:
            with client.fake_slack() as fake:
                fake.assert_nothing_sent()
                async with app.scope():
                    await slack.send("Deployment succeeded", channel="#deploys")
                fake.assert_count(1)
                fake.assert_sent(lambda m: "Deployment" in m.text)
                fake.assert_sent_to("#deploys")
                with pytest.raises(AssertionError):
                    fake.assert_sent_to("#random")
    finally:
        await app.close()


# ---------------------------------------------------------------------------
# 4. karu.notification: multi-channel, database, broadcast, custom, ShouldQueue, Fake
# ---------------------------------------------------------------------------


@dataclass
class _User:
    id: int
    email: str
    phone: str
    slack_channel: str


class _CustomWebhookChannel:
    def __init__(self) -> None:
        self.delivered: list[tuple[Any, Notification]] = []

    async def send(self, notifiable: Any, notification: Notification) -> None:
        self.delivered.append((notifiable, notification))


class _OrderAlert(Notification):
    def __init__(self, order_id: int) -> None:
        self.order_id = order_id

    def via(self, notifiable: Any) -> tuple[str, ...]:
        _ = notifiable
        return ("mail", "database", "broadcast", "sms", "slack", "webhook")

    def to_mail(self, notifiable: Any) -> Email:
        _ = notifiable
        return Email().subject(f"Order #{self.order_id}").text(f"Order {self.order_id} ready.")

    def to_database(self, notifiable: Any) -> dict[str, Any]:
        _ = notifiable
        return {"order_id": self.order_id, "status": "ready"}

    def to_broadcast(self, notifiable: Any) -> dict[str, Any]:
        _ = notifiable
        return {"order_id": self.order_id}

    def to_sms(self, notifiable: Any) -> str:
        _ = notifiable
        return f"Order #{self.order_id} ready!"

    def to_slack(self, notifiable: Any) -> SlackMessage:
        _ = notifiable
        return SlackMessage(text=f"Order #{self.order_id} shipped")


class _QueuedReceiptNotification(Notification, ShouldQueue):
    def __init__(self, invoice_id: int) -> None:
        self.invoice_id = invoice_id

    def via(self, notifiable: Any) -> tuple[str, ...]:
        _ = notifiable
        return ("mail", "sms")

    def to_mail(self, notifiable: Any) -> Email:
        _ = notifiable
        return Email().subject(f"Invoice #{self.invoice_id}").text("Paid")

    def to_sms(self, notifiable: Any) -> str:
        _ = notifiable
        return f"Invoice #{self.invoice_id} paid"


async def test_notification_multi_channel_delivery_and_contract(tmp_path: Path) -> None:
    db_path = tmp_path / "notifications.db"
    mail_mem = MemoryTransport()
    sms_mem = MemorySmsDriver()
    slack_mem = MemorySlackDriver()
    custom_ch = _CustomWebhookChannel()

    app = App(
        Options(
            env=read_testing_env(
                {
                    "DB_URL": f"sqlite+aiosqlite:///{db_path}",
                    "MAIL_MAILER": "memory",
                }
            ),
            migrations=(notifications_migration(),),
            mailers={"memory": mail_mem},
            sms_driver=sms_mem,
            slack_driver=slack_mem,
            register=lambda r: r.notification_channel("webhook", custom_ch),
        )
    )
    user = _User(id=42, email="alice@example.com", phone="+15551234567", slack_channel="#orders")
    try:
        async with TestClient(app) as client:
            await app.migrator().run()
            with client.fake_broadcast() as b_fake:
                async with app.scope():
                    await notification.send(user, _OrderAlert(101))

                # Mail delivered
                assert len(mail_mem.messages) == 1
                assert mail_mem.messages[0].subject == "Order #101"
                assert mail_mem.messages[0].all_recipients() == ("alice@example.com",)

                # Database row persisted
                rows = await app.db.table("notifications").get()
                assert len(rows) == 1
                assert rows[0]["notifiable_id"] == "42"
                assert json.loads(rows[0]["data"]) == {"order_id": 101, "status": "ready"}
                assert rows[0]["read_at"] is None

                # Broadcast published
                b_fake.assert_broadcast("_OrderAlert", on="private-users.42")

                # SMS delivered
                assert len(sms_mem.messages) == 1
                assert sms_mem.messages[0].to == "+15551234567"
                assert sms_mem.messages[0].body == "Order #101 ready!"

                # Slack delivered
                assert len(slack_mem.messages) == 1
                assert slack_mem.messages[0].channel == "#orders"
                assert slack_mem.messages[0].text == "Order #101 shipped"

                # Custom channel delivered
                assert len(custom_ch.delivered) == 1
                assert custom_ch.delivered[0][0] is user

            # Contract check on custom channel
            await contract_notification_channel(
                custom_ch,
                notifiable=user,
                notification=_OrderAlert(202),
                verify_delivered=lambda: len(custom_ch.delivered) == 2,
            )
    finally:
        await app.close()


async def test_notification_should_queue_dispatches_and_executes_via_worker() -> None:
    mail_mem = MemoryTransport()
    sms_mem = MemorySmsDriver()
    queue_drv = MemoryDriver()

    app = App(
        Options(
            env=read_testing_env({"MAIL_MAILER": "memory", "QUEUE_DRIVER": "memory"}),
            mailers={"memory": mail_mem},
            sms_driver=sms_mem,
            queue_connections={"memory": queue_drv},
        )
    )
    user = _User(id=7, email="bob@example.com", phone="+15557654321", slack_channel="#billing")
    try:
        async with TestClient(app) as client:
            # 1. QueueFake sees SendNotificationJob pushed for each channel
            with client.fake_queue() as q_fake:
                async with app.scope():
                    await notification.send(user, _QueuedReceiptNotification(55))
                q_fake.assert_pushed_times(SendNotificationJob, 2)

            # 2. Real MemoryDriver + Worker roundtrips JSON job and delivers mail + sms
            async with app.scope():
                await notification.send(user, _QueuedReceiptNotification(88))
            assert await queue_drv.size("default") == 2
            assert len(mail_mem.messages) == 0
            assert len(sms_mem.messages) == 0

            worker = Worker(
                app.queue, queues=("default",), connection="memory", stop_when_empty=True
            )
            processed = await worker.run()
            assert processed == 2
            assert len(mail_mem.messages) == 1
            assert mail_mem.messages[0].subject == "Invoice #88"
            assert len(sms_mem.messages) == 1
            assert sms_mem.messages[0].body == "Invoice #88 paid"

            # 3. send_now() bypasses ShouldQueue and sends inline
            async with app.scope():
                await notification.send_now(user, _QueuedReceiptNotification(99))
            assert len(mail_mem.messages) == 2
            assert len(sms_mem.messages) == 2
    finally:
        await app.close()


async def test_notification_fake_assertions() -> None:
    app = App(Options())
    alice = _User(id=1, email="alice@example.com", phone="+15550001", slack_channel="#a")
    bob = _User(id=2, email="bob@example.com", phone="+15550002", slack_channel="#b")
    try:
        async with TestClient(app) as client:
            with client.fake_notifications() as fake:
                fake.assert_nothing_sent()
                async with app.scope():
                    await notification.send(alice, _OrderAlert(10))
                fake.assert_count(1)
                fake.assert_count(1, _OrderAlert)
                fake.assert_sent_to(alice, _OrderAlert, channel="sms")
                fake.assert_not_sent_to(bob, _OrderAlert)
                with pytest.raises(AssertionError):
                    fake.assert_sent_to(bob, _OrderAlert)
                with pytest.raises(AssertionError):
                    fake.assert_nothing_sent()
    finally:
        await app.close()


def test_top_level_exports_present() -> None:
    assert hasattr(karu, "sms")
    assert hasattr(karu, "slack")
    assert hasattr(karu, "notification")
