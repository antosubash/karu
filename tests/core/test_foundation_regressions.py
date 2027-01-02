"""Regression tests locking in all Phase 1 Codex review fixes (H1-H5, M1-M10, L1-L2)."""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import MutableMapping
from dataclasses import dataclass
from typing import Any

import pytest
from click.testing import CliRunner
from starlette.datastructures import Headers

from karu import App, Options, Routes, web
from karu._internal.errors import (
    BadRequestError,
    ClientDisconnectedError,
    PayloadTooLargeError,
    ScopeError,
    ShutdownError,
    StartupError,
)
from karu._internal.json import encode_json
from karu._internal.routepattern import parse_pattern
from karu._internal.scope import (
    Finisher,
    bind_tx,
    current_tx,
    current_unit,
    enter_unit,
    get_hidden_log_attrs,
    get_log_attrs,
    set_hidden_log_attrs,
    set_log_attrs,
    snapshot_for_finish,
)
from karu.background import BackgroundGroup
from karu.cli import main as cli_main
from karu.config.env import read_testing_env
from karu.config.models import AppConfig, Config, CORSConfig, ServerConfig
from karu.console.runner import Console
from karu.log.scrubber import scrub_value
from karu.middleware import HandleCORS
from karu.routing import Router
from karu.testing import call_asgi
from karu.urls import Generator
from karu.web.body import BoundedReceive
from karu.web.form import parse_form_data
from karu.web.send import send_stream


def _make_receive(messages: list[dict[str, Any]]):
    queue = list(messages)

    async def receive() -> dict[str, Any]:
        if queue:
            return queue.pop(0)
        return {"type": "http.request", "body": b"", "more_body": False}

    return receive


# ---------------------------------------------------------------------------
# H1: BoundedReceive.set_limit validates declared and consumed bytes
# ---------------------------------------------------------------------------


async def test_bounded_receive_set_limit_rejects_declared_and_consumed() -> None:
    declared = web.BoundedReceive(_make_receive([]), max_bytes=100, content_length=20)
    with pytest.raises(PayloadTooLargeError):
        declared.set_limit(10)

    peeked = web.BoundedReceive(
        _make_receive([{"type": "http.request", "body": b"12345678", "more_body": True}]),
        max_bytes=100,
    )
    assert await peeked.peek(8) == b"12345678"
    with pytest.raises(PayloadTooLargeError):
        peeked.set_limit(5)

    cached = web.BoundedReceive(
        _make_receive([{"type": "http.request", "body": b"abcdefgh", "more_body": False}]),
        max_bytes=100,
    )
    assert await cached.read_all() == b"abcdefgh"
    with pytest.raises(PayloadTooLargeError):
        cached.set_limit(5)

    async def peek_mw(request: web.Request, next_: Any) -> web.Response:
        await request.peek_body(8)
        return await next_(request)

    def api(router: Router) -> None:
        async def upload(_r: web.Request) -> web.Response:
            return web.text("should not run")

        router.post("/upload", upload).limits(web.Limits(body=5))

    app = App(
        Options(
            env=read_testing_env(),
            config=Config(app=AppConfig(env="testing", url="https://app.test")),
            middleware=lambda stacks: stacks.global_.append(peek_mw),
            routes=Routes(api=api),
        )
    )
    res = await call_asgi(app, "POST", "/api/upload", body_chunks=(b"12345678",))
    assert res.status == 413


# ---------------------------------------------------------------------------
# H2: BackgroundGroup rejects cross-App scopes and creates own UnitScope
# ---------------------------------------------------------------------------


async def test_background_cross_app_scope_rejected_and_standalone_uses_own_app() -> None:
    app_a = App(Options(env=read_testing_env()))
    app_b = App(Options(env=read_testing_env()))

    async with app_a.scope():
        with pytest.raises(ScopeError, match="another App"):
            app_b.background(lambda: None)

    seen_apps: list[Any] = []

    async def record_app() -> None:
        unit = current_unit()
        seen_apps.append(unit.app if unit is not None else None)

    assert current_unit() is None
    app_b.background(record_app)
    assert await app_b.wait_background(timeout=1.0)
    assert seen_apps == [app_b]


# ---------------------------------------------------------------------------
# H3 + M4: Streaming runs in one producer task preserving ContextVars
# ---------------------------------------------------------------------------


