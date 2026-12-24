"""Request pipeline: limits, timeouts, error handling, streaming, caching and route groups."""

from __future__ import annotations

import asyncio
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

import pytest

from karu import App, Options, Routes, web
from karu._internal.errors import ClientDisconnectedError
from karu.config import AppConfig, Config, CORSConfig, ServerConfig, read_testing_env
from karu.cookie import new as new_cookie
from karu.errors import HttpError, PayloadTooLargeError, RequestTimeoutError
from karu.middleware import CacheHeaders, MiddlewareStacks
from karu.rate import Throttle
from karu.routing import Router
from karu.testing import ASGIResult, call_asgi
from karu.web.body import READ_AHEAD, BoundedReceive


class RecordingReporter:
    def __init__(self) -> None:
        self.reported: list[BaseException] = []

    async def report(self, exc: BaseException, **_ctx: Any) -> None:
        self.reported.append(exc)


def make_app(routes: Any = None, *, api: Any = None, **options: Any) -> App:
    options.setdefault("config", Config(app=AppConfig(env="production", url="http://app.test")))
    app = App(Options(env=read_testing_env(), routes=Routes(web=routes, api=api), **options))
    recorder: Any = RecordingReporter()
    app.error_reporter = recorder
    return app


def reported(app: App) -> list[BaseException]:
    reporter: Any = app.error_reporter
    return reporter.reported


async def fetch(app: App, method: str, path: str, **kwargs: Any) -> ASGIResult:
    headers = {"host": "app.test", **kwargs.pop("headers", {})}
    return await call_asgi(app, method, path, headers=headers, **kwargs)


async def ok(_request: web.Request) -> web.Response:
    return web.text("ok")


def raw_scope(path: str, headers: dict[str, bytes], method: str = "GET") -> dict[str, Any]:
    return {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": b"",
        "scheme": "http",
        "client": ("10.0.0.1", 1234),
        "headers": [(k.encode(), v) for k, v in headers.items()],
    }


async def run_raw(app: App, scope: dict[str, Any], messages: list[dict[str, Any]]) -> list[Any]:
    """Drive the app with exact receive() messages; receive() blocks once they run out."""
    sent: list[Any] = []

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(0)
        if messages:
            return messages.pop(0)
        return await asyncio.Future()

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    await asyncio.wait_for(app(scope, receive, send), timeout=5)
    return sent


# --- hosts and trusted proxies ---------------------------------------------------------------


@pytest.mark.parametrize("port", [b"\xb2", b"9" * 5000, b"0", b"65536", b"+80"])
async def test_malformed_host_port_is_not_a_server_error(port: bytes) -> None:
    app = make_app(lambda r: r.get("/", ok))
    sent = await run_raw(
        app,
        raw_scope("/", {"host": b"app.test:" + port, "content-length": b"\xb2"}),
        [{"type": "http.request", "body": b""}],
    )
    assert sent[0]["status"] == 400  # falls back to "localhost", which TrustHosts refuses


def resolve(headers: dict[str, str], *trusted: str) -> tuple[str, bool, str]:
    from starlette.datastructures import MutableHeaders

    proxies = web.parse_proxies(*(trusted or ("10.0.0.0/8",)))
    return proxies.apply("10.0.0.1", "http", MutableHeaders({"host": "app.com", **headers}))


def test_client_forwarded_header_is_ignored_behind_an_x_forwarded_proxy() -> None:
    assert resolve(
        {"x-forwarded-for": "5.5.5.5", "forwarded": "for=6.6.6.6;host=evil.com;proto=https"}
    ) == ("5.5.5.5", False, "app.com")


def test_forwarded_uses_the_entry_added_by_the_trusted_proxy() -> None:
    client, proxy = "for=6.6.6.6;host=evil.com;proto=http", "for=5.5.5.5;host=app.com;proto=https"
    assert resolve({"forwarded": f"{client}, {proxy}"}) == ("5.5.5.5", True, "app.com")
    two_hops = f"{client}, {proxy}, for=10.0.0.2;host=inner;proto=http"
    assert resolve({"forwarded": two_hops}) == ("5.5.5.5", True, "app.com")


