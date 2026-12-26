"""Phase 1 Slice B tests: pure ASGI Kernel, custom Router, middleware, and security."""

from __future__ import annotations

import asyncio
import io
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from starlette.datastructures import Headers, MutableHeaders

from karu import web
from karu._internal.clock import FrozenClock
from karu._internal.errors import (
    ExpiredSignatureError,
    InvalidSignatureError,
    PayloadTooLargeError,
    RequestTimeoutError,
    StartupError,
)
from karu._internal.scope import current_unit, snapshot_for_finish
from karu.config import AppConfig, Config, LogConfig, ServerConfig
from karu.cookie import new as new_cookie
from karu.crypt import Encrypter, generate_key
from karu.log import create_logger
from karu.middleware import (
    CacheHeaders,
    ConvertEmptyStrings,
    HandleCORS,
    MiddlewareStack,
    MiddlewareStacks,
    SecurityHeaders,
    SpoofMethods,
    TrimStrings,
    TrustHosts,
    ValidateSignature,
    middleware_func,
)
from karu.routing import Router
from karu.urls import Generator


@dataclass(slots=True)
class FakePost:
    slug: str

    def route_key(self) -> str:
        return self.slug

    def route_key_name(self) -> str:
        return "post"


@dataclass(slots=True)
class FakeComment:
    id: int

    def route_key(self) -> int:
        return self.id

    def route_key_name(self) -> str:
        return "comment"


class FakeApp:
    def __init__(
        self,
        *,
        config: Config | None = None,
        clock: FrozenClock | None = None,
        urls: Generator | None = None,
        logger: Any = None,
        error_reporter: Any = None,
    ) -> None:
        self.config = config if config is not None else Config()
        self.clock = clock
        self.urls = urls
        self.logger = logger
        self.error_reporter = error_reporter
        self.stop_event = asyncio.Event()


def _make_scope(
    method: str = "GET",
    path: str = "/",
    *,
    raw_path: bytes | None = None,
    query_string: bytes = b"",
    headers: list[tuple[bytes, bytes]] | None = None,
    client: tuple[str, int] = ("127.0.0.1", 50000),
    scheme: str = "http",
) -> dict[str, Any]:
    hdrs = list(headers) if headers else []
    if not any(k.lower() == b"host" for k, _ in hdrs):
        hdrs.append((b"host", b"app.test"))
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": scheme,
        "path": path,
        "raw_path": raw_path if raw_path is not None else path.encode("latin-1"),
        "query_string": query_string,
        "headers": hdrs,
        "client": client,
    }


def _make_receive(chunks: list[bytes], *, disconnect_after: bool = False) -> Any:
    queue: list[dict[str, Any]] = []
    if not chunks:
        queue.append({"type": "http.request", "body": b"", "more_body": False})
    else:
        for idx, chunk in enumerate(chunks):
            queue.append(
                {
                    "type": "http.request",
                    "body": chunk,
                    "more_body": idx < len(chunks) - 1,
                }
            )
    if disconnect_after:
        queue.append({"type": "http.disconnect"})
    idx = 0

    async def _receive() -> dict[str, Any]:
        nonlocal idx
        if idx < len(queue):
            msg = queue[idx]
            idx += 1
            return msg
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    return _receive


