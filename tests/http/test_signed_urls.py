"""Signed URLs are tied to their domain, expiry and query, and ordinary URLs keep theirs."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

import pytest

from karu import Options, Routes
from karu._internal.errors import InvalidSignatureError
from karu._internal.routepattern import parse_pattern
from karu.config import read_testing_env
from karu.crypt import Encrypter, generate_key
from karu.middleware import ValidateSignature
from karu.reverb import authenticate_websocket
from karu.routing import Router
from karu.testing import TestClient
from karu.testing.websocket import WebSocketClosed
from karu.urls import Generator
from karu.urls.generator import ResolvedRoute
from karu.web import Request, Response, json_response
from karu.web.websocket import KaruWebSocket


def _generator(root: str = "https://example.com", **domains: str) -> Generator:
    routes = {
        name: ResolvedRoute(parse_pattern("/verify/{id}"), domain or None)
        for name, domain in domains.items()
    }
    return Generator(root, encrypter=Encrypter(generate_key()), route_resolver=routes.get)


def _verify(generator: Generator, url: str, **options: Any) -> None:
    parts = urlsplit(url)
    generator.verify(parts.path, parts.query, **options)


def test_signed_link_for_one_domain_is_refused_on_another() -> None:
    gen = _generator(admin="admin.example.com", shop="shop.example.com", anywhere="")
    shop, anywhere = gen.signed_route("shop", 1), gen.signed_route("anywhere", 1)
    _verify(gen, shop, domain="shop.example.com")
    _verify(gen, anywhere)
    for url, domain in (
        (shop, "admin.example.com"),
        (shop, None),
        (anywhere, "admin.example.com"),
    ):
        with pytest.raises(InvalidSignatureError):
            _verify(gen, url, domain=domain)


def test_domain_of_a_signed_link_cannot_be_moved_into_the_path() -> None:
    gen = _generator(shop="shop.example.com")
    url = gen.signed_route("shop", 1).replace("https://", "https://example.com//")
    with pytest.raises(InvalidSignatureError):
        _verify(gen, url)


def test_signed_path_works_on_a_route_with_the_apps_own_domain() -> None:
    gen = _generator()
    for domain in ("example.com", "Example.com."):
        _verify(gen, gen.temporary_signed_url("/verify/1", 60), domain=domain)


async def test_middleware_checks_the_domain_of_the_matched_route() -> None:
    async def verify(request: Request) -> Response:
        return json_response({"id": request.path_value("id")})

    def web(router: Router) -> None:
        for name in ("admin", "shop"):
            group = router.domain(f"{name}.example.com").middleware(ValidateSignature())
            group.group(lambda g, name=name: g.get("/verify/{id}", verify).name(name))

    env = read_testing_env({"APP_KEY": generate_key(), "APP_URL": "http://example.com"})
    async with TestClient(Options(env=env, routes=Routes(web=web))) as client:
        url = client.app.urls.signed_route("shop", 1)
        (await client.get(url)).assert_ok()
        (await client.get(url.replace("shop.", "admin."))).assert_status(403)


async def test_middleware_checks_the_domain_of_a_websocket_route() -> None:
    async def hello(ws: KaruWebSocket) -> None:
        await authenticate_websocket(ws)
        await ws.accept()
        await ws.send_text("hi")

    def web(router: Router) -> None:
        for name in ("live", "admin"):
            group = router.domain(f"{name}.example.com").middleware(ValidateSignature())
            group.group(lambda g, name=name: g.websocket("/ws/{id}", hello).name(name))

    env = read_testing_env({"APP_KEY": generate_key(), "APP_URL": "http://example.com"})
    async with TestClient(Options(env=env, routes=Routes(web=web))) as client:
        url = client.app.urls.signed_route("live", 1)
        path = url.removeprefix("http://live.example.com")
        async with client.websocket(path, headers={"host": "live.example.com"}) as ws:
            assert await ws.receive_text() == "hi"
        with pytest.raises(WebSocketClosed):
            async with client.websocket(path, headers={"host": "admin.example.com"}) as ws:
                await ws.receive_text()


def test_expires_stays_signed_and_repeated_keys_keep_their_order() -> None:
    gen = _generator()
    url = gen.temporary_signed_url("/x", 60, {"role": ["user", "admin"]})
    _verify(gen, url + "&utm=mail", ignore=("utm", "expires"))
    later = re.sub(r"expires=(\d+)", lambda m: f"expires={int(m[1]) + 999}", url)
    for changed in (later, url.replace("role=user&role=admin", "role=admin&role=user")):
        assert changed != url
        with pytest.raises(InvalidSignatureError):
            _verify(gen, changed, ignore=("utm", "expires"))


def test_urls_accept_a_path_with_query_and_fragment() -> None:
    gen = _generator("http://localhost:8000", api="api.localhost")
    assert gen.to("/x?y=1#top", {"z": "2"}) == "http://localhost:8000/x?y=1&z=2#top"
    assert gen.to("https://cdn.test/a#top", {"v": "1"}) == "https://cdn.test/a?v=1#top"
    assert gen.route("api", 1) == "http://api.localhost:8000/verify/1"
    assert "name=O%27Brien" in gen.to("/x?name=O'Brien")  # as browsers send it
    signed = gen.temporary_signed_url("/x?y=1", 60)
    assert signed.startswith("http://localhost:8000/x?y=1&expires=")
    _verify(gen, signed)
    with pytest.raises(ValueError, match="Reserved"):
        gen.temporary_signed_url("/x?expires=9", 60)