def test_x_forwarded_uses_the_values_added_by_the_trusted_proxy() -> None:
    appended = {
        "x-forwarded-for": "6.6.6.6, 5.5.5.5",
        "x-forwarded-host": "evil.com, app.com",
        "x-forwarded-proto": "https, http",
        "x-forwarded-port": "9999, 8080",
    }
    assert resolve(appended) == ("5.5.5.5", False, "app.com:8080")
    # Without a client address the last value is still the one the proxy added.
    assert resolve({"x-forwarded-host": "evil.com, app.com"})[2] == "app.com"


def test_x_forwarded_values_follow_the_client_through_two_proxies() -> None:
    hops = {"x-forwarded-for": "5.5.5.5, 10.0.0.2"}
    assert resolve({**hops, "x-forwarded-proto": "https, http"}) == ("5.5.5.5", True, "app.com")
    # The inner proxy overwrote the value, so it goes for every hop.
    assert resolve({**hops, "x-forwarded-proto": "https"}) == ("5.5.5.5", True, "app.com")
    three = {"x-forwarded-for": "5.5.5.5, 10.0.0.3, 10.0.0.2"}
    assert resolve({**three, "x-forwarded-host": "evil.com, inner"})[2] == "app.com"


def test_a_wildcard_proxy_believes_only_the_nearest_hop() -> None:
    headers = {"x-forwarded-for": "6.6.6.6, 5.5.5.5", "x-forwarded-host": "evil.com, app.com"}
    assert resolve(headers, "*") == ("5.5.5.5", False, "app.com")


@pytest.mark.parametrize("extra", ["x-forwarded-prefix", "x-forwarded-port", "x-forwarded-ssl"])
def test_other_x_forwarded_headers_do_not_switch_forwarded_off(extra: str) -> None:
    forwarded = "for=5.5.5.5;host=shop.com;proto=https"
    assert resolve({"forwarded": forwarded, extra: "1"}) == ("5.5.5.5", True, "shop.com")


def test_repeated_x_forwarded_for_lines_are_read_as_one_list() -> None:
    from starlette.datastructures import MutableHeaders

    raw = [
        (b"host", b"app.com"),
        (b"x-forwarded-for", b"6.6.6.6"),
        (b"x-forwarded-for", b"5.5.5.5"),
    ]
    headers = MutableHeaders(raw=raw)
    assert web.parse_proxies("10.0.0.0/8").apply("10.0.0.1", "http", headers)[0] == "5.5.5.5"


async def test_request_paths_keep_their_spaces() -> None:
    async def echo(request: web.Request) -> web.Response:
        return web.json_response([request.path, request.path_value("path")])

    app = make_app(lambda r: r.get("/files/{path:path}", echo))
    res = await fetch(app, "GET", "/files/report ")
    assert res.body == b'["/files/report ","report "]'


# --- body limits -----------------------------------------------------------------------------


async def test_a_route_can_raise_the_global_body_limit() -> None:
    async def size(request: web.Request) -> web.Response:
        return web.text(str(len(await request.body())))

    def routes(r: Router) -> None:
        r.post("/big", size).limits(web.Limits(body=100_000))
        r.post("/small", size)

    cfg = Config(
        app=AppConfig(env="production", url="http://app.test"),
        server=ServerConfig(max_body_bytes=1000),
    )
    app = make_app(routes, config=cfg)
    body = b"x" * 50_000
    headers = {"content-length": str(len(body)), "content-type": "text/plain"}
    assert (await fetch(app, "POST", "/big", body_chunks=[body], headers=headers)).text == "50000"
    assert (await fetch(app, "POST", "/small", body_chunks=[body], headers=headers)).status == 413


async def test_empty_json_body_is_no_input_but_json_still_refuses_it() -> None:
    async def read_input(request: web.Request) -> web.Response:
        return web.json_response(await request.all_input())

    async def read_json(request: web.Request) -> web.Response:
        return web.json_response(await request.json())

    def routes(r: Router) -> None:
        r.get("/input", read_input)
        r.get("/json", read_json)

    app = make_app(routes)
    headers = {"content-type": "application/json"}
    res = await fetch(app, "GET", "/input", query_string=b"page=2", headers=headers)
    assert (res.status, res.body) == (200, b'{"page":"2"}')
    assert (await fetch(app, "GET", "/json", headers=headers)).status == 400


