"""Round-5 DX fix ledger#16: ``karu.testing.live_server`` (real socket, lifespan, teardown)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx2
import pytest

from karu import Options, Routes
from karu.routing import Router
from karu.testing import TestClient, live_server
from karu.web import Request, Response, file, json_response
from karu.web.send import send_file

pytestmark = pytest.mark.integration


def _options() -> Options:
    async def hello(req: Request) -> Response:
        return json_response({"host": req.headers.get("host"), "env": req.app.config.app.env})

    def routes(r: Router) -> None:
        r.get("/hello", hello)

    return Options(routes=Routes(api=routes))


async def test_live_server_serves_over_tcp_and_shuts_down() -> None:
    async with live_server(_options()) as server:
        assert server.port > 0
        assert server.url == f"http://127.0.0.1:{server.port}"
        assert server.ws_url.startswith("ws://127.0.0.1:")
        async with httpx2.AsyncClient(base_url=server.url) as http:
            assert (await http.get("/up")).status_code == 200
            body = (await http.get("/api/hello")).json()
        assert body == {"host": f"127.0.0.1:{server.port}", "env": "testing"}
    async with httpx2.AsyncClient() as http:
        with pytest.raises(httpx2.ConnectError):
            await http.get(server.url_for("/up"))


async def test_live_server_accepts_env_overrides_and_rejects_env_with_app() -> None:
    async with live_server(_options(), env={"APP_URL": "https://live.example"}) as server:
        assert server.app.config.app.url == "https://live.example"
    async with TestClient(_options()) as client:
        with pytest.raises(TypeError):
            async with live_server(client.app, env={"A": "b"}):
                pass


async def test_a_finished_download_is_not_reported_as_aborted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "report.txt"
    path.write_bytes(b"x" * 200_000)
    statuses: list[int] = []

    async def download(_req: Request) -> Response:
        return file(path)

    monkeypatch.setattr(
        "karu.web.kernel.record_http_finish", lambda _app, **kw: statuses.append(kw["status"])
    )
    options = Options(routes=Routes(api=lambda r: r.get("/report", download)))
    async with (
        live_server(options) as server,
        httpx2.AsyncClient(base_url=server.url) as http,
    ):
        for _ in range(3):
            response = await http.get("/api/report")
            assert len(response.content) == 200_000
    assert statuses == [200, 200, 200]


async def test_a_file_sent_as_an_error_page_keeps_one_copy_of_its_headers(tmp_path: Path) -> None:
    path = tmp_path / "bad.html"
    path.write_text("bad request")

    async def page(_req: Request) -> Response:
        response = file(path)
        response.status = 400
        response.headers["x-page"] = "1"
        return response

    async with TestClient(Options(routes=Routes(api=lambda r: r.get("/page", page)))) as client:
        response = await client.get("/api/page")
    assert response.status_code == 400
    assert response.headers.get_list("x-page") == ["1"]


async def test_a_file_that_grows_while_it_is_sent_stops_at_its_first_size(tmp_path: Path) -> None:
    path = tmp_path / "app.log"
    path.write_bytes(b"x" * 100_000)
    messages: list[Any] = []

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    async def send(message: Any) -> None:
        if message["type"] == "http.response.start":
            with path.open("ab") as log:
                log.write(b"y" * 100_000)
        messages.append(message)

    scope = {"type": "http", "method": "GET", "headers": [], "asgi": {"spec_version": "2.4"}}
    await send_file(scope, receive, send, file(path))
    assert b"".join(m["body"] for m in messages[1:]) == b"x" * 100_000
    assert [m["more_body"] for m in messages[1:]][-1] is False


async def test_a_quoted_cookie_header_survives_next_to_other_cookies() -> None:
    async def show(req: Request) -> Response:
        return json_response(dict(req.cookies))

    async with TestClient(Options(routes=Routes(api=lambda r: r.get("/c", show)))) as client:
        response = await client.get(
            "/api/c", headers={"Cookie": 'k="a\\073b"; z=1'}, cookies={"q": "1"}
        )
    assert response.json() == {"k": "a;b", "z": "1", "q": "1"}


async def test_a_file_is_sent_when_receive_only_repeats_the_empty_body(tmp_path: Path) -> None:
    path = tmp_path / "a.txt"
    path.write_text("hello")
    messages: list[Any] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Any) -> None:
        messages.append(message)

    scope = {"type": "http", "method": "GET", "headers": []}
    async with asyncio.timeout(5):
        assert await send_file(scope, receive, send, file(path)) == 200
    assert messages[-1]["body"] == b"hello"
