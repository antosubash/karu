"""Moments at the end of the calendar, some of which Python can write but not read again."""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import orm
from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, DBError, open_db
from karu.schema import Blueprint, Schema

_WEST, _EAST = dt.timezone(dt.timedelta(hours=-12)), dt.timezone(dt.timedelta(hours=14))
_OUTSIDE = [
    pytest.param(dt.datetime(9999, 12, 31, 23, 59, 59, tzinfo=_WEST), id="after year 9999"),
    pytest.param(dt.datetime(1, 1, 1, tzinfo=_EAST), id="before year 1"),
]


class Base(orm.Model, DeclarativeBase):
    pass


class Offer(Base):
    __tablename__ = "moment_offers"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    ends_at: Mapped[dt.datetime]


def _offers(t: Blueprint) -> None:
    t.id()
    t.timestamp_tz("ends_at")


@pytest.fixture(params=["sqlite", "postgresql"])
def db_url(request: pytest.FixtureRequest) -> str:
    if request.param == "sqlite":
        return "sqlite+aiosqlite:///:memory:"
    return request.getfixturevalue("pg_schema_url")


@pytest.fixture
async def handle(db_url: str) -> AsyncIterator[DB]:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await Schema(db).create("moment_offers", _offers)
        yield db
    finally:
        await db.close()


@pytest.mark.parametrize("moment", _OUTSIDE)
async def test_a_moment_that_cannot_be_read_again_is_not_stored(
    handle: DB, moment: dt.datetime
) -> None:
    with pytest.raises((DBError, OverflowError)):
        async with handle.session() as session:
            session.add(Offer(ends_at=moment))
    with pytest.raises((DBError, OverflowError)):
        await handle.table("moment_offers").insert({"ends_at": moment})
    assert await handle.table("moment_offers").count() == 0


async def test_a_moment_keeps_its_time_whatever_zone_it_has(handle: DB) -> None:
    moment = dt.datetime(9999, 12, 31, 12, tzinfo=_EAST)
    await handle.table("moment_offers").insert({"ends_at": moment})
    async with handle.session() as session:
        session.add(Offer(ends_at=moment))
    async with handle.session() as session:
        assert list(await session.scalars(sa.select(Offer.ends_at))) == [moment, moment]