async def test_watching_for_a_disconnect_keeps_body_chunks_for_the_reader() -> None:
    chunks = [bytes([65 + i]) * 3 for i in range(6)]
    messages: list[dict[str, Any]] = [
        {"type": "http.request", "body": c, "more_body": c != chunks[-1]} for c in chunks
    ]

    async def echo(request: web.Request) -> web.Response:
        async def body() -> Any:
            async for chunk in request.stream():
                await asyncio.sleep(0.001)
                yield chunk

        return web.stream(body())

    app = make_app(lambda r: r.post("/echo", echo), api=None)
    headers = {"host": b"app.test", "accept": b"application/json"}
    sent = await run_raw(app, raw_scope("/echo", headers, "POST"), messages)
    assert b"".join(m.get("body", b"") for m in sent) == b"".join(chunks)


def body_messages(*chunks: bytes, end: str = "http.disconnect") -> Any:
    """Return a receive() that hands out an unfinished body, then ``end``."""
    messages: list[dict[str, Any]] = [
        {"type": "http.request", "body": chunk, "more_body": True} for chunk in chunks
    ]

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(0)
        return messages.pop(0) if messages else {"type": end}

    receive.__dict__["left"] = messages
    return receive


async def test_watcher_does_not_outrun_an_active_reader() -> None:
    receive = body_messages(*[b"x" * READ_AHEAD] * 6)
    bounded = BoundedReceive(receive, max_bytes=10 * READ_AHEAD)
    reader = bounded.iter_chunks()
    got = len(await anext(reader))
    watcher = asyncio.create_task(bounded.watch_disconnect())
    await asyncio.sleep(0.01)
    assert len(receive.left) == 4  # one chunk is buffered and the rest waits for the reader

    with pytest.raises(ClientDisconnectedError):
        async for chunk in reader:
            got += len(chunk)
    assert got == 6 * READ_AHEAD
    await asyncio.wait_for(watcher, 1)
    assert bounded.disconnected.is_set()


@pytest.mark.parametrize("body_timeout", [0.05, 0])
async def test_a_disconnect_is_noticed_behind_a_large_unread_body(
    body_timeout: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("karu.web.body.UNREAD_BODY_TIMEOUT", 0.05)
    receive = body_messages(*[b"x" * READ_AHEAD] * 3)
    bounded = BoundedReceive(receive, max_bytes=10 * READ_AHEAD, body_timeout=body_timeout)
    watcher = asyncio.create_task(bounded.watch_disconnect())
    await asyncio.sleep(0.01)
    assert len(receive.left) == 2  # not the whole upload is held in memory
    await asyncio.wait_for(watcher, 1)
    assert bounded.disconnected.is_set()
    assert await bounded.peek() == b""
    with pytest.raises(RequestTimeoutError):
        await bounded.read_all()


async def test_a_disconnect_is_noticed_after_the_reader_stopped_early() -> None:
    bounded = BoundedReceive(body_messages(*[b"x" * READ_AHEAD] * 5), max_bytes=10 * READ_AHEAD)
    reader = bounded.iter_chunks()
    await anext(reader)
    watcher = asyncio.create_task(bounded.watch_disconnect())
    await asyncio.sleep(0.01)
    await reader.aclose()
    await asyncio.wait_for(watcher, 1)
    assert bounded.disconnected.is_set()


async def test_the_watcher_outlasts_the_body_timeout_but_a_reader_does_not() -> None:
    gone = asyncio.Event()

    async def receive() -> dict[str, Any]:
        await gone.wait()
        return {"type": "http.disconnect"}

    bounded = BoundedReceive(receive, max_bytes=10, body_timeout=0.01)
    watcher = asyncio.create_task(bounded.watch_disconnect())
    await asyncio.sleep(0)
    with pytest.raises(RequestTimeoutError):
        await bounded.read_all()
    assert not watcher.done()
    gone.set()
    await asyncio.wait_for(watcher, 1)
    assert bounded.disconnected.is_set()


async def test_reader_gets_the_size_error_that_the_watcher_ran_into() -> None:
    bounded = BoundedReceive(body_messages(b"12345", b"6"), max_bytes=3)
    await bounded.watch_disconnect()
    assert bounded.disconnected.is_set()
    with pytest.raises(PayloadTooLargeError):
        await bounded.read_all()


async def test_peek_leaves_the_size_limit_to_the_matched_route() -> None:
    bounded = BoundedReceive(body_messages(b"12345", b"67"), max_bytes=3)
    assert await bounded.peek() == b"12345"
    with pytest.raises(PayloadTooLargeError):
        bounded.check_limit()
    bounded.set_limit(10)
    chunks = bounded.iter_chunks()
    assert [await anext(chunks), await anext(chunks)] == [b"12345", b"67"]


# --- errors ----------------------------------------------------------------------------------


async def test_only_an_expired_route_timeout_is_a_408() -> None:
    async def own_timeout(_request: web.Request) -> web.Response:
        raise TimeoutError("database")

    async def slow(_request: web.Request) -> web.Response:
        await asyncio.sleep(5)
        return web.text("late")

    def routes(r: Router) -> None:
        r.get("/own", own_timeout).timeout(5)
        r.get("/slow", slow).timeout(0.01)

    app = make_app(routes)
    assert (await fetch(app, "GET", "/own")).status == 500
    assert [str(e) for e in reported(app)] == ["database"]
    assert (await fetch(app, "GET", "/slow")).status == 408
    assert len(reported(app)) == 1


async def test_a_missing_file_gets_a_rendered_and_reported_error() -> None:
    hooks: list[str] = []

    async def missing(request: web.Request) -> web.Response:
        request.after_response(lambda: hooks.append("after"))
        return web.download(Path("/nope/missing.pdf"))

    app = make_app(lambda r: r.get("/file", missing))
    res = await fetch(app, "GET", "/file", headers={"accept": "application/json"})
    assert (res.status, res.body) == (500, b'{"message":"Internal Server Error"}')
    assert res.header("x-frame-options") == "SAMEORIGIN"
    assert res.header("x-request-id")
    assert len(reported(app)) == 1
    assert hooks == ["after"]


async def test_an_error_inside_a_stream_is_reported_and_cuts_the_response() -> None:
    hooks: list[str] = []

    async def export(request: web.Request) -> web.Response:
        async def rows() -> Any:
            yield b"first"
            raise ValueError("row 2")

        request.after_response(lambda: hooks.append("after"))
        return web.stream(rows())

    app = make_app(lambda r: r.get("/export", export))
    sent: list[Any] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b""} if not sent else await asyncio.Future()

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    with pytest.raises(ValueError, match="row 2"):
        await app(raw_scope("/export", {"host": b"app.test"}), receive, send)
    assert [str(e) for e in reported(app)] == ["row 2"]
    assert sent[-1].get("more_body") is True  # never completed
    assert hooks == ["after"]