async def _run_asgi(
    kernel: web.Kernel,
    scope: dict[str, Any],
    *,
    chunks: list[bytes] | None = None,
) -> tuple[int, Headers, bytes, list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []

    async def _send(msg: dict[str, Any]) -> None:
        events.append(msg)

    await kernel(scope, _make_receive(chunks or []), _send)
    start = next(ev for ev in events if ev["type"] == "http.response.start")
    body = b"".join(ev.get("body", b"") for ev in events if ev["type"] == "http.response.body")
    return start["status"], Headers(raw=start["headers"]), body, events


# ---------------------------------------------------------------------------
# Routing, specificity, boot validation, resources & RouteKeyable url_for
# ---------------------------------------------------------------------------


async def test_router_specificity_405_auto_options_and_fallback() -> None:
    router = Router()

    async def static_user(_r: web.Request) -> web.Response:
        return web.text("me")

    async def dynamic_user(request: web.Request) -> web.Response:
        return web.text(f"user:{request.path_value('id')}")

    async def create_user(_r: web.Request) -> web.Response:
        return web.text("created", status=201)

    async def fb(_r: web.Request) -> web.Response:
        return web.text("fallback", status=404)

    router.get("/users/{id}", dynamic_user)
    router.get("/users/me", static_user)
    router.post("/users/me", create_user)
    router.fallback(fb)

    compiled = router.compile()
    kernel = web.Kernel(FakeApp(), compiled, MiddlewareStacks())

    status, _, body, _ = await _run_asgi(kernel, _make_scope("GET", "/users/me"))
    assert status == 200
    assert body == b"me"

    status, _, body, _ = await _run_asgi(kernel, _make_scope("GET", "/users/42"))
    assert status == 200
    assert body == b"user:42"

    # 405 + Allow header
    status, headers, _, _ = await _run_asgi(kernel, _make_scope("DELETE", "/users/me"))
    assert status == 405
    allow = {part.strip() for part in headers["allow"].split(",")}
    assert {"GET", "HEAD", "POST"}.issubset(allow)

    # Auto OPTIONS
    status, headers, _, _ = await _run_asgi(kernel, _make_scope("OPTIONS", "/users/me"))
    assert status == 200
    assert "POST" in headers["allow"]

    # Fallback handles GET and HEAD only; POST returns normal 404
    status, _, body, _ = await _run_asgi(kernel, _make_scope("GET", "/nope"))
    assert status == 404
    assert body == b"fallback"

    status, _, body, _ = await _run_asgi(kernel, _make_scope("POST", "/nope"))
    assert status == 404
    assert body != b"fallback"


def test_router_aggregates_all_boot_errors() -> None:
    router = Router()

    async def ok(_r: web.Request) -> web.Response:
        return web.text("ok")

    router.get("/posts/{id}", ok).name("dup")
    router.get("/posts/{slug}", ok).name("dup")
    router.get("/up", ok)
    router.get("/bad/{unclosed", ok)

    with pytest.raises(StartupError) as exc_info:
        router.compile(health_path="/up")

    assert len(exc_info.value.errors) >= 4
    joined = str(exc_info.value)
    assert "Duplicate route name" in joined
    assert "Conflicting routes" in joined
    assert "health check path" in joined


async def test_nested_resource_singleton_and_route_keyable_url_for() -> None:
    calls: list[str] = []

    async def tag_mw(request: web.Request, nxt: Any) -> web.Response:
        calls.append(f"mw:{request.route_name}")
        return await nxt(request)

    class CommentHandlers:
        async def index(self, request: web.Request) -> web.Response:
            return web.text(f"comments:{request.path_value('post')}")

        async def show(self, request: web.Request) -> web.Response:
            return web.text(f"comment:{request.path_value('post')}:{request.path_value('comment')}")

        async def destroy(self, request: web.Request) -> web.Response:
            return web.text(f"del:{request.path_value('comment')}")

    class MetaHandlers:
        async def show(self, request: web.Request) -> web.Response:
            return web.text(f"meta:{request.path_value('post')}")

    router = Router()
    router.resource(
        "posts.comments",
        CommentHandlers(),
        only=("index", "show", "destroy"),
        middleware={"show": middleware_func(tag_mw)},
    )
    router.singleton("posts.meta", MetaHandlers(), only=("show",))

    compiled = router.compile()
    assert compiled.url_for("posts.comments.show", FakeComment(9), FakePost("hello")) == (
        "/posts/hello/comments/9"
    )
    assert compiled.url_for("posts.meta.show", FakePost("hello")) == "/posts/hello/meta"

    table = compiled.table()
    assert any(entry.name == "posts.comments.destroy" for entry in table)

    kernel = web.Kernel(FakeApp(), compiled, MiddlewareStacks())
    status, _, body, _ = await _run_asgi(kernel, _make_scope("GET", "/posts/hello/comments/9"))
    assert status == 200
    assert body == b"comment:hello:9"
    assert calls == ["mw:posts.comments.show"]

    status, _, body, _ = await _run_asgi(kernel, _make_scope("GET", "/posts/hello/comments"))
    assert status == 200
    assert body == b"comments:hello"
    assert calls == ["mw:posts.comments.show"]


# ---------------------------------------------------------------------------
# BoundedReceive: 413, 408, lossless peek + replay
# ---------------------------------------------------------------------------


async def test_bounded_receive_413_with_and_without_content_length() -> None:
    bounded_cl = web.BoundedReceive(_make_receive([b"abc"]), max_bytes=2, content_length=10)
    with pytest.raises(PayloadTooLargeError):
        bounded_cl.check_content_length()

    bounded_stream = web.BoundedReceive(
        _make_receive([b"1234", b"5678", b"90"]),
        max_bytes=6,
        content_length=None,
    )
    with pytest.raises(PayloadTooLargeError):
        async for _chunk in bounded_stream.iter_chunks():
            pass


async def test_bounded_receive_408_slowloris_timeout() -> None:
    async def slow_receive() -> dict[str, Any]:
        await asyncio.sleep(5)
        return {"type": "http.request", "body": b"x", "more_body": False}

    bounded = web.BoundedReceive(slow_receive, max_bytes=1024, body_timeout=0.03)
    with pytest.raises(RequestTimeoutError):
        await bounded.read_all()


async def test_bounded_receive_peek_and_lossless_replay_over_64k() -> None:
    payload = b"A" * 70000 + b"TAIL"
    chunks = [payload[i : i + 16384] for i in range(0, len(payload), 16384)]
    bounded = web.BoundedReceive(_make_receive(chunks), max_bytes=100000, body_timeout=5.0)

    head = await bounded.peek(65536)
    assert len(head) == 65536
    assert head == payload[:65536]

    replayed = bytearray()
    async for chunk in bounded.iter_chunks():
        replayed.extend(chunk)
    assert bytes(replayed) == payload


# ---------------------------------------------------------------------------
# SpoofMethods
# ---------------------------------------------------------------------------


async def test_spoof_methods_header_form_multipart_query_and_safety() -> None:
    router = Router()

    async def echo(request: web.Request) -> web.Response:
        if request.headers.get("content-type", "").startswith(
            ("application/x-www-form", "multipart/")
        ):
            form = await request.form()
            name = form.get("name", "")
            return web.text(f"{request.method}:{name}")
        return web.text(request.method)

    router.put("/items", echo)
    router.patch("/items", echo)
    router.delete("/items", echo)
    router.post("/items", echo)
    router.get("/items", echo)

    stacks = MiddlewareStacks(global_=MiddlewareStack([SpoofMethods()]))
    kernel = web.Kernel(FakeApp(), router.compile(), stacks)

    # Header override
    status, _, body, _ = await _run_asgi(
        kernel,
        _make_scope("POST", "/items", headers=[(b"x-http-method-override", b"DELETE")]),
    )
    assert status == 200
    assert body == b"DELETE"

    # Urlencoded form override + lossless body replay
    form_body = b"_method=PATCH&name=Alice"
    status, _, body, _ = await _run_asgi(
        kernel,
        _make_scope(
            "POST",
            "/items",
            headers=[(b"content-type", b"application/x-www-form-urlencoded")],
        ),
        chunks=[form_body],
    )
    assert status == 200
    assert body == b"PATCH:Alice"

    # Multipart form override + lossless body replay
    boundary = "karuboundary"
    mp_body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="_method"\r\n\r\n'
        "PUT\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="name"\r\n\r\n'
        "Bob\r\n"
        f"--{boundary}--\r\n"
    ).encode()
    status, _, body, _ = await _run_asgi(
        kernel,
        _make_scope(
            "POST",
            "/items",
            headers=[(b"content-type", f"multipart/form-data; boundary={boundary}".encode())],
        ),
        chunks=[mp_body],
    )
    assert status == 200
    assert body == b"PUT:Bob"

    # Query fallback
    status, _, body, _ = await _run_asgi(
        kernel,
        _make_scope("POST", "/items", query_string=b"_method=DELETE"),
    )
    assert status == 200
    assert body == b"DELETE"

    # Invalid spoof target (TRACE) ignored -> stays POST
    status, _, body, _ = await _run_asgi(
        kernel,
        _make_scope("POST", "/items", headers=[(b"x-http-method-override", b"TRACE")]),
    )
    assert status == 200
    assert body == b"POST"

    # Non-POST ignores override -> stays GET
    status, _, body, _ = await _run_asgi(
        kernel,
        _make_scope("GET", "/items", headers=[(b"x-http-method-override", b"DELETE")]),
    )
    assert status == 200
    assert body == b"GET"


