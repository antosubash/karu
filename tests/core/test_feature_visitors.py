"""Rollouts and the anonymous visitor scope."""

from __future__ import annotations

import base64
from collections.abc import AsyncGenerator

import pytest

from karu import Options, Routes
from karu._internal.errors import KaruError
from karu.config.env import read_testing_env
from karu.crypt import Encrypter
from karu.feature import (
    IdentifyVisitor,
    MemoryFeatureStore,
    RequireFeature,
    visitor,
)
from karu.middleware import CacheHeaders, MiddlewareStacks, Next
from karu.routing import Router
from karu.session import EncryptCookies
from karu.testing import TestClient
from karu.web import HttpError, Request, Response, abort, json_response, stream


async def _variant(request: Request) -> Response:
    scope = visitor(request)
    await request.app.features.active("new", scope=scope)
    return json_response({"visitor": scope.id})


async def _plain(request: Request) -> Response:
    return json_response({})


async def _missing(request: Request) -> Response:
    visitor(request)
    return abort(404)


async def _late(request: Request) -> Response:
    async def chunks() -> AsyncGenerator[str]:
        try:
            yield visitor(request).id
        except KaruError as exc:
            yield str(exc)

    return stream(chunks())


def _routes(r: Router) -> None:
    cached = [CacheHeaders(cache_control="public, max-age=60")]
    r.get("/variant", _variant).middleware(*cached)
    r.get("/gated", _plain).middleware(RequireFeature("new", scope=visitor))
    r.get("/plain", _plain).middleware(*cached)
    r.get("/missing", _missing)
    r.get("/late", _late)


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


@pytest.mark.parametrize("except_", [(), ("karu_visitor",)])
async def test_the_id_survives_the_cookie_settings(except_: tuple[str, ...]) -> None:
    def stacks(s: MiddlewareStacks) -> None:
        other = Encrypter("base64:" + base64.b64encode(b"k" * 32).decode())
        s.web.append(EncryptCookies(except_=except_, encrypter=other), IdentifyVisitor())

    options = Options(
        env=read_testing_env({"SESSION_SECURE_COOKIE": "false"}),
        routes=Routes(web=_routes),
        middleware=stacks,
        features={"new": True},
    )
    async with TestClient(options) as client:
        missing = await client.get("/missing")
        first = await client.get("/variant")
        second = await client.get("/variant")
        assert "set-cookie" in missing.headers
        assert first.json() == second.json()
        assert "set-cookie" not in second.headers


async def test_late_calls_and_a_wrong_order_are_refused() -> None:
    def backwards(s: MiddlewareStacks) -> None:
        s.web.append(IdentifyVisitor(), EncryptCookies())

    env = read_testing_env({"SESSION_SECURE_COOKIE": "false"})
    async with TestClient(Options(env=env, routes=Routes(web=_routes), middleware=_stacks)) as c:
        assert "before returning" in (await c.get("/late")).text
    async with TestClient(Options(env=env, routes=Routes(web=_routes), middleware=backwards)) as c:
        assert (await c.get("/plain")).status_code == 500


async def test_outer_middleware_may_use_the_visitor_and_replace_the_response() -> None:
    async def analytics(request: Request, next: Next) -> Response:
        response = await next(request)
        seen = visitor(request).id
        if request.path == "/variant":
            raise HttpError("replaced", status_code=503)
        return response.with_header("X-Seen", seen)

    def stacks(s: MiddlewareStacks) -> None:
        s.web.append(EncryptCookies(), analytics, IdentifyVisitor())

    options = Options(
        env=read_testing_env({"SESSION_SECURE_COOKIE": "false"}),
        routes=Routes(web=_routes),
        middleware=stacks,
    )
    async with TestClient(options) as client:
        replaced = await client.get("/variant")
        assert replaced.status_code == 503
        assert replaced.headers["set-cookie"].count("karu_visitor=") == 1
        assert replaced.headers["cache-control"].startswith("private")

        client_id = (await client.get("/plain")).headers["x-seen"]
        assert client_id == (await client.get("/plain")).headers["x-seen"]