async def test_a_send_that_fails_means_the_client_left() -> None:
    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b""}

    async def send(_message: MutableMapping[str, Any]) -> None:
        raise OSError("connection lost")

    app = make_app(lambda r: r.get("/", ok))
    await app(raw_scope("/", {"host": b"app.test"}), receive, send)
    assert reported(app) == []


async def test_a_broken_render_hook_falls_back_to_the_default_error() -> None:
    def render(_request: web.Request, _exc: BaseException) -> web.Response | None:
        raise KeyError("render bug")

    app = make_app(errors=web.Errors(render=render))
    res = await fetch(app, "GET", "/unknown")
    assert res.status == 404
    assert [type(e) for e in reported(app)] == [KeyError]


async def test_a_render_hook_can_answer_with_another_http_error() -> None:
    calls = 0

    def render(_request: web.Request, _exc: BaseException) -> web.Response | None:
        nonlocal calls
        calls += 1
        raise HttpError("Gone for good", status_code=410)

    app = make_app(errors=web.Errors(render=render))
    res = await fetch(app, "GET", "/unknown", headers={"accept": "application/json"})
    assert (res.status, res.body) == (410, b'{"message":"Gone for good"}')
    assert calls == 1
    assert reported(app) == []


async def test_errors_from_global_middleware_get_cors_headers() -> None:
    async def refuse(_request: web.Request, _next: Any) -> web.Response:
        raise HttpError("slow down", status_code=429)

    def middleware(stacks: MiddlewareStacks) -> None:
        stacks.global_.append(refuse)

    cfg = Config(
        app=AppConfig(env="production", url="http://app.test"),
        cors=CORSConfig(allowed_origins=("https://spa.test",)),
    )
    app = make_app(api=lambda r: r.get("/x", ok), config=cfg, middleware=middleware)
    res = await fetch(app, "GET", "/api/x", headers={"origin": "https://spa.test"})
    assert res.status == 429
    assert res.header("access-control-allow-origin") == "https://spa.test"
    assert res.header("x-frame-options") == "SAMEORIGIN"