async def test_streaming_single_producer_preserves_contextvars_and_cleans_up() -> None:
    marker: contextvars.ContextVar[str] = contextvars.ContextVar("stream_marker", default="unset")
    events: list[str] = []
    producer_tasks: list[asyncio.Task[Any] | None] = []
    closed_event = asyncio.Event()

    async def stream_gen():
        producer_tasks.append(asyncio.current_task())
        tok = marker.set("active")
        try:
            events.append("yield-1")
            yield b"chunk-1"
            await asyncio.sleep(10)
            yield b"chunk-2"
        finally:
            producer_tasks.append(asyncio.current_task())
            marker.reset(tok)
            events.append("closed")
            closed_event.set()

    sent: list[dict[str, Any]] = []

    async def send(msg: MutableMapping[str, Any]) -> None:
        sent.append(dict(msg))
        if msg.get("type") == "http.response.body" and msg.get("body") == b"chunk-1":
            bounded.disconnected.set()

    async def receive() -> dict[str, Any]:
        await bounded.disconnected.wait()
        return {"type": "http.disconnect"}

    bounded = BoundedReceive(receive, max_bytes=1024)
    resp = web.stream(stream_gen())
    status = await send_stream(
        send,
        bounded,
        resp,
        head_request=False,
    )
    assert status == 200
    assert closed_event.is_set()
    assert events == ["yield-1", "closed"]
    assert producer_tasks[0] is not None
    assert producer_tasks[0] is producer_tasks[1]
    assert marker.get() == "unset"

    # Also verify parent task cancellation still runs aclose() in the producer task.
    parent_closed = asyncio.Event()
    parent_tasks: list[asyncio.Task[Any] | None] = []
    started = asyncio.Event()

    async def cancel_gen():
        parent_tasks.append(asyncio.current_task())
        tok = marker.set("parent-cancel")
        try:
            started.set()
            yield b"first"
            await asyncio.sleep(10)
        finally:
            parent_tasks.append(asyncio.current_task())
            marker.reset(tok)
            parent_closed.set()

    async def noop_send(_msg: dict[str, Any]) -> None:
        return None

    async def wait_receive() -> dict[str, Any]:
        await asyncio.sleep(10)
        return {"type": "http.disconnect"}

    outer = asyncio.create_task(
        send_stream(
            noop_send,
            BoundedReceive(wait_receive, max_bytes=1024),
            web.stream(cancel_gen()),
            head_request=False,
        )
    )
    await started.wait()
    await asyncio.sleep(0.01)
    outer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await outer
    assert parent_closed.is_set()
    assert parent_tasks[0] is not None
    assert parent_tasks[0] is parent_tasks[1]

    # Also verify exceptions from the generator propagate to the caller.
    async def boom_gen():
        yield b"ok"
        raise ValueError("stream failed")

    with pytest.raises(ValueError, match="stream failed"):
        await send_stream(
            noop_send,
            BoundedReceive(wait_receive, max_bytes=1024),
            web.stream(boom_gen()),
            head_request=False,
        )


# ---------------------------------------------------------------------------
# H4: enter_unit always resets ContextVars and Finisher preserves callbacks
# ---------------------------------------------------------------------------


async def test_enter_unit_resets_contextvars_and_finisher_preserves_remaining() -> None:
    ran: list[str] = []
    finisher = Finisher()
    ctx = snapshot_for_finish()

    async def cancel_first() -> None:
        ran.append("first")
        raise asyncio.CancelledError

    finisher.register_for("k1", cancel_first, ctx)
    finisher.register(lambda: ran.append("second"), ctx)
    finisher.register_for("k3", lambda: ran.append("third-old"), ctx)

    with pytest.raises(asyncio.CancelledError):
        await finisher.close()

    assert ran == ["first"]
    assert finisher.is_closed is False
    # Shifted index for "k3" must still update cleanly.
    finisher.register_for("k3", lambda: ran.append("third-new"), ctx)
    await finisher.close()
    assert ran == ["first", "second", "third-new"]
    assert finisher.is_closed is True

    # enter_unit resets all ContextVars even when finisher.close() is cancelled.
    app = App(Options(env=read_testing_env()))

    class _DummyTx:
        def after_commit(self, fn: Any) -> None:
            fn()

    with pytest.raises(asyncio.CancelledError):
        async with enter_unit(app) as unit:
            bind_tx(_DummyTx())
            set_log_attrs((("k", "v"),))
            set_hidden_log_attrs((("h", "s"),))
            assert unit.finisher is not None
            unit.finisher.register(cancel_first, snapshot_for_finish())

    assert current_unit() is None
    assert current_tx() is None
    assert get_log_attrs() == ()
    assert get_hidden_log_attrs() == ()


