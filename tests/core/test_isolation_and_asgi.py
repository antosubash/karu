"""Multi-App concurrency isolation, Tier-2 direct ASGI, and Tier-3 real socket tests."""

from __future__ import annotations

import asyncio
import dataclasses
import socket
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from io import StringIO
from typing import Any

import httpx2
import pytest
import uvicorn

from karu import App, Options, Routes, background, config, crypt, dates, log, on_finish, services_of
from karu._internal.clock import FrozenClock
from karu.config import read_testing_env
from karu.config.models import LogConfig
from karu.crypt import generate_key
from karu.log import create_logger
from karu.routing import Router
from karu.testing import call_asgi, run_lifespan
from karu.web import Request, Response, SSEEvent, event_stream, json_response


class _TenantTag:
    def __init__(self, label: str) -> None:
        self.label = label


async def test_concurrent_multi_app_isolation() -> None:
    stream_a = StringIO()
    stream_b = StringIO()

    def build_app(name: str, key: str, moment: datetime, stream: StringIO) -> App:
        def web(router: Router) -> None:
            async def probe(request: Request) -> Response:
                del request
                await asyncio.sleep(0.01)
                sealed = crypt.encrypt_string(name)
                decrypted = crypt.decrypt_string(sealed)
                log.info("probe.hit", tenant=name)
                return json_response(
                    {
                        "name": config.current().app.name,
                        "service": services_of(_TenantTag).label,
                        "date": dates.now().isoformat(),
                        "decrypted": decrypted,
                    }
                )

            router.get("/probe", probe)

        app = App(
            Options(
                env=read_testing_env({"APP_KEY": key}),
                configure=lambda cfg, _: dataclasses.replace(
                    cfg, app=dataclasses.replace(cfg.app, name=name)
                ),
                routes=Routes(web=web),
                services=(_TenantTag(f"svc-{name}"),),
                logger=create_logger(LogConfig(channel="stderr"), env="testing", stream=stream),
            )
        )
        app.set_clock(FrozenClock(moment))
        return app

    app_a = build_app("alpha", generate_key(), datetime(2025, 1, 2, tzinfo=UTC), stream_a)
    app_b = build_app("beta", generate_key(), datetime(2028, 7, 8, tzinfo=UTC), stream_b)

    async with app_a, app_b:
        results = await asyncio.gather(
            call_asgi(app_a, "GET", "/probe"),
            call_asgi(app_b, "GET", "/probe"),
            call_asgi(app_a, "GET", "/probe"),
            call_asgi(app_b, "GET", "/probe"),
        )

    assert "alpha" in stream_a.getvalue()
    assert "beta" not in stream_a.getvalue()
    assert "beta" in stream_b.getvalue()
    assert "alpha" not in stream_b.getvalue()

    for idx, res in enumerate(results):
        assert res.status == 200
        expected_name = "alpha" if idx % 2 == 0 else "beta"
        expected_year = "2025-01-02" if idx % 2 == 0 else "2028-07-08"
        assert f'"name":"{expected_name}"' in res.text
        assert f'"service":"svc-{expected_name}"' in res.text
        assert f'"decrypted":"{expected_name}"' in res.text
        assert expected_year in res.text


async def test_streaming_body_overflow_returns_413() -> None:
    def api(router: Router) -> None:
        async def upload(request: Request) -> Response:
            data = await request.body()
            return json_response({"size": len(data)})

        router.post("/upload", upload)

    app = App(
        Options(
            env=read_testing_env(),
            configure=lambda cfg, _: dataclasses.replace(
                cfg, server=dataclasses.replace(cfg.server, max_body_bytes=10)
            ),
            routes=Routes(api=api),
        )
    )
    res = await call_asgi(
        app,
        "POST",
        "/api/upload",
        headers={"content-type": "application/octet-stream"},
        body_chunks=(b"123456", b"789012"),
    )
    assert res.status == 413