async def test_the_api_prefix_decides_json_unless_the_route_does() -> None:
    async def conflict(_request: web.Request) -> web.Response:
        raise HttpError("taken", status_code=409)

    def routes(r: Router) -> None:
        r.get("/api/web", conflict)
        r.get("/api/page", conflict).json_only(False)

    app = make_app(routes)
    assert (await fetch(app, "GET", "/api/web")).body == b'{"message":"taken"}'
    assert "text/html" in ((await fetch(app, "GET", "/api/page")).header("content-type") or "")


# --- route groups ----------------------------------------------------------------------------


async def test_without_skips_group_middleware_but_not_the_routes_own() -> None:
    calls: list[str] = []

    class Tag:
        def __init__(self, name: str) -> None:
            self.name = name

        async def handle(self, request: web.Request, next: Any) -> web.Response:
            calls.append(self.name)
            return await next(request)

    async def fn(request: web.Request, next: Any) -> web.Response:
        calls.append("fn")
        return await next(request)

    def group(g: Router) -> None:
        g.get("/plain", ok)
        g.get("/own", ok).middleware(Tag("own")).without(Tag)
        g.get("/no-fn", ok).without(fn)
        g.without(Tag).middleware(Tag("inner")).get("/nested", ok)

    app = make_app(lambda r: r.middleware(Tag("group"), fn).group(group))
    seen = {}
    for path in ("/plain", "/own", "/no-fn", "/nested"):
        calls.clear()
        await fetch(app, "GET", path)
        seen[path] = list(calls)
    assert seen == {
        "/plain": ["group", "fn"],
        "/own": ["fn", "own"],
        "/no-fn": ["group"],
        "/nested": ["fn", "inner"],
    }


async def test_throttles_with_different_limits_do_not_share_a_window() -> None:
    def routes(r: Router) -> None:
        r.get("/a", ok).middleware(Throttle(60, 60))
        r.get("/login", ok).middleware(Throttle(3, 3600))
        r.get("/both", ok).middleware(Throttle(100, 60), Throttle(4, 60))

    app = make_app(routes)
    for _ in range(4):
        assert (await fetch(app, "GET", "/a")).status == 200
    assert [(await fetch(app, "GET", "/login")).status for _ in range(4)] == [200, 200, 200, 429]
    assert [(await fetch(app, "GET", "/both")).status for _ in range(5)] == [*[200] * 4, 429]


# --- caching, redirects and events -----------------------------------------------------------


@pytest.mark.parametrize(
    ("cache_control", "expected"),
    [
        ("public, max-age=600, s-maxage=900", "private, max-age=600"),
        ("max-age=600", "private, max-age=600"),
        ("private, max-age=5", "private, max-age=5"),
        ("no-cache", "private, no-cache"),
        ('public, no-cache="A, B", max-age=5', 'private, no-cache="A, B", max-age=5'),
    ],
)
async def test_responses_that_set_cookies_are_never_shared(
    cache_control: str, expected: str
) -> None:
    async def with_cookie(_request: web.Request) -> web.Response:
        return web.text("hi").with_cookie(new_cookie("seen", "1"))

    def routes(r: Router) -> None:
        cached = r.middleware(CacheHeaders(cache_control=cache_control))
        cached.get("/cookie", with_cookie)
        cached.get("/plain", ok)

    app = make_app(routes)
    assert (await fetch(app, "GET", "/cookie")).header("cache-control") == expected
    assert (await fetch(app, "GET", "/plain")).header("cache-control") == cache_control


async def test_cache_headers_only_mark_successful_reads_as_cacheable() -> None:
    async def leave(_request: web.Request) -> web.Response:
        return web.redirect("/login")

    restrictive = {"/never": "no-store", "/mine": "private", "/stale": "max-age=0"}

    def routes(r: Router) -> None:
        for prefix, value in restrictive.items() | {("/public", "public, max-age=600")}:
            group = r.prefix(prefix).middleware(CacheHeaders(cache_control=value))
            group.get("/redirect", leave)
            group.post("/form", ok)
            group.get("/page", ok)

    app = make_app(routes)

    async def header(method: str, path: str) -> str | None:
        return (await fetch(app, method, path)).header("cache-control")

    assert await header("GET", "/public/page") == "public, max-age=600"
    assert await header("GET", "/public/redirect") is None
    assert await header("POST", "/public/form") is None
    for prefix, value in restrictive.items():
        assert await header("GET", f"{prefix}/redirect") == value
        assert await header("POST", f"{prefix}/form") == value


