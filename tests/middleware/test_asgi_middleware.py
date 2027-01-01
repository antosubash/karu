"""Tests for first-class pure-ASGI middleware support (including Starlette middlewares)."""

from __future__ import annotations

from typing import Any

import pytest
from starlette.middleware import Middleware as StarletteMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.httpsredirect import HTTPSRedirectMiddleware

from karu import App, Options, Registrar, Routes, StartupError, web
from karu.testing import TestClient, run_lifespan


class _TagMiddleware:
    """Minimal pure-ASGI middleware that appends a tag to a response header."""

    def __init__(self, app: Any, tag: str) -> None:
        self.app = app
        self.tag = tag

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def _send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"x-asgi-tag", self.tag.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, _send)


class _DummyBaseHTTP(BaseHTTPMiddleware):
    async def dispatch(self, request: Any, call_next: Any) -> Any:
        return await call_next(request)


async def test_starlette_gzip_middleware_compresses_response() -> None:
    payload = "karu-" * 200

    async def _big(_req: web.Request) -> web.Response:
        return web.text(payload)

    app = App(
        Options(
            routes=Routes(bare=lambda r: r.get("/big", _big)),
            asgi_middleware=(StarletteMiddleware(GZipMiddleware, minimum_size=100),),
        )
    )
    async with TestClient(app) as client:
        resp = await client.get("/big", headers={"Accept-Encoding": "gzip"})
        assert resp.status_code == 200
        assert resp.headers.get("content-encoding") == "gzip"
        assert resp.text == payload


async def test_bare_starlette_https_redirect_middleware() -> None:
    async def _ok(_req: web.Request) -> web.Response:
        return web.text("ok")

    app = App(
        Options(
            routes=Routes(bare=lambda r: r.get("/ok", _ok)),
            asgi_middleware=(HTTPSRedirectMiddleware,),
        )
    )
    async with TestClient(app) as client:
        resp = await client.get("/ok", follow_redirects=False)
        assert resp.status_code == 307
        assert resp.headers["location"].startswith("https://")


async def test_registrar_asgi_middleware_and_outermost_order() -> None:
    class _Pkg:
        def register(self, r: Registrar) -> None:
            r.asgi_middleware(_TagMiddleware, tag="pkg")

    async def _ok(_req: web.Request) -> web.Response:
        return web.text("ok")

    app = App(
        Options(
            packages=(_Pkg(),),
            routes=Routes(bare=lambda r: r.get("/ok", _ok)),
            asgi_middleware=(StarletteMiddleware(_TagMiddleware, tag="app"),),
        )
    )
    async with TestClient(app) as client:
        resp = await client.get("/ok")
        assert resp.status_code == 200
        # Inner (app) runs its send wrapper first, then outer (pkg) appends after it.
        assert resp.headers.get_list("x-asgi-tag") == ["app", "pkg"]


async def test_asgi_middleware_preserves_lifespan() -> None:
    events: list[str] = []

    def _reg(r: Registrar) -> None:
        r.on_startup(lambda: events.append("start"))
        r.on_shutdown(lambda: events.append("stop"))

    from karu.config.env import Env

    app = App(
        Options(
            env=Env({"APP_ENV": "testing"}),
            register=_reg,
            asgi_middleware=(StarletteMiddleware(GZipMiddleware, minimum_size=100),),
        )
    )
    async with run_lifespan(app):
        assert events == ["start"]
    assert events == ["start", "stop"]


def test_asgi_middleware_rejects_base_http_middleware_and_invalid_entries() -> None:
    bad_factory: Any = StarletteMiddleware
    with pytest.raises(StartupError) as exc_info:
        App(
            Options(
                asgi_middleware=(
                    BaseHTTPMiddleware,
                    _DummyBaseHTTP,
                    bad_factory(GZipMiddleware, unknown_kwarg=123),
                    "not-callable",
                )
            )
        )
    message = str(exc_info.value)
    assert "BaseHTTPMiddleware" in message
    assert "_DummyBaseHTTP" in message
    assert "Invalid arguments" in message
    assert "Expected callable ASGI middleware" in message
