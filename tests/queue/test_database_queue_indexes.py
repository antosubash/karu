"""The database queue stays fast with many waiting jobs, also in a database made before that."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Mapping
from typing import Any

import pytest

from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, open_db
from karu.migrate._checks import find_problems
from karu.queue import DatabaseDriver, JobEnvelope, create_queue_tables
from karu.schema import Blueprint, Schema


@pytest.fixture
async def db(db_url: str) -> AsyncGenerator[DB]:
    database = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        yield database
    finally:
        await database.close()


def _jobs_of_009(bp: Blueprint) -> None:
    """The table as Karu 0.0.9 made it."""
    bp.id()
    bp.string("queue", 128)
    bp.text("payload")
    bp.integer("attempts").default(0)
    bp.float_("reserved_at").nullable()
    bp.float_("available_at")
    bp.float_("created_at")
    bp.index(("queue", "available_at"), name="jobs_ready_idx", where="reserved_at IS NULL")


async def _index_names(db: DB, table: str = "jobs") -> set[str]:
    return {str(idx["name"]) for idx in await Schema(db).indexes(table)}


def _envelopes(count: int) -> list[JobEnvelope]:
    return [JobEnvelope(id=str(n), job_name="noop", payload={"n": n}) for n in range(count)]


@pytest.mark.parametrize("upgraded", [False, True], ids=["new", "upgraded"])
async def test_taking_a_job_never_reads_the_whole_table(
    db: DB, upgraded: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    if upgraded:
        await Schema(db).create("jobs", _jobs_of_009)
    await create_queue_tables(Schema(db))
    driver = DatabaseDriver(db)
    await driver.bulk(_envelopes(5000))  # they all become available at the same moment
    await db.exec("ANALYZE")
    ran: list[tuple[str, Mapping[str, Any]]] = []
    run = db.exec

    async def _recorded(sql: str, params: Mapping[str, Any] | None = None) -> Any:
        ran.append((sql, params or {}))
        return await run(sql, params)

    monkeypatch.setattr(db, "exec", _recorded)
    assert await driver.pop(("default",)) is not None
    [(sql, params)] = ran
    explain = "EXPLAIN" if db.dialect.name == "postgresql" else "EXPLAIN QUERY PLAN"
    rows = (await run(f"{explain} {sql}", params)).rows
    plan = "\n".join(str(list(row.values())[-1]) for row in rows)
    assert "jobs_wait_idx" in plan
    assert "jobs_held_idx" in plan
    assert not re.search(r"Seq Scan|SCAN jobs(?! USING)|Sort|TEMP B-TREE", plan), plan


async def test_jobs_of_a_dead_worker_go_before_the_waiting_ones(db: DB) -> None:
    await create_queue_tables(Schema(db))
    await DatabaseDriver(db).bulk(_envelopes(4))
    dead = DatabaseDriver(db)
    assert [(await _pop(dead)).payload["n"] for _ in range(2)] == [0, 1]
    # For this driver every reservation has lapsed, except those it makes itself.
    await db.exec("UPDATE jobs SET reserved_at = reserved_at - 100 WHERE reserved_at IS NOT NULL")
    driver = DatabaseDriver(db, retry_after=90)
    assert [(await _pop(driver)).payload["n"] for _ in range(4)] == [0, 1, 2, 3]
    assert await driver.pop(("default",)) is None


async def _pop(driver: DatabaseDriver) -> JobEnvelope:
    popped = await driver.pop(("default",))
    assert popped is not None
    return popped[1]


async def test_an_older_jobs_table_is_found_and_upgraded_with_its_jobs(db: DB) -> None:
    await Schema(db).create("jobs", _jobs_of_009)
    await DatabaseDriver(db).bulk(_envelopes(3))
    [problem] = await find_problems(db)
    assert "create_queue_tables(schema)" in problem

    for _ in range(2):  # the second time changes nothing
        async with Schema(db).transaction():
            await create_queue_tables(Schema(db))
        assert await _index_names(db) == {"jobs_wait_idx", "jobs_held_idx"}
    assert await find_problems(db) == []
    assert await DatabaseDriver(db).size() == 3


async def test_an_older_jobs_table_works_before_it_is_upgraded(db: DB) -> None:
    await Schema(db).create("jobs", _jobs_of_009)
    driver = DatabaseDriver(db)
    await driver.bulk(_envelopes(2))
    assert [(await _pop(driver)).payload["n"] for _ in range(2)] == [0, 1]


async def test_the_repair_of_a_jobs_table_with_another_name_names_it(db: DB) -> None:
    def _old(bp: Blueprint) -> None:
        bp.id()
        bp.string("queue", 128)
        bp.float_("reserved_at").nullable()
        bp.float_("available_at")
        bp.index(("queue", "available_at"), name="tasks_ready_idx", where="reserved_at IS NULL")
        # Somebody already made the new indexes by hand.
        bp.index(
            ("queue", "available_at", "id"), name="tasks_wait_idx", where="reserved_at IS NULL"
        )
        bp.index(("queue", "reserved_at"), name="tasks_held_idx", where="reserved_at IS NOT NULL")

    await Schema(db).create("tasks", _old)
    [problem] = await find_problems(db)
    assert "create_queue_tables(schema, jobs_table='tasks', ...)" in problem

    await create_queue_tables(Schema(db), jobs_table="tasks")
    assert await _index_names(db, "tasks") == {"tasks_wait_idx", "tasks_held_idx"}
    assert await find_problems(db) == []
