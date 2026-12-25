"""Fakes take effect inside ``with``; forgetting it fails instead of running the real service."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from karu import App, Options, Routes
from karu.config.env import read_testing_env
from karu.testing import (
    HttpFake,
    TestClient,
    fake_broadcast,
    seed_once,
    two_apps,
)
from karu.testing._sse import split_lines
from karu.testing._streaming import StreamingTestResponse, open_stream
from karu.web import json_response

FAKES: dict[str, Callable[[TestClient], Any]] = {
    "fake_events": lambda c: c.fake_events(),
    "fake_queue": lambda c: c.fake_queue(),
    "fake_disk": lambda c: c.fake_disk(),
    "fake_http": lambda c: c.fake_http(),
    "fake_process": lambda c: c.fake_process(),
    "fake_mail": lambda c: c.fake_mail(),
    "fake_broadcast": lambda c: c.fake_broadcast(),
    "features": lambda c: c.features(),
    "fake_notifications": lambda c: c.fake_notifications(),
    "fake_search": lambda c: c.fake_search(),
    "fake_workflows": lambda c: c.fake_workflows(),
    "fake_ai": lambda c: c.fake_ai(),
    "lottery": lambda c: c.lottery([True]),
    "refresh_database": lambda c: c.refresh_database(),
}


def _app(hits: list[str]) -> App:
    def routes(router: Any) -> None:
        async def act(request: Any) -> Any:
            hits.append("act")
            return json_response({})

        router.get("/act", act)

    return App(Options(env=read_testing_env(), routes=Routes(bare=routes)))


@pytest.mark.parametrize("helper", FAKES)
async def test_a_request_with_a_fake_that_was_never_entered_does_not_run(helper: str) -> None:
    hits: list[str] = []
    async with TestClient(_app(hits)) as client:
        FAKES[helper](client)
        with pytest.raises(RuntimeError, match=rf"client\.{helper}.*never entered"):
            await client.get("/act")
    assert hits == []


async def test_a_fake_that_nothing_ran_after_fails_the_client_on_exit() -> None:
    with pytest.raises(RuntimeError, match=r"fake_mail.*never entered"):
        async with TestClient(_app([])) as client:
            client.fake_mail()


async def test_another_error_is_not_replaced_by_the_fake_one() -> None:
    with pytest.raises(ValueError, match="boom"):
        async with TestClient(_app([])) as client:
            client.fake_mail()
            raise ValueError("boom")


async def test_reading_a_fake_that_was_never_entered_fails() -> None:
    http = HttpFake()
    with pytest.raises(RuntimeError, match="never entered"):
        http.assert_nothing_sent()
    async with TestClient(_app([])) as client:
        broadcasts = fake_broadcast(client)
        with pytest.raises(RuntimeError, match="never entered"):
            _ = broadcasts.messages
        with broadcasts:
            pass
        assert broadcasts.messages == []
        replacement = client.fake_disk()
        with pytest.raises(RuntimeError, match="replaces nothing"):
            replacement.assert_exists("a")
        with replacement as disk:
            pass
        disk.assert_missing("a")


async def test_configuring_before_with_still_works() -> None:
    async with TestClient(_app([])) as client:
        fake = client.fake_http().prevent_stray_requests()
        with fake:
            await client.get("/act")
        fake.assert_nothing_sent()


async def test_a_positional_body_names_the_way_to_send_it() -> None:
    async with TestClient(_app([])) as client:
        for send in (client.post, client.put, client.patch, client.delete):
            with pytest.raises(TypeError, match=r"json=.*_json\(url, data\)"):
                await send("/act", {"a": 1})  # ty: ignore[invalid-argument-type]
        for method in (client.inertia().post, client.with_precognition().post):
            with pytest.raises(TypeError, match="by keyword"):
                await method("/act", {"a": 1})  # ty: ignore[invalid-argument-type]


async def test_request_modes_can_be_chained() -> None:
    async with TestClient(_app([])) as client:
        (await client.without_csrf().get("/act")).assert_ok()
        (await client.acting_as(1).get("/act")).assert_ok()


async def test_two_apps_with_redis_broadcast_through_redis() -> None:
    async with two_apps(redis_url="redis://127.0.0.1:1/0") as (a, b):
        assert a.app.config.broadcast.driver == b.app.config.broadcast.driver == "redis"


async def test_one_mode_cannot_be_chained_on_another() -> None:
    async with TestClient(_app([])) as client:
        with client.without_csrf() as api:
            with pytest.raises(TypeError, match="on the client"):
                api.acting_as(1)
            assert client._acting_as_id is None
        assert not client._csrf_disabled


async def test_seeding_does_not_run_past_a_fake_that_was_never_entered() -> None:
    async with TestClient(_app([])) as client:
        client.fake_mail()
        with pytest.raises(RuntimeError, match=r"fake_mail.*never entered"):
            await client.seed_once()
        client.fake_mail()
        with pytest.raises(RuntimeError, match=r"fake_mail.*never entered"):
            await seed_once(client)
        client.fake_mail()
        with pytest.raises(RuntimeError, match=r"fake_mail.*never entered"):
            await seed_once(client.without_csrf())


def test_sse_lines_split_on_cr_and_lf_only() -> None:
    assert split_lines("data: a\u2028b\r\nx\ry\n") == ["data: a\u2028b", "x", "y", ""]


async def test_an_unfinished_event_is_not_delivered() -> None:
    async def events(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"data: a\r\n\r\ndata: cut\n"})

    async with open_stream(events, httpx2.Request("GET", "http://localhost/")) as raw:
        assert [e.data async for e in StreamingTestResponse(raw).sse()] == ["a"]