# ---------------------------------------------------------------------------
# H5: Scrubber fails closed at _MAX_DEPTH
# ---------------------------------------------------------------------------


def test_scrubber_fails_closed_at_max_depth() -> None:
    node: dict[str, Any] = {"password": "top-secret-password"}
    for idx in range(20):
        node = {f"level_{idx}": node}
    scrubbed = scrub_value(node)
    rendered = repr(scrubbed)
    assert "[REDACTED:MAX_DEPTH]" in rendered
    assert "top-secret-password" not in rendered


# ---------------------------------------------------------------------------
# M1: Route-level HandleCORS validation aggregated into StartupError
# ---------------------------------------------------------------------------


def test_route_handle_cors_validated_at_boot() -> None:
    def api(router: Router) -> None:
        async def handler(_r: web.Request) -> web.Response:
            return web.text("ok")

        router.get("/a", handler).middleware(
            HandleCORS(allow_credentials=True, allowed_origins=("*",))
        )
        router.get("/b", handler).middleware(
            HandleCORS(allow_credentials=True, allowed_origins=(), allowed_origin_patterns=())
        )
        router.get("/c", handler).middleware(HandleCORS(allowed_origin_patterns=("[invalid",)))

    with pytest.raises(StartupError) as exc_info:
        App(Options(env=read_testing_env(), routes=Routes(api=api)))
    assert len(exc_info.value.errors) == 3
    assert all(isinstance(err, ValueError) for err in exc_info.value.errors)


# ---------------------------------------------------------------------------
# M2: Error responses get CORS & SecurityHeaders (and outer safety net too)
# ---------------------------------------------------------------------------


async def test_error_responses_receive_cors_and_security_headers() -> None:
    def api(router: Router) -> None:
        async def ok(_r: web.Request) -> web.Response:
            return web.json_response({"ok": True})

        async def boom(_r: web.Request) -> web.Response:
            raise RuntimeError("boom")

        router.get("/only-get", ok)
        router.get("/boom", boom)
        router.post("/upload", ok)

    cfg = Config(
        app=AppConfig(env="production", url="https://app.test"),
        server=ServerConfig(max_body_bytes=16),
        cors=CORSConfig(allowed_origins=("https://allowed.test",)),
    )
    app = App(Options(env=read_testing_env(), config=cfg, routes=Routes(api=api)))
    headers = {"host": "app.test", "origin": "https://allowed.test"}

    for method, path, expected in (
        ("GET", "/api/missing", 404),
        ("POST", "/api/only-get", 405),
        ("GET", "/api/boom", 500),
    ):
        res = await call_asgi(app, method, path, headers=headers)
        assert res.status == expected
        assert res.header("x-frame-options") == "SAMEORIGIN"
        assert res.header("x-content-type-options") == "nosniff"
        assert res.header("access-control-allow-origin") == "https://allowed.test"
        assert "Origin" in (res.header("vary") or "")

    # Outer safety net: TrustHosts (400) and BoundedReceive (413) still carry SecurityHeaders.
    bad_host = await call_asgi(app, "GET", "/api/only-get", headers={"host": "evil.test"})
    assert bad_host.status == 400
    assert bad_host.header("x-frame-options") == "SAMEORIGIN"
    assert bad_host.header("x-content-type-options") == "nosniff"

    too_big = await call_asgi(
        app,
        "POST",
        "/api/upload",
        headers={**headers, "content-length": "999"},
    )
    assert too_big.status == 413
    assert too_big.header("access-control-allow-origin") == "https://allowed.test"
    assert too_big.header("x-frame-options") == "SAMEORIGIN"
    assert too_big.header("x-content-type-options") == "nosniff"


# ---------------------------------------------------------------------------
# M3: Client disconnect mid-body raises ClientDisconnectedError -> 499
# ---------------------------------------------------------------------------


