"""Round-5 DX fixes for the TestClient (session cookies, WS host, SSE streaming, diagnostics)."""

from __future__ import annotations

import asyncio
import re
import warnings
from collections.abc import AsyncIterator

import pytest

from karu import Options, Routes
from karu.config import Config
from karu.middleware import MiddlewareStacks
from karu.routing import Router
from karu.session import MemorySessionStore, StartSession, ValidateCSRFToken
from karu.testing import TestClient, WebSocketClosed
from karu.web import Request, Response, event_stream, html, json_response
from karu.web.sse import SSEEvent
from karu.web.websocket import WebSocket

_TOKEN_RE = re.compile(r'name="_token" value="([^"]+)"')


def _session_options(**extra_env: str) -> Options:
    store = MemorySessionStore()

    def routes(r: Router) -> None:
        async def login_form(req: Request) -> Response:
            return html(f'<form><input name="_token" value="{req.session.token()}"></form>')

        async def login(req: Request) -> Response:
            req.session.put("user", "ada")
            return html("logged in")

        async def dashboard(req: Request) -> Response:
            user = req.session.get("user")
            return html(f"hello {user}") if user else html("guest", status=401)

        async def submit(req: Request) -> Response:
            return html(f"saved by {req.session.get('user')}")

        r.get("/login", login_form)
        r.get("/dashboard", dashboard)
        r.middleware(ValidateCSRFToken()).group(
            lambda g: (g.post("/login", login), g.post("/submit", submit))
        )

    def mw(stacks: MiddlewareStacks) -> None:
        stacks.web.append(StartSession(store, lottery=(0, 100)))

    from karu.config.env import read_testing_env

    env = read_testing_env(extra_env) if extra_env else None
    return Options(env=env, routes=Routes(web=routes), middleware=mw)


# ---------------------------------------------------------------------------
# F2 (clinic#2, classroom#5, polls#3): Secure session cookies over http://localhost
# ---------------------------------------------------------------------------


async def test_default_testing_env_logs_in_and_posts_csrf_form() -> None:
    async with TestClient(_session_options()) as client:
        page = await client.get("/login", headers={"Accept": "text/html"})
        page.assert_ok()
        # The cookie keeps its production-like Secure flag ...
        set_cookie = ";".join(page.headers.get_list("set-cookie")).lower()
        assert "secure" in set_cookie
        match = _TOKEN_RE.search(page.text)
        assert match is not None
        token = match.group(1)
        # ... yet localhost is a secure context (as in browsers), so it is sent back.
        (await client.post("/login", data={"_token": token})).assert_ok()
        (await client.get("/dashboard")).assert_ok().assert_see("hello ada")
        (await client.post("/submit", data={"_token": token})).assert_ok().assert_see(
            "saved by ada"
        )


async def test_secure_cookie_over_plain_http_non_loopback_host_warns() -> None:
    async with TestClient(_session_options(), base_url="http://testserver") as client:
        with pytest.warns(UserWarning, match="Secure"):
            await client.get("/login", headers={"Accept": "text/html"})


async def test_loopback_hosts_do_not_warn_about_secure_cookies() -> None:
    for base in ("http://localhost", "http://127.0.0.1", "http://app.localhost"):
        async with TestClient(_session_options(), base_url=base) as client:
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                await client.get("/login", headers={"Accept": "text/html"})
            (await client.get("/dashboard")).assert_status(401)
            assert "karu_session" in client.cookies


# ---------------------------------------------------------------------------
# polls#5: websocket(headers={"Host": ...}) replaces the default Host header
# ---------------------------------------------------------------------------


async def test_websocket_host_header_override_replaces_default() -> None:
    seen: list[list[tuple[bytes, bytes]]] = []

    async def ws_handler(ws: object) -> None:
        del ws

    def routes(r: Router) -> None:
        r.websocket("/ws", ws_handler)

    async with TestClient(Options(routes=Routes(web=routes))) as client:
        session = client.websocket(
            "/ws", headers={"Host": "evil.example", "Cookie": "a=b"}, cookies={"c": "d"}
        )
        headers = session._scope["headers"]
        seen.append(headers)
    hosts = [v for k, v in seen[0] if k == b"host"]
    cookies = [v for k, v in seen[0] if k == b"cookie"]
    assert hosts == [b"evil.example"]
    assert len(cookies) == 1
    assert b"a=b" in cookies[0] and b"c=d" in cookies[0]


async def test_a_websocket_closed_by_the_server_ends_the_handlers_receive() -> None:
    received: list[str] = []

    async def closer(ws: WebSocket) -> None:
        await ws.accept()
        await ws.close(4000)
        received.append((await ws.receive())["type"])

    options = Options(routes=Routes(bare=lambda r: r.websocket("/ws", closer)))
    async with TestClient(options) as client, asyncio.timeout(1), client.websocket("/ws") as ws:
        with pytest.raises(WebSocketClosed, match="4000"):
            await ws.receive_text()
    assert received == ["websocket.disconnect"]


# ---------------------------------------------------------------------------
# polls#10: incremental reads of a never-ending SSE stream
# ---------------------------------------------------------------------------


