"""Rollouts and the anonymous visitor scope."""

from __future__ import annotations

import logging

import pytest

from karu import App, Options, Routes
from karu.config.env import read_testing_env
from karu.feature import (
    IdentifyVisitor,
    MemoryFeatureStore,
    RequireFeature,
    Rollout,
    visitor,
)
from karu.middleware import CacheHeaders, MiddlewareStacks, Next
from karu.routing import Router
from karu.session import EncryptCookies
from karu.testing import TestClient
from karu.web import HttpError, Request, Response, abort, json_response


async def test_a_rollout_is_stable_grows_and_stores_nothing() -> None:
    store = MemoryFeatureStore()
    app = App(Options(env=read_testing_env({}), feature_store=store))
    async with app.scope():
        app.features.define("new", Rollout(20))
        on = {i for i in range(1000) if await app.features.active("new", scope=i)}
        assert 150 < len(on) < 250
        app.features.define("new", Rollout(60), overwrite=True)
        more = {i for i in range(1000) if await app.features.active("new", scope=i)}
        assert on < more
        assert await store.stored_names() == []
        off = next(i for i in range(1000) if i not in more)
        await app.features.activate("new", scope=off)
        assert await app.features.active("new", scope=off)


async def test_a_rollout_without_a_scope_warns(caplog: pytest.LogCaptureFixture) -> None:
    app = App(Options(env=read_testing_env({}), features={"new": Rollout(50)}))
    with caplog.at_level(logging.WARNING, "karu.feature"):
        async with app.scope():
            assert not await app.features.active("new")
    assert "rollout_without_scope" in caplog.text


def test_a_rollout_inside_a_resolver_needs_a_salt() -> None:
    with pytest.raises(TypeError, match="salt"):
        Rollout(10)(1)


@pytest.mark.parametrize("percent", [-1, 101, True])
def test_a_rollout_needs_a_percentage(percent: float) -> None:
    with pytest.raises(ValueError, match="0 to 100"):
        Rollout(percent)


async def _variant(request: Request) -> Response:
    scope = visitor(request)
    await request.app.features.active("new", scope=scope)
    return json_response({"visitor": scope.id})


async def _plain(request: Request) -> Response:
    return json_response({})


async def _missing(request: Request) -> Response:
    visitor(request)
    return abort(404)


def _routes(r: Router) -> None:
    cached = [CacheHeaders(cache_control="public, max-age=60")]
    r.get("/variant", _variant).middleware(*cached)
    r.get("/gated", _plain).middleware(RequireFeature("new", scope=visitor))
    r.get("/plain", _plain).middleware(*cached)
    r.get("/missing", _missing)


async def _note_errors(request: Request, next: Next) -> Response:
    try:
        return await next(request)
    except HttpError:
        return json_response({"caught": True}, status=404)


def _stacks(stacks: MiddlewareStacks) -> None:
    stacks.web.append(EncryptCookies(), _note_errors, IdentifyVisitor())


async def test_a_visitor_keeps_an_id_and_gets_private_pages() -> None:
    store = MemoryFeatureStore()
    options = Options(
        env=read_testing_env({"SESSION_SECURE_COOKIE": "false"}),
        routes=Routes(web=_routes),
        middleware=_stacks,
        features={"new": True},
        feature_store=store,
    )
    async with TestClient(options) as client:
        plain = await client.get("/plain")
        assert "set-cookie" not in plain.headers
        assert plain.headers["cache-control"] == "public, max-age=60"

        missing = await client.get("/missing")
        assert missing.status_code == 404
        assert missing.json() == {"caught": True}  # outer middleware still sees the error
        assert "karu_visitor=" in missing.headers["set-cookie"]
        assert missing.headers["cache-control"].startswith("private")

        first = await client.get("/variant")
        assert "set-cookie" not in first.headers  # the id from the 404 was kept
        assert first.json()["visitor"] not in missing.headers["set-cookie"]  # encrypted
        second = await client.get("/variant")
        assert second.json() == first.json()
        assert "set-cookie" not in second.headers
        for response in (first, second):
            assert response.headers["cache-control"].startswith("private")
            assert "public" not in response.headers["cache-control"]
            assert "Cookie" in response.headers["vary"]

        assert (await client.get("/gated")).status_code == 200
        assert await store.stored_names() == []