@pytest.mark.parametrize("value", ["max-age=0, stale-while-revalidate=60", "s-maxage=5"])
async def test_stale_or_shared_lifetimes_count_as_reuse(value: str) -> None:
    mw = CacheHeaders(cache_control=value)
    app = make_app(lambda r: r.middleware(mw).post("/form", ok))
    assert (await fetch(app, "POST", "/form")).header("cache-control") is None


async def test_a_private_lifetime_still_keeps_other_responses_private() -> None:
    mw = CacheHeaders(cache_control="private, max-age=60")
    app = make_app(lambda r: r.middleware(mw).post("/form", ok))
    assert (await fetch(app, "POST", "/form")).header("cache-control") == "private"


async def test_a_second_cache_control_line_is_kept_private_too() -> None:
    async def handler(_request: web.Request) -> web.Response:
        resp = web.text("hi", headers={"Cache-Control": "no-cache"})
        resp = resp.with_cookie(new_cookie("seen", "1"))
        return resp.with_header("Cache-Control", "public, max-age=60", append=True)

    app = make_app(lambda r: r.get("/", handler))
    value = (await fetch(app, "GET", "/")).header("cache-control")
    assert value == "private, no-cache, max-age=60"


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({}, "private"),
        ({"Expires": "Thu, 01 Jan 2099 00:00:00 GMT"}, "private"),
        ({"Cache-Control": 'public, private="X-User", max-age=5'}, "private, max-age=5"),
    ],
)
async def test_other_ways_to_share_a_cookie_are_private(
    headers: dict[str, str], expected: str
) -> None:
    async def handler(_request: web.Request) -> web.Response:
        return web.text("hi", headers=headers).with_cookie(new_cookie("seen", "1"))

    app = make_app(lambda r: r.get("/", handler))
    assert (await fetch(app, "GET", "/")).header("cache-control") == expected


async def test_a_raw_set_cookie_header_is_kept_private_too() -> None:
    async def raw(_request: web.Request) -> web.Response:
        return web.text("hi", headers={"Set-Cookie": "a=1", "Cache-Control": "public"})

    app = make_app(lambda r: r.get("/", raw))
    assert (await fetch(app, "GET", "/")).header("cache-control") == "private"


async def test_cors_and_origins_with_a_default_port() -> None:
    cors = CORSConfig(allowed_origins=("https://spa.test:443",))
    config = Config(app=AppConfig(env="production", url="http://app.test"), cors=cors)
    app = make_app(api=lambda r: r.get("/x", ok), config=config)
    res = await fetch(app, "GET", "/api/x", headers={"origin": "https://spa.test"})
    assert res.header("access-control-allow-origin") == "https://spa.test"


def test_locations_are_percent_encoded_once() -> None:
    assert web.redirect("/tags/日本?q=a b").headers["location"] == (
        "/tags/%E6%97%A5%E6%9C%AC?q=a%20b"
    )
    assert web.redirect("/a%20b?x=1&y=%26#top").headers["location"] == "/a%20b?x=1&y=%26#top"
    assert web.redirect(" /a ").headers["location"] == "/a"
    assert web.created(location="/é").headers["location"] == "/%C3%A9"


def test_redirect_assertions_accept_the_unencoded_path() -> None:
    import httpx2

    from karu.testing._helpers import redirect_location_matches

    url = httpx2.URL("http://app.test/form")
    for actual in ("/tags/%C3%A9", "http://app.test/tags/%C3%A9"):
        assert redirect_location_matches("/tags/é", actual, url)
        assert redirect_location_matches("/tags/%C3%A9", actual, url)
    assert not redirect_location_matches("/tags/é", "http://evil.test/tags/%C3%A9", url)


async def test_a_bare_sse_comment_is_not_a_message() -> None:
    from karu.web.sse import format_sse_item

    assert format_sse_item(web.SSEEvent(comment="ping")) == b": ping\n\n"
    assert format_sse_item(web.SSEEvent(retry=500)) == b"retry: 500\n\n"
    assert format_sse_item(web.SSEEvent(event="tick")) == b"event: tick\ndata: \n\n"
    assert format_sse_item(web.SSEEvent(data="", id="7")) == b"id: 7\ndata: \n\n"
    assert format_sse_item("") == b"data: \n\n"
