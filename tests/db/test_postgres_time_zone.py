"""The session time zone of PostgreSQL connections, which is UTC whatever the server's is."""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import AsyncIterator
from urllib.parse import quote, urlparse

import psycopg
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, open_db
from karu.schema import Schema

_LAST = dt.datetime(9999, 12, 31, 23, 59, 59, tzinfo=dt.UTC)
_FIRST = dt.datetime(1, 1, 1, tzinfo=dt.UTC)
_ZONE = "SELECT current_setting('TimeZone')"


@pytest.fixture(params=["Europe/Berlin", "America/New_York"])
def zoned_url(pg_schema_url: str, request: pytest.FixtureRequest) -> str:
    """A URL whose sessions start in another zone, as with one set for the server or the role."""
    return f"{pg_schema_url}{quote(f' -c TimeZone={request.param}')}"


@pytest.fixture
async def db(zoned_url: str) -> AsyncIterator[DB]:
    db = open_db(DatabaseConfig(url=SecretStr(zoned_url), read_urls=(SecretStr(zoned_url),)))
    yield db
    await db.close()


async def test_every_moment_that_is_stored_can_be_read(db: DB) -> None:
    await Schema(db).create(
        "moments", lambda t: (t.id(), t.timestamp_tz("at"), t.timestamp("wall"))
    )
    for moment in (_FIRST, _LAST):
        await db.table("moments").insert({"at": moment, "wall": moment})
    rows = await db.table("moments").order_by("id").get()
    assert [row["at"] for row in rows] == [_FIRST, _LAST]
    assert [row["wall"] for row in rows] == [
        _FIRST.replace(tzinfo=None),
        _LAST.replace(tzinfo=None),
    ]


async def _zone(session: AsyncSession) -> str:
    return (await session.execute(sa.text(_ZONE))).scalar_one()


@pytest.mark.parametrize("by_provider", [False, True], ids=["password", "password provider"])
async def test_all_ways_to_connect_use_utc(zoned_url: str, by_provider: bool) -> None:
    url = SecretStr(zoned_url)
    provider = (lambda: urlparse(zoned_url).password or "") if by_provider else None
    db = open_db(DatabaseConfig(url=url, read_urls=(url,)), password_provider=provider)
    try:
        assert await db.scalar(_ZONE) == "UTC"  # from the replica
        with pytest.raises(RuntimeError):
            async with db.transaction():
                assert await db.scalar(_ZONE) == "UTC"
                raise RuntimeError
        async with db.session() as session:  # the same connection, after its rollback
            assert await _zone(session) == "UTC"
        async with db.session(read_only=True) as session:
            assert await _zone(session) == "UTC"
        path = await db.scalar("SELECT current_setting('search_path')")
        assert path.startswith("karu_t_")  # the other options of the URL still count
    finally:
        await db.close()


async def test_a_connection_that_fails_to_set_the_zone_is_closed(
    zoned_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[psycopg.AsyncConnection] = []

    async def refuse(self: psycopg.AsyncConnection, *_args: object, **_kwargs: object) -> None:
        opened.append(self)
        raise asyncio.CancelledError

    monkeypatch.setattr(psycopg.AsyncConnection, "execute", refuse)
    db = open_db(DatabaseConfig(url=SecretStr(zoned_url)))
    with pytest.raises(asyncio.CancelledError):
        await db.scalar(_ZONE)
    assert [conn.closed for conn in opened] == [True]
    await db.close()
