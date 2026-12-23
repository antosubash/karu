"""Integration and contract tests for karu.notification channels, queueing, and fakes."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

import karu
from karu import App, Options, notification
from karu.config.env import read_testing_env
from karu.mail import Email, MemoryTransport
from karu.notification import (
    BroadcastNotificationChannel,
    DatabaseNotificationChannel,
    MailNotificationChannel,
    Notification,
    NotificationError,
    SendNotificationJob,
    ShouldQueue,
    SlackNotificationChannel,
    SmsNotificationChannel,
    notifications_migration,
    resolve_route,
)
from karu.queue import MemoryDriver, Worker
from karu.slack import MemorySlackDriver, SlackMessage
from karu.sms import MemorySmsDriver
from karu.testing import TestClient
from karu.testing.contracts import contract_notification_channel


@dataclass
class _User:
    id: int
    email: str
    phone: str
    slack_channel: str


class _CustomRoutedUser:
    id = 99
    email = "fallback@example.com"

    def route_key(self) -> str:
        return "user-uuid-99"

    def route_notification_for(self, channel: str) -> Any:
        if channel == "mail":
            return "override@example.com"
        return None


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
    queue = "urgent"
    tries = 5
    backoff = (2.0, 10.0)
    timeout = 120.0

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


class _QueuedCustomChannelNotification(Notification, ShouldQueue):
    def via(self, notifiable: Any) -> tuple[str, ...]:
        _ = notifiable
        return ("webhook",)


def test_resolve_route_precedence_and_database_table_validation() -> None:
    user = _CustomRoutedUser()
    assert resolve_route(user, "mail") == "override@example.com"
    assert resolve_route(user, "database") == "user-uuid-99"
    assert resolve_route(user, "broadcast") == "private-users.user-uuid-99"

    with pytest.raises(ValueError, match="Invalid notifications table identifier"):
        DatabaseNotificationChannel(object(), table="bad; DROP TABLE users")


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

                assert len(mail_mem.messages) == 1
                assert mail_mem.messages[0].subject == "Order #101"
                assert mail_mem.messages[0].all_recipients() == ("alice@example.com",)

                rows = await app.db.table("notifications").get()
                assert len(rows) == 1
                assert rows[0]["notifiable_id"] == "42"
                assert json.loads(rows[0]["data"]) == {"order_id": 101, "status": "ready"}
                assert rows[0]["read_at"] is None

                b_fake.assert_broadcast("_OrderAlert", on="private-users.42")

                assert len(sms_mem.messages) == 1
                assert sms_mem.messages[0].to == "+15551234567"
                assert sms_mem.messages[0].body == "Order #101 ready!"

                assert len(slack_mem.messages) == 1
                assert slack_mem.messages[0].channel == "#orders"
                assert slack_mem.messages[0].text == "Order #101 shipped"

                assert len(custom_ch.delivered) == 1
                assert custom_ch.delivered[0][0] is user

            # Bare string channels="sms" works as a single channel
            async with app.scope():
                await notification.send_now(user, _OrderAlert(102), channels="sms")
            assert len(sms_mem.messages) == 2
            assert sms_mem.messages[1].body == "Order #102 ready!"

            # Unregistered channel raises NotificationError
            async with app.scope():
                with pytest.raises(NotificationError, match="not registered"):
                    await notification.send_now(user, _OrderAlert(103), channels=("nonexistent",))

            await contract_notification_channel(
                custom_ch,
                notifiable=user,
                notification=_OrderAlert(202),
                verify_delivered=lambda: len(custom_ch.delivered) == 2,
            )
    finally:
        await app.close()


async def test_notification_should_queue_options_and_worker_execution() -> None:
    mail_mem = MemoryTransport()
    sms_mem = MemorySmsDriver()
    queue_drv = MemoryDriver()
    custom_ch = _CustomWebhookChannel()

    app = App(
        Options(
            env=read_testing_env({"MAIL_MAILER": "memory", "QUEUE_DRIVER": "memory"}),
            mailers={"memory": mail_mem},
            sms_driver=sms_mem,
            queue_connections={"memory": queue_drv},
            notification_channels={"webhook": custom_ch},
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
                q_fake.assert_pushed_on("urgent", SendNotificationJob)

            # 2. Real MemoryDriver + Worker preserves ShouldQueue options and delivers
            async with app.scope():
                await notification.send(user, _QueuedReceiptNotification(88))
            assert await queue_drv.size("urgent") == 2
            assert len(mail_mem.messages) == 0
            assert len(sms_mem.messages) == 0

            # Inspect envelope options (tries, backoff, timeout, queue)
            envelopes = [item.envelope for item in queue_drv._queues["urgent"]]
            assert len(envelopes) == 2
            for env in envelopes:
                assert env.queue == "urgent"
                assert env.max_tries == 5
                assert env.backoff == (2.0, 10.0)
                assert env.timeout == 120.0

            worker = Worker(
                app.queue, queues=("urgent",), connection="memory", stop_when_empty=True
            )
            processed = await worker.run()
            assert processed == 2
            assert len(mail_mem.messages) == 1
            assert mail_mem.messages[0].subject == "Invoice #88"
            assert len(sms_mem.messages) == 1
            assert sms_mem.messages[0].body == "Invoice #88 paid"

            # 3. Custom channel without prepare_queued() fails loudly under ShouldQueue
            async with app.scope():
                with pytest.raises(NotificationError, match="does not support queued delivery"):
                    await notification.send(user, _QueuedCustomChannelNotification())

            # 4. send_now() bypasses ShouldQueue and sends inline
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


async def test_builtin_notification_channels_satisfy_contract(tmp_path: Path) -> None:
    db_path = tmp_path / "builtin_channels.db"
    mail_mem = MemoryTransport()
    sms_mem = MemorySmsDriver()
    slack_mem = MemorySlackDriver()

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
        )
    )
    user = _User(id=55, email="dana@example.com", phone="+15559990000", slack_channel="#alerts")
    alert = _OrderAlert(303)
    try:
        async with TestClient(app) as client:
            await app.migrator().run()

            async with app.scope():
                await contract_notification_channel(
                    MailNotificationChannel(app),
                    notifiable=user,
                    notification=alert,
                    verify_delivered=lambda: len(mail_mem.messages) == 1,
                )

                async def _verify_db() -> bool:
                    rows = await app.db.table("notifications").get()
                    return len(rows) == 1 and rows[0]["notifiable_id"] == "55"

                await contract_notification_channel(
                    DatabaseNotificationChannel(app),
                    notifiable=user,
                    notification=alert,
                    verify_delivered=_verify_db,
                )

                with client.fake_broadcast() as b_fake:
                    await contract_notification_channel(
                        BroadcastNotificationChannel(app),
                        notifiable=user,
                        notification=alert,
                        verify_delivered=lambda: len(b_fake.messages) == 1,
                    )

                await contract_notification_channel(
                    SmsNotificationChannel(app),
                    notifiable=user,
                    notification=alert,
                    verify_delivered=lambda: len(sms_mem.messages) == 1,
                )

                await contract_notification_channel(
                    SlackNotificationChannel(app),
                    notifiable=user,
                    notification=alert,
                    verify_delivered=lambda: len(slack_mem.messages) == 1,
                )
    finally:
        await app.close()


@pytest.mark.integration
async def test_database_notification_channel_postgres(pg_schema_url: str) -> None:
    app = App(
        Options(
            env=read_testing_env({"DB_URL": pg_schema_url}),
            migrations=(notifications_migration(),),
        )
    )
    user = _User(id=77, email="pg@example.com", phone="+15550007777", slack_channel="#pg")
    try:
        async with app.scope():
            await app.migrator().run()
            channel = DatabaseNotificationChannel(app)

            async def _verify_pg_row() -> bool:
                rows = await app.db.table("notifications").get()
                return (
                    len(rows) == 1
                    and rows[0]["notifiable_id"] == "77"
                    and json.loads(rows[0]["data"]) == {"order_id": 404, "status": "ready"}
                    and rows[0]["read_at"] is None
                    and rows[0]["created_at"] is not None
                )

            await contract_notification_channel(
                channel,
                notifiable=user,
                notification=_OrderAlert(404),
                verify_delivered=_verify_pg_row,
            )
    finally:
        await app.close()