def _sse_options() -> Options:
    async def events(req: Request) -> Response:
        async def gen() -> AsyncIterator[object]:
            n = 0
            while True:
                n += 1
                yield SSEEvent(data={"n": n}, event="tick", id=str(n))
                await asyncio.sleep(0)

        return event_stream(gen())

    async def plain(req: Request) -> Response:
        return json_response({"ok": True})

    def routes(r: Router) -> None:
        r.get("/events", events)
        r.get("/plain", plain)

    return Options(routes=Routes(web=routes))


async def test_stream_reads_endless_sse_incrementally() -> None:
    async with TestClient(_sse_options()) as client:
        async with asyncio.timeout(5):
            async with client.stream("GET", "/events") as res:
                res.assert_ok().assert_header("Cache-Control", "no-cache")
                got = []
                async for event in res.sse():
                    got.append(event)
                    if len(got) == 3:
                        break
    assert [e.event for e in got] == ["tick", "tick", "tick"]
    assert [e.id for e in got] == ["1", "2", "3"]
    assert got[2].json() == {"n": 3}


async def test_stream_finite_response_reads_body() -> None:
    async with TestClient(_sse_options()) as client:
        async with client.stream("GET", "/plain") as res:
            body = await res.aread()
        assert res.status_code == 200
        assert body == b'{"ok":true}'


# ---------------------------------------------------------------------------
# polls#15: status assertion failures include X-Karu-Reason and a body excerpt
# ---------------------------------------------------------------------------


async def test_status_assertions_include_karu_reason() -> None:
    async with TestClient(_session_options()) as client:
        res = await client.post("/submit", data={"_token": "nope"})
        with pytest.raises(AssertionError, match="X-Karu-Reason: csrf-"):
            res.assert_redirect()
        with pytest.raises(AssertionError, match="X-Karu-Reason: csrf-"):
            res.assert_ok()
        with pytest.raises(AssertionError, match="X-Karu-Reason: csrf-"):
            res.assert_redirect(status=302)


async def test_client_and_precognition_put_patch_delete_json_helpers() -> None:
    from karu.validation import HandlePrecognition
    from karu.web import json_response as json_resp

    async def echo(request: Request) -> Response:
        raw = await request.body()
        body = await request.json() if raw else None
        return json_resp(
            {"method": request.method, "body": body, "precog": request.headers.get("precognition")}
        )

    def routes(r: Router) -> None:
        r.put("/items/1", echo).middleware(HandlePrecognition()).precognitive()
        r.patch("/items/1", echo).middleware(HandlePrecognition()).precognitive()
        r.delete("/items/1", echo).middleware(HandlePrecognition()).precognitive()

    async with TestClient(Options(routes=Routes(web=routes))) as client:
        (await client.put_json("/items/1", {"name": "a"})).assert_ok().assert_json(
            {"method": "PUT", "body": {"name": "a"}, "precog": None}
        )
        (await client.patch_json("/items/1", {"name": "b"})).assert_ok().assert_json(
            {"method": "PATCH", "body": {"name": "b"}, "precog": None}
        )
        (await client.delete_json("/items/1")).assert_ok().assert_json(
            {"method": "DELETE", "body": None, "precog": None}
        )
        (await client.delete_json("/items/1", {"force": True})).assert_ok().assert_json(
            {"method": "DELETE", "body": {"force": True}, "precog": None}
        )

        precog = client.with_precognition("name")
        (await precog.put_json("/items/1", {"name": "a"})).assert_ok().assert_json(
            {"method": "PUT", "body": {"name": "a"}, "precog": "true"}
        )
        (await precog.patch_json("/items/1", {"name": "b"})).assert_ok().assert_json(
            {"method": "PATCH", "body": {"name": "b"}, "precog": "true"}
        )
        (await precog.delete_json("/items/1")).assert_ok().assert_json(
            {"method": "DELETE", "body": None, "precog": "true"}
        )


def test_app_migrator_and_seeder_have_concrete_return_types() -> None:
    from karu import App
    from karu.migrate.migration import Migrator
    from karu.seed.seeder import SeedRunner

    assert App.migrator.__annotations__["return"] == "Migrator"
    assert App.seeder.__annotations__["return"] == "SeedRunner"
    assert Migrator is not None and SeedRunner is not None


async def _accept(request: Request) -> Response:
    return json_response({"accept": request.headers["accept"], "json": request.expects_json()})


async def test_as_browser_asks_for_pages_until_it_is_restored() -> None:
    def routes(router: Router, _cfg: Config) -> None:
        router.match(("GET", "POST"), "/", _accept)

    page = {"accept": "text/html", "json": False}
    anything = {"accept": "*/*", "json": True}
    async with TestClient(Options(routes=Routes(web=routes))) as client:
        with client.as_browser():
            (await client.get("/")).assert_json(page)
            (await client.post("/", data={"a": "b"})).assert_json(page)
            (await client.post_json("/", {"a": "b"})).assert_json(anything)
            own = await client.get("/", headers={"Accept": "application/json"})
            own.assert_json({"accept": "application/json", "json": True})
        (await client.get("/")).assert_json(anything)
        (await client.as_browser().get("/")).assert_json(page)