async def test_client_disconnect_mid_body_records_499_without_reporting() -> None:
    bounded = web.BoundedReceive(
        _make_receive(
            [
                {"type": "http.request", "body": b"part1", "more_body": True},
                {"type": "http.disconnect"},
            ]
        ),
        max_bytes=1024,
    )
    with pytest.raises(ClientDisconnectedError):
        await bounded.read_all()

    reported: list[BaseException] = []
    logs: list[dict[str, Any]] = []

    class _FakeLogger:
        def info(self, _event: str, **kw: Any) -> None:
            logs.append(kw)

        def debug(self, _event: str, **kw: Any) -> None:
            logs.append(kw)

        def error(self, _event: str, **kw: Any) -> None:
            reported.append(RuntimeError(str(kw)))

    def api(router: Router) -> None:
        async def upload(request: web.Request) -> web.Response:
            await request.body()
            return web.text("done")

        router.post("/upload", upload)

    app = App(
        Options(
            env=read_testing_env(),
            config=Config(app=AppConfig(env="local", url="https://app.test")),
            logger=_FakeLogger(),
            routes=Routes(api=api),
        )
    )
    sent: list[dict[str, Any]] = []
    messages = [
        {"type": "http.request", "body": b"part1", "more_body": True},
        {"type": "http.disconnect"},
    ]

    async def recv() -> dict[str, Any]:
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(msg: MutableMapping[str, Any]) -> None:
        sent.append(dict(msg))

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/upload",
            "raw_path": b"/api/upload",
            "query_string": b"",
            "headers": [(b"host", b"app.test")],
            "client": ("127.0.0.1", 1000),
            "server": ("app.test", 80),
        },
        recv,
        send,
    )
    assert sent == []
    assert reported == []
    assert logs and logs[-1]["status"] == 499


# ---------------------------------------------------------------------------
# M5: Request.close() closes cached multipart FormData for buffered & stream
# ---------------------------------------------------------------------------


async def test_request_close_releases_form_data_buffered_and_streamed() -> None:
    boundary = "karuboundary"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="doc"; filename="a.txt"\r\n'
        "Content-Type: text/plain\r\n\r\n"
        "hello world\r\n"
        f"--{boundary}--\r\n"
    ).encode()
    captured: list[Any] = []
    during_stream_closed: list[bool] = []

    def api(router: Router) -> None:
        async def buffered(request: web.Request) -> web.Response:
            upload = await request.file("doc")
            assert upload is not None
            captured.append(upload)
            return web.text("ok")

        async def streamed(request: web.Request) -> web.Response:
            upload = await request.file("doc")
            assert upload is not None
            captured.append(upload)

            async def gen():
                during_stream_closed.append(upload.file.closed)
                yield b"chunk"

            return web.stream(gen())

        async def failing(request: web.Request) -> web.Response:
            upload = await request.file("doc")
            assert upload is not None
            captured.append(upload)
            raise RuntimeError("boom")

        router.post("/buffered", buffered)
        router.post("/streamed", streamed)
        router.post("/failing", failing)

    app = App(Options(env=read_testing_env(), routes=Routes(api=api)))
    hdrs = {"content-type": f"multipart/form-data; boundary={boundary}"}

    res1 = await call_asgi(app, "POST", "/api/buffered", headers=hdrs, body_chunks=(body,))
    assert res1.status == 200
    assert captured[-1].file.closed is True

    res2 = await call_asgi(app, "POST", "/api/streamed", headers=hdrs, body_chunks=(body,))
    assert res2.status == 200
    assert during_stream_closed == [False]
    assert captured[-1].file.closed is True

    res3 = await call_asgi(app, "POST", "/api/failing", headers=hdrs, body_chunks=(body,))
    assert res3.status == 500
    assert captured[-1].file.closed is True


# ---------------------------------------------------------------------------
# M6: BackgroundGroup.shutdown closes before cancelling & bounds cancellation
# ---------------------------------------------------------------------------


async def test_background_shutdown_marks_closed_and_bounds_cancellation() -> None:
    app = App(Options(env=read_testing_env()))
    group = BackgroundGroup(app)
    child_errors: list[BaseException] = []
    started = asyncio.Event()

    async def sleeper() -> None:
        started.set()
        try:
            await asyncio.sleep(10)
        finally:
            try:
                group.spawn(lambda: None)
            except ShutdownError as exc:
                child_errors.append(exc)

    group.spawn(sleeper)
    await started.wait()
    await asyncio.wait_for(group.shutdown(timeout=0.02), timeout=2.0)
    assert child_errors and isinstance(child_errors[0], ShutdownError)
    assert group.pending_count == 0

    with pytest.raises(ShutdownError):
        group.spawn(lambda: None)

    # Deferred after_commit launch also rejects once closed.
    app2 = App(Options(env=read_testing_env()))
    group2 = BackgroundGroup(app2)
    callbacks: list[Any] = []

    class _Tx:
        def after_commit(self, fn: Any) -> None:
            callbacks.append(fn)

    async with app2.scope():
        bind_tx(_Tx())
        group2.spawn(lambda: None)
    await group2.shutdown(timeout=0.05)
    with pytest.raises(ShutdownError):
        callbacks[0]()


