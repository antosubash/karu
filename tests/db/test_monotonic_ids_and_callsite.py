"""Tests for monotonic UUIDv7/ULID generation and DBError application callsite capture."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from karu import Options
from karu.db.errors import DBError
from karu.strings.ids import ulid, uuid7
from karu.testing import TestClient


@pytest.mark.asyncio
async def test_uuid7_and_ulid_are_strictly_monotonic_within_same_millisecond() -> None:
    async with TestClient(Options()) as client:
        client.freeze_time(datetime(2026, 12, 31, 12, 0, 0, 123000, tzinfo=UTC))
        async with client.scope():
            uuids = [uuid7() for _ in range(200)]
            ulids = [ulid() for _ in range(200)]

    assert uuids == sorted(uuids)
    assert len(set(uuids)) == 200
    assert ulids == sorted(ulids)
    assert len(set(ulids)) == 200
    # Version nibble is 7 and variant is RFC 4122/9562 (8, 9, a, b).
    for item in uuids:
        assert item[14] == "7"
        assert item[19] in {"8", "9", "a", "b"}


@pytest.mark.asyncio
async def test_failed_db_query_records_application_callsite() -> None:
    async def _run_bad_query(client: TestClient) -> None:
        await client.app.db.select("SELECT * FROM table_that_does_not_exist")

    async with TestClient(
        Options(),
        env={"DB_CONNECTION": "sqlite", "DB_DATABASE": ":memory:"},
    ) as client:
        with pytest.raises(DBError) as exc_info:
            await _run_bad_query(client)
        assert exc_info.value.callsite is not None
        assert "test_monotonic_ids_and_callsite.py" in exc_info.value.callsite
        assert "_run_bad_query" in exc_info.value.callsite


@pytest.mark.asyncio
async def test_failed_db_session_query_records_application_callsite() -> None:
    import sqlalchemy as sa

    async def _run_bad_session_query(client: TestClient) -> None:
        async with client.app.db.session() as session:
            await session.execute(sa.text("SELECT * FROM session_table_missing"))

    async with TestClient(
        Options(),
        env={"DB_CONNECTION": "sqlite", "DB_DATABASE": ":memory:"},
    ) as client:
        with pytest.raises(DBError) as exc_info:
            await _run_bad_session_query(client)
        assert exc_info.value.callsite is not None
        assert "test_monotonic_ids_and_callsite.py" in exc_info.value.callsite
        assert "_run_bad_session_query" in exc_info.value.callsite


@pytest.mark.asyncio
async def test_monotonic_id_overflow_never_rolls_back() -> None:
    from karu.strings import ids as ids_mod

    async with TestClient(Options()) as client:
        client.freeze_time(datetime(2026, 12, 31, 12, 0, 0, 500000, tzinfo=UTC))
        async with client.scope():
            first_u = uuid7()
            state = ids_mod._state_for_current_app()
            assert state is not None
            # Force random counter to max so the next call overflows into ts_ms + 1.
            state._uuid7_last_rand = ids_mod._MASK_74
            second_u = uuid7()
            # Subsequent call in the same frozen ms must stay >= second_u (never roll back).
            third_u = uuid7()
            assert first_u < second_u < third_u

            first_l = ulid()
            state._ulid_last_rand = ids_mod._MASK_80
            second_l = ulid()
            third_l = ulid()
            assert first_l < second_l < third_l
