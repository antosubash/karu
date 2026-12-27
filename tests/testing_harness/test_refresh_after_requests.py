"""What runs after a request uses the transaction of the test too."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import karu
from karu import App, Options, Routes
from karu.config import read_testing_env
from karu.migrate import Migration
from karu.testing import TestClient
from karu.web import Request, Response, json_response
from tests.push_helpers import Browser, add_members, push_options


@pytest.fixture(params=["memory", "file", "postgresql"])
def url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "postgresql":
        return request.getfixturevalue("pg_schema_url")
    return "sqlite:///:memory:" if request.param == "memory" else f"sqlite:///{tmp_path / 'a.db'}"


async def _notes(schema: Any) -> None:
    await schema.create("finish_notes", lambda t: t.string("text"))


async def test_finish_callbacks_and_after_response_hooks(url: str) -> None:
    seen: list[int] = []

    async def store(request: Request) -> Response:
        notes = request.app.db.table("finish_notes")

        async def add() -> None:
            await notes.insert({"text": "later"})
            seen.append(await notes.count())

        async with request.app.db.transaction():
            await notes.insert({"text": "now"})
            karu.on_finish(add)
        request.after_response(add)
        return json_response({})

    options = Options(
        env=read_testing_env({"DB_URL": url}),
        routes=Routes(web=lambda r: r.post("/notes", store)),
        migrations=(Migration(name="0001_finish_notes", up=_notes),),
    )
    async with TestClient(options) as client:
        async with client.refresh_database():
            (await client.post("/notes")).assert_ok()
            assert sorted(seen) == [2, 3]
        assert await client.app.db.table("finish_notes").count() == 0


@pytest.mark.parametrize("url", ["file", "postgresql"], indirect=True)  # They need a connection.
async def test_work_that_an_open_transaction_waits_for_does_not_wait_for_it(url: str) -> None:
    seen: list[str] = []

    async def show(request: Request) -> Response:
        notes = request.app.db.table("finish_notes")

        def count(name: str) -> Any:
            async def run() -> None:
                await notes.count()
                seen.append(name)

            return run

        karu.on_finish(count("finish"))
        request.after_response(count("after_response"))
        return json_response({})

    options = Options(
        env=read_testing_env({"DB_URL": url}),
        routes=Routes(web=lambda r: r.get("/notes", show)),
        migrations=(Migration(name="0001_finish_notes", up=_notes),),
    )
    async with TestClient(options) as client, client.refresh_database():
        async with client.app.db.transaction():
            (await client.get("/notes")).assert_ok()
        assert sorted(seen) == ["after_response", "finish"]


async def test_a_logout_forgets_the_device(url: str) -> None:
    app = App(push_options({"DB_URL": url}))
    async with TestClient(app) as client, client.refresh_database():
        await add_members(app)
        devices = app.db.table("push_subscriptions")

        async def send(path: str, data: Any = None) -> None:
            token = {"X-XSRF-TOKEN": client.cookies["XSRF-TOKEN"]}
            answer = await client.post(path, json=data or {}, headers=token)
            assert answer.status_code < 300

        await client.get("/login")
        await send("/login", {"email": "ann@shop.test"})
        await send("/push-subscriptions", Browser("phone").data)
        # Stored from another tab, so only the login's own clean-up finds it.
        assert await devices.update({"id": "another"}) == 1
        await send("/logout")
        assert await devices.count() == 0