# ---------------------------------------------------------------------------
# M7: is_safe_redirect handles malformed URLs and compares full origin
# ---------------------------------------------------------------------------


def test_is_safe_redirect_origin_and_malformed_url() -> None:
    assert web.is_safe_redirect("http://[::1") is False
    assert web.is_safe_redirect("http://app.test:bad/", allowed_host="app.test") is False
    assert (
        web.is_safe_redirect(
            "http://app.test/home", allowed_host="app.test", allowed_scheme="https"
        )
        is False
    )
    assert (
        web.is_safe_redirect(
            "https://app.test:443/home", allowed_host="app.test", allowed_scheme="https"
        )
        is True
    )
    assert (
        web.is_safe_redirect(
            "https://app.test:8443/home", allowed_host="app.test", allowed_scheme="https"
        )
        is False
    )

    def make_req(referer: str, *, is_secure: bool = True) -> web.Request:
        return web.Request(
            {"type": "http", "method": "POST", "path": "/save"},
            web.BoundedReceive(_make_receive([]), max_bytes=1024),
            headers=Headers({"referer": referer}),
            ip="127.0.0.1",
            is_secure=is_secure,
            host="app.test",
        )

    assert web.back(make_req("http://app.test/prev")).headers["location"] == "/"
    assert (
        web.back(make_req("https://app.test/prev")).headers["location"] == "https://app.test/prev"
    )


# ---------------------------------------------------------------------------
# M8: __karu_hidden__ values are omitted cleanly from JSON output
# ---------------------------------------------------------------------------


def test_hidden_wrapper_omitted_from_json() -> None:
    class _Hidden:
        __karu_hidden__ = True

    class _Both:
        __karu_hidden__ = True
        __karu_refuse_json__ = True

    @dataclass
    class _Model:
        name: str
        secret: Any

    assert encode_json(_Hidden()) == b"null"
    assert encode_json({"a": 1, "b": _Hidden()}) == b'{"a":1}'
    assert encode_json([1, _Hidden(), 2]) == b"[1,2]"
    assert encode_json(_Model(name="karu", secret=_Hidden())) == b'{"name":"karu"}'
    with pytest.raises(TypeError, match="Refusing to serialize"):
        encode_json({"x": _Both()})


# ---------------------------------------------------------------------------
# M9: Named route URL generation respects fixed route domain & app scheme
# ---------------------------------------------------------------------------


def test_named_route_url_uses_fixed_domain_and_app_scheme() -> None:
    def web_routes(router: Router) -> None:
        async def handler(_r: web.Request) -> web.Response:
            return web.text("ok")

        router.get("/dashboard", handler).domain("admin.app.test").name("admin.dash")
        router.get("/panel", handler).domain("admin.app.test:8443").name("admin.panel")
        router.get("/tenant", handler).domain("*.app.test").name("tenant.home")

    app = App(
        Options(
            env=read_testing_env(),
            config=Config(app=AppConfig(env="testing", url="https://app.test")),
            routes=Routes(web=web_routes),
        )
    )
    assert app.url_for("admin.dash") == "https://admin.app.test/dashboard"
    assert app.url_for("admin.panel") == "https://admin.app.test:8443/panel"
    assert app.url_for("tenant.home") == "https://app.test/tenant"

    # Backward compatibility with plain str and CompiledPattern resolvers.
    gen_str = Generator("https://app.test", route_resolver=lambda _: "/items/{id}")
    assert gen_str.route("x", 5) == "https://app.test/items/5"
    gen_pat = Generator("https://app.test", route_resolver=lambda _: parse_pattern("/items/{id}"))
    assert gen_pat.route("x", 5) == "https://app.test/items/5"


# ---------------------------------------------------------------------------
# M10: Standalone karu CLI hides app-only commands (serve, route:list)
# ---------------------------------------------------------------------------


