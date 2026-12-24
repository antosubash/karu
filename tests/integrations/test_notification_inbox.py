"""Reading and updating stored database notifications."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from karu import App, Options
from karu.config.env import read_testing_env
from karu.notification import (
    Notification,
    NotificationError,
    notifications_migration,
)
from karu.testing import TestClient


@dataclass
class _User:
    id: int


@dataclass
class _Team:
    id: int


class _Shipped(Notification):
    def __init__(self, order_id: int) -> None:
        self.order_id = order_id

    def via(self, notifiable: Any) -> tuple[str, ...]:
        return ("database",)

    def to_database(self, notifiable: Any) -> dict[str, Any]:
        return {"order_id": self.order_id}


async def _exercise(url: str) -> None:
    app = App(
        Options(env=read_testing_env({"DB_URL": url}), migrations=(notifications_migration(),))
    )
    me, other, team = _User(1), _User(2), _Team(1)
    try:
        async with TestClient(app) as client, app.scope():
            await app.migrator().run()
            for order_id in (10, 11, 12):
                client.travel(timedelta(minutes=1))
                await app.notifications.send(me, _Shipped(order_id))
            await app.notifications.send([other, team], _Shipped(99))

            inbox = app.notifications.inbox(me)
            stored = await inbox.get()
            assert [n.data["order_id"] for n in stored] == [12, 11, 10]
            assert stored[0].type.endswith("_Shipped")
            assert isinstance(stored[0].created_at, datetime)
            assert [n.data["order_id"] for n in await inbox.get(limit=1, offset=1)] == [11]

            theirs = (await app.notifications.inbox(other).get())[0]
            teams = (await app.notifications.inbox(team).get())[0]
            assert await inbox.mark_as_read(theirs.id, teams.id) == 0
            assert await inbox.delete(theirs.id, teams.id) == 0

            assert await inbox.mark_as_read(stored[0].id) == 1
            assert await inbox.mark_as_read(stored[0].id) == 0
            assert await inbox.count(unread=True) == 2
            assert [n.data["order_id"] for n in await inbox.get(unread=True)] == [11, 10]
            assert (await inbox.get(limit=1))[0].read_at is not None

            assert await inbox.mark_all_as_read() == 2
            assert await inbox.count(unread=True) == 0
            assert await app.notifications.inbox(other).count(unread=True) == 1

            assert await inbox.delete(stored[0].id) == 1
            assert await inbox.count() == 2
            assert await inbox.mark_as_read() == 0
            assert await inbox.delete() == 0
            with pytest.raises(ValueError, match="negative"):
                await inbox.get(limit=-1)
    finally:
        await app.close()


async def test_inbox_reads_only_the_recipients_rows(tmp_path: Path) -> None:
    await _exercise(f"sqlite+aiosqlite:///{tmp_path / 'inbox.db'}")


@pytest.mark.integration
async def test_inbox_on_postgres(pg_schema_url: str) -> None:
    await _exercise(pg_schema_url)


async def test_inbox_refuses_a_recipient_without_id_and_a_replaced_channel() -> None:
    app = App()
    with pytest.raises(NotificationError, match="has no id"):
        app.notifications.inbox(object())

    class _Custom:
        async def send(self, notifiable: Any, notification: Notification) -> None:
            return None

    app.notifications.register_channel("database", _Custom())
    with pytest.raises(NotificationError, match="another one is registered"):
        app.notifications.inbox(_User(1))