async def test_slowloris_per_chunk_timeout_returns_408() -> None:
    def api(router: Router) -> None:
        async def upload(request: Request) -> Response:
            data = await request.body()
            return json_response({"size": len(data)})

        router.post("/slow", upload)

    app = App(
        Options(
            env=read_testing_env(),
            configure=lambda cfg, _: dataclasses.replace(
                cfg, server=dataclasses.replace(cfg.server, body_timeout=0.05)
            ),
            routes=Routes(api=api),
        )
    )
    res = await call_asgi(
        app,
        "POST",
        "/api/slow",
        headers={"content-type": "application/octet-stream"},
        body_chunks=(b"a", b"b"),
        chunk_delay=0.12,
    )
    assert res.status == 408


async def test_sse_disconnect_closes_generator_before_on_finish() -> None:
    timeline: list[str] = []

    def web(router: Router) -> None:
        async def events(request: Request) -> Response:
            del request
            on_finish(lambda: timeline.append("on_finish"))

            async def gen() -> AsyncGenerator[SSEEvent]:
                try:
                    for idx in range(10):
                        timeline.append(f"yield-{idx}")
                        yield SSEEvent(data={"n": idx}, event="tick")
                        await asyncio.sleep(0.05)
                finally:
                    timeline.append("gen_closed")

            return event_stream(gen())

        router.get("/events", events)

    app = App(Options(env=read_testing_env(), routes=Routes(web=web)))
    res = await call_asgi(app, "GET", "/events", disconnect_after_messages=1)
    assert res.status == 200
    assert res.disconnected is True
    assert "event: tick" in res.text
    assert "gen_closed" in timeline
    assert "on_finish" in timeline
    assert timeline.index("gen_closed") < timeline.index("on_finish")


async def test_lifespan_drains_background_tasks() -> None:
    completed: list[str] = []

    def api(router: Router) -> None:
        async def trigger(request: Request) -> Response:
            del request

            async def work() -> None:
                await asyncio.sleep(0.03)
                completed.append("drained")

            background(work)
            return json_response({"queued": True})

        router.post("/trigger", trigger)

    app = App(Options(env=read_testing_env(), routes=Routes(api=api)))
    async with run_lifespan(app) as state:
        assert state["started"] is True
        res = await call_asgi(app, "POST", "/api/trigger")
        assert res.status == 200
        assert completed == []
    assert state["stopped"] is True
    assert completed == ["drained"]


@pytest.mark.integration
async def test_uvicorn_real_socket_proxy_headers_false() -> None:
    def web(router: Router) -> None:
        async def inspect_req(request: Request) -> Response:
            return json_response(
                {
                    "ip": request.ip,
                    "xff": request.headers.get("x-forwarded-for"),
                }
            )

        async def sse(request: Request) -> Response:
            del request

            async def gen() -> AsyncGenerator[SSEEvent]:
                yield SSEEvent(data={"ok": True}, event="ping")

            return event_stream(gen())

        router.get("/inspect", inspect_req)
        router.get("/sse", sse)

    app = App(
        Options(
            env=read_testing_env({"TRUSTED_PROXIES": ""}),
            routes=Routes(web=web),
        )
    )

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    port = sock.getsockname()[1]

    uv_config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        proxy_headers=False,
        lifespan="on",
        log_config=None,
    )
    server = uvicorn.Server(uv_config)
    serve_task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            await asyncio.sleep(0.01)

        base = f"http://127.0.0.1:{port}"
        async with httpx2.AsyncClient(base_url=base, timeout=5.0) as client:
            health = await client.get("/up")
            assert health.status_code == 200
            assert health.text == "ok"

            inspected = await client.get(
                "/inspect",
                headers={"X-Forwarded-For": "203.0.113.99"},
            )
            assert inspected.status_code == 200
            payload: dict[str, Any] = inspected.json()
            assert payload["ip"] == "127.0.0.1"
            assert payload["xff"] is None

            sse_resp = await client.get("/sse")
            assert sse_resp.status_code == 200
            assert "text/event-stream" in sse_resp.headers["content-type"]
            assert "event: ping" in sse_resp.text
            assert '"ok":true' in sse_resp.text
    finally:
        server.should_exit = True
        await serve_task
        sock.close()