def test_standalone_cli_hides_app_only_commands() -> None:
    runner = CliRunner()
    for cmd in ("list", "help"):
        result = runner.invoke(cli_main, [cmd])
        assert result.exit_code == 0
        for expected in ("info", "list", "help", "key:generate", "new"):
            assert expected in result.output
        assert "serve" not in result.output
        assert "route:list" not in result.output

    assert set(Console(app=None).commands) == {
        "agents:update",
        "docs:read",
        "docs:search",
        "help",
        "info",
        "key:generate",
        "list",
        "new",
    }
    app = App(Options(env=read_testing_env()))
    assert {"serve", "route:list"}.issubset(Console(app=app).commands)


# ---------------------------------------------------------------------------
# L1: MultiPartException mapped to Karu HTTP errors
# ---------------------------------------------------------------------------


async def test_multipart_exception_mapped_to_karu_errors() -> None:
    no_boundary = Headers({"content-type": "multipart/form-data"})
    with pytest.raises(BadRequestError):
        await parse_form_data(
            no_boundary,
            web.BoundedReceive(_make_receive([]), max_bytes=1024),
            "multipart/form-data",
            web.Limits(),
            (),
        )

    boundary = "smallbound"
    oversized = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="big"\r\n\r\n'
        + ("x" * 2048)
        + f"\r\n--{boundary}--\r\n"
    ).encode()
    hdrs = Headers({"content-type": f"multipart/form-data; boundary={boundary}"})
    with pytest.raises(PayloadTooLargeError):
        await parse_form_data(
            hdrs,
            web.BoundedReceive(
                _make_receive([{"type": "http.request", "body": oversized, "more_body": False}]),
                max_bytes=1024,
            ),
            "multipart/form-data",
            web.Limits(),
            (),
        )


# ---------------------------------------------------------------------------
# L2: Non-Latin-1 Unicode raw_path fallback
# ---------------------------------------------------------------------------


async def test_unicode_raw_path_fallback() -> None:
    for raw in ({}, {"raw_path": b""}):
        req = web.Request(
            {"type": "http", "method": "GET", "path": "/கரு/100%", **raw},
            web.BoundedReceive(_make_receive([]), max_bytes=1024),
            headers=Headers(),
            ip="127.0.0.1",
            is_secure=False,
            host="app.test",
        )
        assert req.raw_path == b"/%E0%AE%95%E0%AE%B0%E0%AF%81/100%25"

    def api(router: Router) -> None:
        async def greet(request: web.Request) -> web.Response:
            return web.text(request.raw_path.decode("ascii"))

        router.get("/கரு", greet)

    app = App(Options(env=read_testing_env(), routes=Routes(api=api)))
    res = await call_asgi(app, "GET", "/api/கரு")
    assert res.status == 200
    assert res.text == "/api/%E0%AE%95%E0%AE%B0%E0%AF%81"


# ---------------------------------------------------------------------------
# Confirmation pass fixes: inner generator aclosing, full-queue cleanup, Hidden subclass
# ---------------------------------------------------------------------------


async def test_stream_wrapper_closes_inner_generator_in_same_context() -> None:
    import contextvars

    marker: contextvars.ContextVar[str] = contextvars.ContextVar("sse_marker", default="unset")
    cleaned_in_same_ctx = False

    async def inner() -> Any:
        tok = marker.set("active")
        try:
            for _ in range(10):
                yield b"x"
        finally:
            nonlocal cleaned_in_same_ctx
            marker.reset(tok)
            cleaned_in_same_ctx = True

    async def send(msg: dict[str, Any]) -> None:
        if msg.get("body"):
            bounded.disconnected.set()

    async def receive() -> dict[str, Any]:
        await asyncio.Future()
        return {"type": "http.disconnect"}

    bounded = BoundedReceive(receive, max_bytes=1024)
    await send_stream(
        send,
        bounded,
        web.stream(inner()),
        head_request=False,
    )
    assert cleaned_in_same_ctx


async def test_stream_cleanup_error_with_full_queue_does_not_deadlock() -> None:

    async def gen() -> Any:
        try:
            for _ in range(10):
                yield b"x"
        finally:
            raise RuntimeError("cleanup failed")

    async def send(msg: dict[str, Any]) -> None:
        if msg.get("body"):
            bounded.disconnected.set()

    async def receive() -> dict[str, Any]:
        await asyncio.Future()
        return {"type": "http.disconnect"}

    bounded = BoundedReceive(receive, max_bytes=1024)
    status = await asyncio.wait_for(
        send_stream(
            send,
            bounded,
            web.Response(status=200, stream_factory=gen),
            head_request=False,
        ),
        timeout=1.0,
    )
    assert status == 200
    assert bounded.disconnected.is_set()


