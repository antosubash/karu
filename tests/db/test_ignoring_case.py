"""Conditions that ignore case do so for every letter, on SQLite as on PostgreSQL."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

import pytest
import sqlalchemy as sa

from karu.config import DatabaseConfig, SecretStr
from karu.db import DB, open_db
from karu.schema import Schema

_PATIENTS = sa.table("case_patients", sa.column("name", sa.String), sa.column("code", sa.Integer))
_NAME = _PATIENTS.c.name


@pytest.fixture
async def patients(db_url: str) -> AsyncGenerator[DB]:
    handle = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await Schema(handle).create(
            "case_patients",
            lambda t: (t.string("name").nullable(), t.integer("code").default(0)),
        )
        names = ("Zoë Müller-Õunapuu", "Ärztin Åse 100%", "ΟΔΟΣΤΡΩΜΑ", None)
        await handle.table("case_patients").insert_many([{"name": name} for name in names])
        yield handle
    finally:
        await handle.close()


@pytest.mark.parametrize(
    ("condition", "found"),
    [
        (_NAME.icontains("MÜLLER"), ["Zoë Müller-Õunapuu"]),
        (_NAME.icontains("ärztin åSE"), ["Ärztin Åse 100%"]),
        (_NAME.icontains("e 100%", autoescape=True), ["Ärztin Åse 100%"]),
        (_NAME.icontains("e_100", autoescape=True), []),
        (_NAME.istartswith("ZOË"), ["Zoë Müller-Õunapuu"]),
        (_NAME.iendswith("ÕUNAPUU"), ["Zoë Müller-Õunapuu"]),
        (_NAME.ilike("%ÅSE%"), ["Ärztin Åse 100%"]),
        (_NAME.not_ilike("%ÅSE%"), ["Zoë Müller-Õunapuu", "ΟΔΟΣΤΡΩΜΑ"]),
        (_NAME.icontains("ΟΔΟΣ"), ["ΟΔΟΣΤΡΩΜΑ"]),  # Python writes a sigma at the end as ς
        (_NAME.contains("MÜLLER"), []),
    ],
)
async def test_sqlalchemy_conditions(patients: DB, condition: Any, found: list[str]) -> None:
    async with patients.session() as session:
        assert list(await session.scalars(sa.select(_NAME).where(condition))) == found


async def test_query_builder(patients: DB) -> None:
    table = patients.table
    assert await table("case_patients").where("name", "ilike", "ZOË MÜ%").count() == 1
    assert await table("case_patients").where_contains_if("name", "õuna").count() == 1
    assert await table("case_patients").where_full_text("name", "åse ärztin").count() == 1


async def test_an_index_on_lower_still_matches_its_rows(patients: DB) -> None:
    """Replacing SQLite's ``lower()`` would leave the index with keys of the old one."""
    if patients.dialect.name == "postgresql":
        pytest.skip("SQLite only")
    await patients.exec("CREATE INDEX case_patients_lower ON case_patients (lower(name))")
    lowered = await patients.scalar("SELECT lower('ÄB')")
    assert lowered == "Äb"


async def test_the_schema_holds_no_function_of_karu(patients: DB) -> None:
    """Other programs, such as the ``sqlite3`` shell, must be able to write to the table."""
    if patients.dialect.name == "postgresql":
        pytest.skip("SQLite only")
    table = sa.Table("case_patients", sa.MetaData(), sa.Column("name", sa.String))
    index = sa.Index("case_a", table.c.name, sqlite_where=table.c.name.ilike("a%"))
    async with patients.session() as session:
        await (await session.connection()).run_sync(index.create)
    sql = await patients.scalar("SELECT sql FROM sqlite_master WHERE name = 'case_a'")
    assert "lower(name)" in sql
    assert "karu_lower" not in sql
