"""A NUL character in a path or query is refused before it can reach a query."""

from __future__ import annotations

from typing import Any

import pytest

from karu import Options, Routes
from karu.config.env import read_testing_env
from karu.middleware.base import Middleware, MiddlewareStacks, Next
from karu.routing import Router
from karu.testing import TestClient, WebSocketClosed
from karu.web import Errors, Request, Response, text


def _options(
    reached: list[str],
    reported: list[BaseException] | None = None,
    global_middleware: Middleware | None = None,
) -> Options:
    async def show(request: Request) -> Response:
        reached.append(request.path)
        return text("ok")

    async def socket(ws: Any) -> None:
        reached.append(ws.url.path)
        await ws.accept()

    def routes(r: Router) -> None:
        r.get("/items/{name}", show)
        r.get("/items", show)
        r.websocket("/ws/{name}", socket)

    async def report(exc: BaseException, request: Request) -> None:
        if reported is not None:
            reported.append(exc)

    def stacks(m: MiddlewareStacks) -> None:
        if global_middleware is not None:
            m.global_.append(global_middleware)

    errors = Errors(report=report)
    env = read_testing_env({})
    return Options(env=env, routes=Routes(web=routes), middleware=stacks, errors=errors)


@pytest.mark.parametrize(
    "url", ["/items/a%00b", "/items?q=a%00b", "/items?a%00b=1", "/missing/%00", "/%00"]
)
@pytest.mark.parametrize("accept", ["text/html", "application/json"])
async def test_a_nul_in_the_address_is_a_bad_request(url: str, accept: str) -> None:
    reached: list[str] = []
    reported: list[BaseException] = []
    async with TestClient(_options(reached, reported)) as client:
        response = await client.get(url, headers={"Accept": accept})
    response.assert_status(400)
    assert response.headers["x-content-type-options"] == "nosniff"
    assert reached == []
    assert reported == []


@pytest.mark.parametrize("url", ["/items/a%00b", "/items?q=a%00b"])
async def test_global_middleware_never_sees_a_nul(url: str) -> None:
    seen: list[str] = []

    class ReadsTheAddress(Middleware):
        async def handle(self, request: Request, next: Next) -> Response:
            seen.append(request.path + request.query_params.get("q", ""))
            return await next(request)

    options = _options([], global_middleware=ReadsTheAddress())
    async with TestClient(options) as client:
        (await client.get("/items?q=ab")).assert_status(200)
        response = await client.get(url)
    response.assert_status(400)
    assert response.headers["x-content-type-options"] == "nosniff"
    assert seen == ["/itemsab"]


async def test_an_encoded_percent_sign_is_not_a_nul() -> None:
    reached: list[str] = []
    async with TestClient(_options(reached)) as client:
        (await client.get("/items/a%2500b?q=%2500")).assert_status(200)
    assert reached == ["/items/a%00b"]


@pytest.mark.parametrize("url", ["/ws/a\x00b", "/ws/a?token=%00"])
async def test_a_websocket_with_a_nul_in_its_address_is_closed(url: str) -> None:
    reached: list[str] = []
    async with TestClient(_options(reached)) as client:
        with pytest.raises(WebSocketClosed) as closed:
            async with client.websocket(url):
                pass
    assert closed.value.code == 1008
    assert reached == []