def test_hidden_primitive_subclass_is_omitted_from_json() -> None:
    from karu._internal.json import decode_json, encode_json

    class HiddenStr(str):
        __karu_hidden__ = True

    assert decode_json(encode_json({"public": "ok", "secret": HiddenStr("leak")})) == {
        "public": "ok"
    }


def test_encode_json_copy_on_write_preserves_caller_containers_and_key_order() -> None:
    from datetime import UTC, datetime
    from decimal import Decimal
    from uuid import UUID

    from pydantic import MISSING

    from karu._internal.json import encode_client_json, encode_json_str

    when = datetime(2026, 7, 1, 12, 30, 0, tzinfo=UTC)
    uid = UUID("12345678-1234-5678-1234-567812345678")
    row: dict[str, Any] = {
        "id": 1,
        "uid": uid,
        "created_at": when,
        "price": Decimal("1E+3"),
        "omit": MISSING,
        "tags": ["a", when, MISSING],
    }
    raw = encode_client_json(row)
    assert raw == (
        b'{"id":1,"uid":"12345678-1234-5678-1234-567812345678",'
        b'"created_at":"2026-07-01T12:30:00+00:00","price":"1000",'
        b'"tags":["a","2026-07-01T12:30:00+00:00"]}'
    )
    # Caller's dict and list must not be mutated.
    assert row["created_at"] is when
    assert row["price"] == Decimal("1E+3")
    assert row["omit"] is MISSING
    assert row["tags"] == ["a", when, MISSING]

    # MISSING as the very first non-direct entry in a dict or list must still be omitted.
    assert encode_json_str({"a": 1, "omit": MISSING}) == '{"a":1}'
    assert encode_json_str([1, MISSING]) == "[1]"

    # Non-string key after a dirty string key must preserve exact insertion order
    # without re-consuming an iterator prepared earlier in the same dict.
    mixed: dict[Any, Any] = {"when": when, "items": iter([1, 2, 3]), 1: "one", "after": True}
    assert encode_json_str(mixed) == (
        '{"when":"2026-07-01T12:30:00+00:00","items":[1,2,3],"1":"one","after":true}'
    )


def test_json_logger_uses_fast_serializer_with_structlog_fallback() -> None:
    import io
    import json

    from karu.config.models import LogConfig
    from karu.log.logger import create_logger

    class Custom:
        def __structlog__(self) -> dict[str, str]:
            return {"kind": "custom"}

    def attach_custom(_logger: Any, _method: str, event_dict: Any) -> Any:
        # Attached after make_scrub_processor so _serialize_json_log's fallback=default runs.
        event_dict["post_scrub"] = Custom()
        return event_dict

    stream = io.StringIO()
    logger = create_logger(
        LogConfig(format="json"), stream=stream, extra_processors=(attach_custom,)
    )
    logger.info("hello", count=3)
    parsed = json.loads(stream.getvalue())
    assert parsed["event"] == "hello"
    assert parsed["post_scrub"] == {"kind": "custom"}
    assert parsed["count"] == 3

    # Lone surrogates and non-UTF-8 bytes fall back cleanly instead of crashing the logger.
    edge_stream = io.StringIO()
    create_logger(LogConfig(format="json"), stream=edge_stream).info(
        "edge", surrogate="\ud800", raw=b"\xff\xfe"
    )
    edge_parsed = json.loads(edge_stream.getvalue())
    assert edge_parsed["event"] == "edge"
    assert edge_parsed["surrogate"] == "\ud800"


async def test_waiting_for_a_task_that_just_finished_ends() -> None:
    """It is still in the set then, and a loop that never lets go would hang here."""
    group, go = BackgroundGroup(App(Options(env=read_testing_env()))), asyncio.Event()

    async def wait_when_it_is_done() -> bool:
        await go.wait()
        assert group.pending_count == 1
        return await group.wait()

    # Both wake up in the same round of the event loop, the task of the group first.
    group.spawn(go.wait)
    waiter = asyncio.create_task(wait_when_it_is_done())
    await asyncio.sleep(0)
    go.set()
    assert await waiter
    assert group.pending_count == 0