# ---------------------------------------------------------------------------
# HandleCORS, TrustHosts, SecurityHeaders, CacheHeaders
# ---------------------------------------------------------------------------


def test_cors_validate_fails_fast_on_insecure_credentials() -> None:
    with pytest.raises(ValueError, match="wildcard"):
        HandleCORS(allow_credentials=True, allowed_origins=("*",)).validate()

    with pytest.raises(ValueError, match="requires explicit"):
        HandleCORS(allow_credentials=True).validate()

    HandleCORS(allow_credentials=True, allowed_origins=("https://app.example.com",)).validate()


async def test_cors_preflight_no_reflection_and_vary_origin() -> None:
    router = Router()

    async def ping(_r: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    router.get("/api/ping", ping)
    cors = HandleCORS(
        paths=("api/*",),
        allowed_origins=("https://good.test",),
        allowed_methods=("GET", "POST"),
        allowed_headers=("Content-Type", "Authorization"),
        allow_credentials=True,
        max_age=600,
    )
    cors.validate()
    kernel = web.Kernel(
        FakeApp(), router.compile(), MiddlewareStacks(global_=MiddlewareStack([cors]))
    )

    # Allowed preflight
    status, headers, _, _ = await _run_asgi(
        kernel,
        _make_scope(
            "OPTIONS",
            "/api/ping",
            headers=[
                (b"origin", b"https://good.test"),
                (b"access-control-request-method", b"GET"),
            ],
        ),
    )
    assert status == 204
    assert headers["access-control-allow-origin"] == "https://good.test"
    assert headers["access-control-allow-credentials"] == "true"
    assert "Origin" in headers["vary"]

    # Disallowed preflight -> 403, NO reflection
    status, headers, _, _ = await _run_asgi(
        kernel,
        _make_scope(
            "OPTIONS",
            "/api/ping",
            headers=[
                (b"origin", b"https://evil.test"),
                (b"access-control-request-method", b"GET"),
            ],
        ),
    )
    assert status == 403
    assert "access-control-allow-origin" not in headers
    assert "Origin" in headers["vary"]

    # Actual request from disallowed origin -> no ACAO reflection, Vary: Origin set
    status, headers, _, _ = await _run_asgi(
        kernel,
        _make_scope("GET", "/api/ping", headers=[(b"origin", b"https://evil.test")]),
    )
    assert status == 200
    assert "access-control-allow-origin" not in headers
    assert "Origin" in headers["vary"]


async def test_trust_hosts_security_headers_and_cache_headers() -> None:
    router = Router()

    async def page(_r: web.Request) -> web.Response:
        return web.text("hello", headers={"X-Frame-Options": "DENY"})

    router.get("/page", page)
    compiled = router.compile()

    stacks_prod = MiddlewareStacks(
        global_=MiddlewareStack(
            [
                SecurityHeaders(),
                TrustHosts(app_url="https://example.com", env="production"),
                CacheHeaders(cache_control="public, max-age=60", etag=True),
            ]
        )
    )
    log = Mock()
    kernel_prod = web.Kernel(
        FakeApp(logger=log),
        compiled,
        stacks_prod,
    )

    # Untrusted host rejected with 400
    status, _, _, _ = await _run_asgi(
        kernel_prod, _make_scope("GET", "/page", headers=[(b"host", b"evil.com")])
    )
    assert status == 400
    assert log.warning.call_args.args == ("http.untrusted_host",)

    # Subdomain allowed; pre-existing X-Frame-Options preserved; ETag generated
    status, headers, body, _ = await _run_asgi(
        kernel_prod, _make_scope("GET", "/page", headers=[(b"host", b"www.example.com")])
    )
    assert status == 200
    assert body == b"hello"
    assert headers["x-frame-options"] == "DENY"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["cache-control"] == "public, max-age=60"
    etag = headers["etag"]
    assert etag

    # Matching If-None-Match -> 304 Not Modified
    status, headers, body, _ = await _run_asgi(
        kernel_prod,
        _make_scope(
            "GET",
            "/page",
            headers=[(b"host", b"example.com"), (b"if-none-match", etag.encode())],
        ),
    )
    assert status == 304
    assert body == b""
    assert headers["etag"] == etag

    # TrustHosts skipped in local & testing
    for env in ("local", "testing"):
        stacks_dev = MiddlewareStacks(
            global_=MiddlewareStack([TrustHosts(app_url="https://example.com", env=env)])
        )
        kernel_dev = web.Kernel(FakeApp(), compiled, stacks_dev)
        status, _, _, _ = await _run_asgi(
            kernel_dev, _make_scope("GET", "/page", headers=[(b"host", b"anything.invalid")])
        )
        assert status == 200


# ---------------------------------------------------------------------------
# TrimStrings & ConvertEmptyStrings
# ---------------------------------------------------------------------------


async def test_trim_and_convert_empty_strings_lazy_json_form_query() -> None:
    router = Router()

    async def inspect_json(request: web.Request) -> web.Response:
        return web.json_response(await request.json())

    async def inspect_all(request: web.Request) -> web.Response:
        return web.json_response(await request.all_input())

    router.post("/json", inspect_json)
    router.post("/all", inspect_all)

    stacks = MiddlewareStacks(
        global_=MiddlewareStack(
            [
                TrimStrings(except_=("raw.*", "keep_ws")),
                ConvertEmptyStrings(except_=("raw.*",)),
            ]
        )
    )
    kernel = web.Kernel(FakeApp(), router.compile(), stacks)

    payload = (
        b'{"name":"  Alice  ","empty":"   ","password":"  secret  ",'
        b'"profile":{"current_password":"  old  ","bio":"  hi  "},'
        b'"items":[{"sku":"  A1  ","password_confirmation":"  pw  "}],'
        b'"raw":{"note":"  keep  ","blank":""},"keep_ws":"  ok  "}'
    )
    status, _, body, _ = await _run_asgi(
        kernel,
        _make_scope("POST", "/json", headers=[(b"content-type", b"application/json")]),
        chunks=[payload],
    )
    assert status == 200
    import json as std_json

    data = std_json.loads(body)
    assert data["name"] == "Alice"
    assert data["empty"] is None
    assert data["password"] == "  secret  "
    assert data["profile"]["current_password"] == "  old  "
    assert data["profile"]["bio"] == "hi"
    assert data["items"][0]["sku"] == "A1"
    assert data["items"][0]["password_confirmation"] == "  pw  "
    assert data["raw"]["note"] == "  keep  "
    assert data["raw"]["blank"] == ""
    assert data["keep_ws"] == "  ok  "

    # Query + urlencoded form input
    status, _, body, _ = await _run_asgi(
        kernel,
        _make_scope(
            "POST",
            "/all",
            query_string=b"q=%20search%20&blank=",
            headers=[(b"content-type", b"application/x-www-form-urlencoded")],
        ),
        chunks=[b"title=%20Hello%20&password=%20pw%20"],
    )
    assert status == 200
    form_data = std_json.loads(body)
    assert form_data["q"] == "search"
    assert form_data["blank"] is None
    assert form_data["title"] == "Hello"
    assert form_data["password"] == " pw "


# ---------------------------------------------------------------------------
# ValidateSignature
# ---------------------------------------------------------------------------


async def test_validate_signature_middleware() -> None:
    clock = FrozenClock(datetime(2026, 6, 1, 12, 0, tzinfo=UTC))
    enc = Encrypter(generate_key())
    gen = Generator("https://app.test", encrypter=enc, clock=clock)

    router = Router()

    async def verified(_r: web.Request) -> web.Response:
        return web.text("ok")

    router.get("/verify", verified).middleware(ValidateSignature(ignore=("utm_source",)))
    kernel = web.Kernel(FakeApp(clock=clock, urls=gen), router.compile(), MiddlewareStacks())

    signed = gen.temporary_signed_url("/verify", timedelta(minutes=5), query={"id": "7"})
    _, query = signed.split("?", 1)

    # Valid
    status, _, body, _ = await _run_asgi(
        kernel, _make_scope("GET", "/verify", query_string=query.encode())
    )
    assert status == 200
    assert body == b"ok"

    # Ignored param allowed
    status, _, _, _ = await _run_asgi(
        kernel, _make_scope("GET", "/verify", query_string=(query + "&utm_source=email").encode())
    )
    assert status == 200

    # Tampered query -> 403
    status, _, _, _ = await _run_asgi(
        kernel, _make_scope("GET", "/verify", query_string=query.replace("id=7", "id=8").encode())
    )
    assert status == 403

    # Duplicate signature -> 403
    status, _, _, _ = await _run_asgi(
        kernel, _make_scope("GET", "/verify", query_string=(query + "&signature=abc").encode())
    )
    assert status == 403

    # Expired -> 403
    clock.travel(timedelta(minutes=10))
    status, _, _, _ = await _run_asgi(
        kernel, _make_scope("GET", "/verify", query_string=query.encode())
    )
    assert status == 403

    # Sanity check direct exception classes remain exported
    assert issubclass(ExpiredSignatureError, InvalidSignatureError.__mro__[1])


# ---------------------------------------------------------------------------
# Redirect safety & Proxies
# ---------------------------------------------------------------------------


def test_is_safe_redirect_and_back() -> None:
    assert web.is_safe_redirect("/dashboard") is True
    assert web.is_safe_redirect("/posts?page=2#top") is True
    assert web.is_safe_redirect("https://app.test/home", allowed_host="app.test") is True
    assert web.is_safe_redirect("https://app.test/home", allowed_host=None) is False
    assert web.is_safe_redirect("https://evil.com/home", allowed_host="app.test") is False
    assert web.is_safe_redirect("https://app.test@evil.com/", allowed_host="app.test") is False
    assert web.is_safe_redirect("//evil.com") is False
    assert web.is_safe_redirect("\\\\evil.com") is False
    assert web.is_safe_redirect("/\\evil.com") is False
    assert web.is_safe_redirect("/foo\r\nSet-Cookie: a=1") is False
    assert web.is_safe_redirect("javascript:alert(1)") is False
    assert web.is_safe_redirect("") is False

    scope = _make_scope("GET", "/login", headers=[(b"referer", b"https://evil.com/phish")])
    req = web.Request(
        scope,
        web.BoundedReceive(_make_receive([]), max_bytes=1024),
        headers=Headers(raw=scope["headers"]),
        ip="1.2.3.4",
        is_secure=True,
        host="app.test",
    )
    resp = web.back(req, fallback="/home")
    assert resp.status == 302
    assert resp.headers["location"] == "/home"

    resp_303_fallback = web.back(req, fallback="/home", status=303)
    assert resp_303_fallback.status == 303
    assert resp_303_fallback.headers["location"] == "/home"

    ref_scope = _make_scope("POST", "/items", headers=[(b"referer", b"https://app.test/items/1")])
    ref_req = web.Request(
        ref_scope,
        web.BoundedReceive(_make_receive([]), max_bytes=1024),
        headers=Headers(raw=ref_scope["headers"]),
        ip="1.2.3.4",
        is_secure=True,
        host="app.test",
    )
    resp_303_ref = web.back(ref_req, fallback="/home", status=303)
    assert resp_303_ref.status == 303
    assert resp_303_ref.headers["location"] == "https://app.test/items/1"

    class _FakeSession:
        def previous_url(self) -> str:
            return "/prev-page"

    sess_scope = _make_scope("POST", "/items")
    sess_req = web.Request(
        sess_scope,
        web.BoundedReceive(_make_receive([]), max_bytes=1024),
        headers=Headers(raw=[]),
        ip="1.2.3.4",
        is_secure=True,
        host="app.test",
    )
    sess_req._session = _FakeSession()
    resp_303_sess = web.back(sess_req, fallback="/home", status=303)
    assert resp_303_sess.status == 303
    assert resp_303_sess.headers["location"] == "/prev-page"


def test_proxies_untrusted_wildcard_spoofed_host_and_ipv6_network() -> None:
    # Untrusted peer strips all forwarded headers
    strict = web.parse_proxies("10.0.0.1")
    hdrs = MutableHeaders(
        headers={
            "host": "app.test",
            "x-forwarded-for": "203.0.113.5",
            "x-forwarded-proto": "https",
            "x-forwarded-host": "evil.test",
            "forwarded": "for=203.0.113.5;proto=https",
        }
    )
    ip, secure, host = strict.apply("198.51.100.1", "http", hdrs)
    assert (ip, secure, host) == ("198.51.100.1", False, "app.test")
    assert "x-forwarded-for" not in hdrs
    assert "x-forwarded-proto" not in hdrs
    assert "forwarded" not in hdrs

    # TRUSTED_PROXIES="*" trusts immediate peer ONLY (ignores spoofed leftmost XFF)
    wild = web.parse_proxies("*")
    hdrs2 = MutableHeaders(
        headers={
            "host": "example.com:@evil.com",
            "x-forwarded-for": "1.1.1.1, 203.0.113.9, 10.0.0.2",
            "x-forwarded-proto": "https",
        }
    )
    ip, secure, host = wild.apply("10.0.0.2", "http", hdrs2)
    assert ip == "203.0.113.9"
    assert secure is True
    assert host == "localhost"

    # IPv6 /64 prefix & IPv4 exact / mapped IPv4
    assert web.ip_network("203.0.113.5") == "203.0.113.5"
    assert web.ip_network("2001:db8:abcd:0012:1234:5678:9abc:def0") == "2001:db8:abcd:12::/64"
    assert web.ip_network("::ffff:192.0.2.10") == "192.0.2.10"


# ---------------------------------------------------------------------------
# Streaming SSE, disconnect cancellation, on_finish/after_response, HEAD, File, Debug HTML
# ---------------------------------------------------------------------------


async def test_sse_disconnect_on_finish_after_stream_and_after_response() -> None:
    events_log: list[str] = []
    stream_cancelled = asyncio.Event()

    async def sse_handler(_r: web.Request) -> web.Response:
        unit = current_unit()
        if unit is not None and unit.finisher is not None:
            unit.finisher.register(lambda: events_log.append("on_finish"), snapshot_for_finish())
        _r.after_response(lambda: events_log.append("after_response"))

        async def gen() -> Any:
            try:
                yield web.SSEEvent(data={"n": 1}, event="tick", id="1")
                events_log.append("yielded_1")
                await asyncio.sleep(5)
                yield web.SSEEvent(data={"n": 2}, event="tick", id="2")
            except asyncio.CancelledError:
                stream_cancelled.set()
                raise

        return web.event_stream(gen())

    router = Router()
    router.get("/events", sse_handler)
    kernel = web.Kernel(FakeApp(), router.compile(), MiddlewareStacks())

    first_chunk_sent = asyncio.Event()
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        await first_chunk_sent.wait()
        return {"type": "http.disconnect"}

    async def send(msg: dict[str, Any]) -> None:
        sent.append(msg)
        if msg["type"] == "http.response.start":
            # on_finish MUST NOT have run before headers on a streamed response
            assert "on_finish" not in events_log
        elif msg["type"] == "http.response.body" and msg.get("body"):
            events_log.append("sent_chunk")
            first_chunk_sent.set()

    await asyncio.wait_for(kernel(_make_scope("GET", "/events"), receive, send), timeout=2.0)

    assert stream_cancelled.is_set()
    start = sent[0]
    assert start["status"] == 200
    hdrs = Headers(raw=start["headers"])
    assert hdrs["content-type"].startswith("text/event-stream")
    assert hdrs["cache-control"] == "no-cache"
    assert hdrs["x-accel-buffering"] == "no"
    body_bytes = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    assert b"id: 1\nevent: tick\ndata: " in body_bytes
    # on_finish ran after stream chunks, followed by after_response
    assert events_log.index("sent_chunk") < events_log.index("on_finish")
    assert events_log.index("on_finish") < events_log.index("after_response")


async def test_buffered_order_head_health_file_and_debug_scrub(tmp_path: Path) -> None:
    order: list[str] = []
    sample_file = tmp_path / "hello.txt"
    sample_file.write_text("file-content", encoding="utf-8")

    router = Router()

    async def buffered(request: web.Request) -> web.Response:
        unit = current_unit()
        if unit is not None and unit.finisher is not None:
            unit.finisher.register(lambda: order.append("on_finish"), snapshot_for_finish())
        request.after_response(lambda: order.append("after_response"))
        return web.text("hello-world")

    async def dl(_r: web.Request) -> web.Response:
        return (
            web.file(sample_file, media_type="text/plain")
            .with_header("X-Content-Type-Options", "nosniff")
            .with_cookie(new_cookie("a", "1", secure=False))
            .with_cookie(new_cookie("b", "2", secure=False))
        )

    async def boom(_r: web.Request) -> web.Response:
        raise RuntimeError("boom <script>alert(1)</script> Bearer secret-token-xyz")

    router.get("/buf", buffered)
    router.get("/dl", dl)
    router.get("/boom", boom)

    log_buf = io.StringIO()
    cfg = Config(app=AppConfig(env="local", debug=True), log=LogConfig(level="INFO"))
    app = FakeApp(config=cfg, logger=create_logger(cfg.log, env="local", stream=log_buf))
    global_hit = False

    async def spy_mw(request: web.Request, nxt: Any) -> web.Response:
        nonlocal global_hit
        global_hit = True
        return await nxt(request)

    stacks = MiddlewareStacks(global_=MiddlewareStack([middleware_func(spy_mw)]))
    kernel = web.Kernel(app, router.compile(), stacks)

    # Health shortcut skips global middleware
    status, _, body, _ = await _run_asgi(kernel, _make_scope("GET", "/up"))
    assert status == 200 and body == b"ok" and global_hit is False

    # Buffered: on_finish BEFORE headers, after_response AFTER more_body=False
    sent_order: list[str] = []

    async def send(msg: dict[str, Any]) -> None:
        if msg["type"] == "http.response.start":
            sent_order.append("start")
            assert order == ["on_finish"]
        elif msg["type"] == "http.response.body" and not msg.get("more_body", False):
            sent_order.append("end")
            assert "after_response" not in order

    await kernel(_make_scope("GET", "/buf"), _make_receive([]), send)
    assert order == ["on_finish", "after_response"]
    assert sent_order == ["start", "end"]
    assert "http.request" in log_buf.getvalue()

    # HEAD preserves Content-Length while stripping body
    status, headers, body, _ = await _run_asgi(kernel, _make_scope("HEAD", "/buf"))
    assert status == 200
    assert body == b""
    assert headers["content-length"] == str(len(b"hello-world"))

    # FileResponse preserves Karu headers & multiple Set-Cookie headers
    status, headers, body, _ = await _run_asgi(kernel, _make_scope("GET", "/dl"))
    assert status == 200
    assert body == b"file-content"
    assert headers["x-content-type-options"] == "nosniff"
    assert len(headers.getlist("set-cookie")) == 2

    # Debug HTML escapes XSS and scrubs Authorization & Cookie
    status, _, body, _ = await _run_asgi(
        kernel,
        _make_scope(
            "GET",
            "/boom",
            headers=[
                (b"authorization", b"Bearer secret-token-xyz"),
                (b"cookie", b"sid=super-secret-cookie"),
            ],
        ),
    )
    html_text = body.decode("utf-8")
    assert status == 500
    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text
    assert "secret-token-xyz" not in html_text
    assert "super-secret-cookie" not in html_text
    assert "[REDACTED]" in html_text


async def test_kernel_lifespan_and_server_config_max_body() -> None:
    events: list[str] = []

    async def startup() -> None:
        events.append("up")

    async def shutdown() -> None:
        events.append("down")

    cfg = Config(server=ServerConfig(max_body_bytes=5))
    router = Router()

    async def echo(request: web.Request) -> web.Response:
        return web.text((await request.body()).decode())

    router.post("/echo", echo)
    kernel = web.Kernel(
        FakeApp(config=cfg),
        router.compile(),
        MiddlewareStacks(),
        lifespan_startup=startup,
        lifespan_shutdown=shutdown,
    )

    msgs = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return msgs.pop(0)

    async def send(msg: dict[str, Any]) -> None:
        sent.append(msg)

    await kernel({"type": "lifespan"}, receive, send)
    assert events == ["up", "down"]
    assert [m["type"] for m in sent] == ["lifespan.startup.complete", "lifespan.shutdown.complete"]

    status, _, _, _ = await _run_asgi(kernel, _make_scope("POST", "/echo"), chunks=[b"123456"])
    assert status == 413


async def test_global_middleware_replacing_request_preserves_error_handling() -> None:
    router = Router()

    async def boom(request: web.Request) -> web.Response:
        del request
        web.abort(403, "forbidden")

    router.get("/boom", boom)

    class ReplaceRequest:
        async def handle(self, request: web.Request, next: Any) -> web.Response:
            replacement = web.Request(
                request.scope,
                request._receive,
                headers=request.headers,
                ip=request.ip,
                is_secure=request.is_secure,
                host=request.host,
                app=request.app,
                path=request.path,
                request_id=request.request_id,
            )
            return await next(replacement)

    class InnerBoom:
        async def handle(self, request: web.Request, next: Any) -> web.Response:
            if request.path == "/inner-boom":
                web.abort(422, "bad")
            return await next(request)

    stacks = MiddlewareStacks(global_=MiddlewareStack([ReplaceRequest(), InnerBoom()]))
    kernel = web.Kernel(FakeApp(), router.compile(), stacks)

    status, _, _, _ = await _run_asgi(kernel, _make_scope("GET", "/boom"))
    assert status == 403
    status, _, _, _ = await _run_asgi(kernel, _make_scope("GET", "/missing"))
    assert status == 404
    status, _, _, _ = await _run_asgi(kernel, _make_scope("GET", "/inner-boom"))
    assert status == 422
