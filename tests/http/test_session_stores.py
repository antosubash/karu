"""Session stores: ownership, damaged entries, and saving a session that is too large."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import redis.asyncio as aioredis
from pydantic import BaseModel

from karu import Options, Routes
from karu.config import DatabaseConfig, read_testing_env
from karu.crypt import SecretStr, generate_key
from karu.db import open_db
from karu.db.tx import is_writer_forced
from karu.redis import RedisSessionStore
from karu.routing import Router
from karu.schema import Schema
from karu.session import (
    DatabaseSessionStore,
    EncryptCookies,
    FileSessionStore,
    StartSession,
    create_sessions_table,
    generate_session_id,
)
from karu.testing import TestClient
from karu.testing.services import require_redis
from karu.web import Request, Response, json_response


async def test_file_store_gc_removes_damaged_and_expired_files(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path)
    live, expired, damaged = (generate_session_id() for _ in range(3))
    await store.write(live, {"a": 1}, 60)
    await store.write(expired, {"a": 1}, 0)
    (tmp_path / f"{damaged}.json").write_text("{")
    assert await store.gc() == 2
    assert await store.read(live) == {"a": 1}


async def test_file_store_keeps_a_session_that_is_renewed_while_it_expires(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FileSessionStore(tmp_path)
    sid = generate_session_id()
    await store.write(sid, {"a": 1}, 0)
    remove_if = store._remove_if

    def renew_first(path: Path, matches: Any) -> bool:
        asyncio.run(store.write(sid, {"a": 2}, 60, existing=True))
        return remove_if(path, matches)

    monkeypatch.setattr(store, "_remove_if", renew_first)
    assert await store.read(sid) is None
    assert await store.read(sid) == {"a": 2}


async def test_file_store_never_brings_back_a_session_destroyed_during_a_write(
    tmp_path: Path,
) -> None:
    store = FileSessionStore(tmp_path)
    for _ in range(100):
        sid = generate_session_id()
        await store.write(sid, {"a": 1}, 60)
        saves = (store.write(sid, {"a": 2}, 60, existing=True) for _ in range(4))
        await asyncio.gather(*saves, store.destroy(sid))
        assert await store.read(sid) is None


async def test_saving_a_session_does_not_pin_reads_to_the_primary() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    pinned: list[bool] = []
    try:
        await create_sessions_table(Schema(db))
        store = DatabaseSessionStore(db)

        async def after(request: Request, next: Any) -> Response:
            response = await next(request)
            pinned.append(is_writer_forced(db.identity))
            return response

        async def home(_request: Request) -> Response:
            return json_response({})

        def web(router: Router) -> None:
            router.get("/", home)

        options = Options(
            env=read_testing_env({"APP_KEY": generate_key()}),
            db=db,
            routes=Routes(web=web),
            middleware=lambda s: s.web.append(after, EncryptCookies(), StartSession(store)),
        )
        async with TestClient(options) as client:
            (await client.get("/")).assert_ok()
        assert pinned == [False]
        assert await db.table("sessions").count() == 1
    finally:
        await db.close()


async def test_long_form_input_does_not_hide_the_validation_errors() -> None:
    class _Form(BaseModel):
        title: str
        body: str

    async def store(request: Request) -> Response:
        await request.validate(_Form)
        return json_response({})

    async def errors(request: Request) -> Response:
        return json_response({"errors": request.session.errors()})

    def web(router: Router) -> None:
        router.post("/posts", store)
        router.get("/errors", errors)

    env = read_testing_env({"APP_KEY": generate_key(), "SESSION_SECURE_COOKIE": "false"})
    options = Options(
        env=env,
        routes=Routes(web=web),
        middleware=lambda stacks: stacks.web.append(EncryptCookies(), StartSession()),
    )
    async with TestClient(options) as client:
        response = await client.post(
            "/posts", data={"body": "x" * 5000}, headers={"Accept": "text/html"}
        )
        assert response.status_code in (302, 303)
        assert "title" in (await client.get("/errors")).json()["errors"]


async def test_redis_store_index_follows_owner_and_drops_expired_ids() -> None:
    client = aioredis.from_url(require_redis())
    prefix = f"karu_test:{uuid4().hex[:8]}:"
    store = RedisSessionStore(client, prefix=prefix)
    moved, short, live = (generate_session_id() for _ in range(3))
    try:
        await store.write(moved, {"n": 1}, 60, user_id=1)
        await store.write(moved, {"n": 1}, 60, user_id=2)
        await store.write(short, {}, 0.001, user_id=1)
        await asyncio.sleep(0.01)
        await store.write(live, {"n": 3}, 60, user_id=1)
        index = await client.zrange(f"{prefix}user_sessions:1", 0, -1)
        assert set(index) == {moved.encode(), live.encode()}

        assert await store.invalidate_user_sessions(1) == 1
        assert await store.read(live) is None
        assert await store.read(moved) == {"n": 1}

        await client.set(f"{prefix}{live}", b"not json")
        assert await store.read(live) is None
    finally:
        await client.delete(*[key async for key in client.scan_iter(match=f"{prefix}*")])
        await client.aclose()
