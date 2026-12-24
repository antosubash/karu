"""Regression tests for SEC-06, SEC-12, SEC-15, and SEC-16 (PendingProcess)."""

from __future__ import annotations

import asyncio
import gzip
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest

from karu import Options, Routes, on_finish, process
from karu._internal.clock import FrozenClock
from karu._internal.scope import bind_tx, current_tx, current_unit, reset_tx
from karu.cache import MemoryStore, Repository
from karu.httpclient import Client, HttpClientError
from karu.process import PendingProcess, PipeStep
from karu.routing import Router
from karu.testing import HttpFake, ProcessFake, TestClient
from karu.web import Request, Response
from karu.web import text as text_response

# ---------------------------------------------------------------------------
# SEC-06: pipe() and pool() reject bare string commands
# ---------------------------------------------------------------------------


async def test_sec06_process_pipe_and_pool_reject_bare_strings() -> None:
    with pytest.raises(TypeError, match="Bare string command is not allowed"):
        await process.pipe(["echo hello"])

    with pytest.raises(TypeError, match="Bare string command is not allowed"):
        await process.pool(["echo hello"])

    with pytest.raises(TypeError, match="Bare string command is not allowed"):
        await process.pool({"a": "echo hello"})

    # Explicit PipeStep(..., is_shell=True) still works.
    with ProcessFake() as fake:
        fake.fake("echo ok", ProcessFake.result(stdout="ok"))
        res = await process.pipe([PipeStep("echo ok", is_shell=True)])
        assert res.stdout == "ok"


# ---------------------------------------------------------------------------
# SEC-12: cache.flexible() background SWR refresh isolates UnitScope & _tx_scope
# ---------------------------------------------------------------------------


async def test_sec12_cache_flexible_background_refresh_isolates_unit_scope() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    repo = Repository(MemoryStore(clock=clock), clock=clock)
    observed: dict[str, Any] = {}

    async def trigger(req: Request) -> Response:
        del req
        sentinel_tx: Any = object()
        tok = bind_tx(sentinel_tx)
        try:

            async def _factory() -> str:
                unit = current_unit()
                observed["request"] = unit.request if unit is not None else "no-unit"
                observed["tx"] = current_tx()
                return "refreshed"

            val = await repo.flexible("k", fresh_ttl=5.0, stale_ttl=60.0, factory=_factory)
        finally:
            reset_tx(tok)
        return text_response(str(val))

    def web(r: Router) -> None:
        r.get("/swr", trigger)

    async with TestClient(Options(routes=Routes(web=web))) as client:
        # Initial cold populate (runs synchronously in request).
        await repo.flexible("k", fresh_ttl=5.0, stale_ttl=60.0, factory=lambda: "initial")
        clock.travel(timedelta(seconds=10))

        resp = await client.get("/swr")
        resp.assert_ok()
        assert resp.text == "initial"
        assert await repo.wait_refresh(timeout=2.0) is True
        assert observed["request"] is None
        assert observed["tx"] is None
        assert await repo.get("k") == "refreshed"


async def test_sec12_cache_flexible_background_refresh_drains_finisher() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC))
    repo = Repository(MemoryStore(clock=clock), clock=clock)
    await repo.flexible("k-fin", 10.0, 60.0, lambda: "initial")
    clock.travel(timedelta(seconds=15))

    finisher_events: list[str] = []

    def web(router: Router) -> None:
        async def handler(_req: Request) -> Response:
            on_finish(lambda: finisher_events.append("request"))

            async def refresh_factory() -> str:
                on_finish(lambda: finisher_events.append("bg-refresh"))
                return "refreshed"

            val = await repo.flexible("k-fin", 10.0, 60.0, refresh_factory)
            return text_response(val)

        router.get("/fin", handler)

    async with TestClient(Options(routes=Routes(web=web))) as client:
        resp = await client.get("/fin")
        resp.assert_ok()
        assert await repo.wait_refresh(timeout=2.0) is True
        assert "request" in finisher_events
        assert "bg-refresh" in finisher_events

    # Cancelling a refresh while an async on_finish callback is pending still clears _inflight.
    started = asyncio.Event()
    clock.travel(timedelta(seconds=15))

    async def slow_finisher() -> None:
        started.set()
        await asyncio.sleep(60)

    def web_cancel(router: Router) -> None:
        async def handler(_req: Request) -> Response:
            async def refresh_factory() -> str:
                on_finish(slow_finisher)
                return "refreshed-2"

            val = await repo.flexible("k-fin", 10.0, 60.0, refresh_factory)
            return text_response(val)

        router.get("/fin-cancel", handler)

    async with TestClient(Options(routes=Routes(web=web_cancel))) as client:
        (await client.get("/fin-cancel")).assert_ok()
        await asyncio.wait_for(started.wait(), timeout=2.0)
        for task in list(repo._refresh_tasks):
            task.cancel()
        await asyncio.gather(*list(repo._refresh_tasks), return_exceptions=True)
        assert "k-fin" not in repo._inflight


# ---------------------------------------------------------------------------
# SEC-15: httpclient.Client repr(), cross-origin auth stripping, max_response_bytes
# ---------------------------------------------------------------------------


async def test_sec15_httpclient_repr_cross_origin_stripping_and_max_bytes() -> None:
    client = (
        Client()
        .base_url("https://api.example.com")
        .with_token("secret-bearer-token")
        .with_basic_auth("user", "secret-basic-pass")
        .with_header("Cookie", "sid=secret-cookie")
        .with_header("X-Custom", "keep-me")
    )

    # repr() hides _headers and _auth.
    rendered = repr(client)
    assert "secret-bearer-token" not in rendered
    assert "secret-basic-pass" not in rendered
    assert "secret-cookie" not in rendered

    # Cross-origin stripping verified via real MockTransport AND HttpFake.
    seen: list[httpx2.Request] = []

    def handler(req: httpx2.Request) -> httpx2.Response:
        seen.append(req)
        return httpx2.Response(200, content=b"0123456789abcdef")

    wired = client.with_transport(httpx2.MockTransport(handler))
    await wired.get("/same-origin")
    await wired.get("https://evil.other-origin.example/steal")

    assert "authorization" in seen[0].headers
    assert "cookie" in seen[0].headers
    assert seen[0].headers.get("x-custom") == "keep-me"

    assert "authorization" not in seen[1].headers
    assert "cookie" not in seen[1].headers
    assert seen[1].headers.get("x-custom") == "keep-me"

    # Also verify via HttpFake.
    with HttpFake() as fake:
        fake.fake("*", HttpFake.response({"ok": True}))
        await client.get("https://third-party.example/ping")
        rec_req, _rec_resp = fake.recorded()[0]
        assert "authorization" not in {k.lower() for k in rec_req.headers}
        assert "cookie" not in {k.lower() for k in rec_req.headers}

    # max_response_bytes enforces cap on send() and stream().
    capped = Client().with_transport(httpx2.MockTransport(handler)).max_response_bytes(8)
    with pytest.raises(HttpClientError, match="max_response_bytes"):
        await capped.get("https://api.example.com/big")

    async with capped.stream("GET", "https://api.example.com/big") as stream_resp:
        with pytest.raises(HttpClientError, match="max_response_bytes"):
            await stream_resp.aread()

    ok_capped = Client().with_transport(httpx2.MockTransport(handler)).max_response_bytes(64)
    resp = await ok_capped.get("https://api.example.com/small")
    assert resp.body == b"0123456789abcdef"

    # Invalid limits raise ValueError.
    for bad in (0, -1, True):
        with pytest.raises(ValueError, match="max_response_bytes"):
            Client().max_response_bytes(bad)  # type: ignore[arg-type]

    # Exact boundary succeeds, limit + 1 fails, and aiter_bytes enforces limit.
    exact = Client().with_transport(httpx2.MockTransport(handler)).max_response_bytes(16)
    assert (await exact.get("https://api.example.com/exact")).body == b"0123456789abcdef"
    under = Client().with_transport(httpx2.MockTransport(handler)).max_response_bytes(15)
    with pytest.raises(HttpClientError, match="max_response_bytes"):
        await under.get("https://api.example.com/under")
    async with under.stream("GET", "https://api.example.com/under") as stream_resp:
        with pytest.raises(HttpClientError, match="max_response_bytes"):
            async for _chunk in stream_resp.aiter_bytes():
                pass

    # Content-Length fast-fail rejects before reading stream body.
    stream_read_called = False

    class _FailIfReadStream(httpx2.AsyncByteStream):
        async def __aiter__(self) -> Any:
            nonlocal stream_read_called
            stream_read_called = True
            yield b"should-not-read"

    def cl_handler(_req: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"Content-Length": "999"}, stream=_FailIfReadStream())

    cl_capped = Client().with_transport(httpx2.MockTransport(cl_handler)).max_response_bytes(16)
    with pytest.raises(HttpClientError, match="max_response_bytes"):
        await cl_capped.get("https://api.example.com/cl")
    assert stream_read_called is False

    # Retry with max_response_bytes closes the failed response stream before retrying.
    attempts = 0
    closed_before_second = False
    first_closed = False

    class _TrackedStream(httpx2.AsyncByteStream):
        async def __aiter__(self) -> Any:
            yield b"retry"

        async def aclose(self) -> None:
            nonlocal first_closed
            first_closed = True

    def retry_handler(_req: httpx2.Request) -> httpx2.Response:
        nonlocal attempts, closed_before_second
        attempts += 1
        if attempts == 1:
            return httpx2.Response(503, stream=_TrackedStream())
        closed_before_second = first_closed
        return httpx2.Response(200, content=b"ok")

    retry_client = (
        Client()
        .with_transport(httpx2.MockTransport(retry_handler))
        .max_response_bytes(64)
        .retry(1, backoff=0.001, retry_on=(503,))
    )
    retry_resp = await retry_client.get("https://api.example.com/retry")
    assert retry_resp.status == 200
    assert retry_resp.body == b"ok"
    assert closed_before_second is True

    # Gzip-compressed responses work cleanly under max_response_bytes without double-decoding.
    payload = b'{"ok":true,"data":"compressed-payload"}'
    gz_payload = gzip.compress(payload)

    def gz_handler(_req: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            headers={"Content-Encoding": "gzip", "Content-Type": "application/json"},
            content=gz_payload,
        )

    gz_ok = Client().with_transport(httpx2.MockTransport(gz_handler)).max_response_bytes(128)
    gz_resp = await gz_ok.get("https://api.example.com/gz")
    assert gz_resp.json() == {"ok": True, "data": "compressed-payload"}

    gz_small = Client().with_transport(httpx2.MockTransport(gz_handler)).max_response_bytes(10)
    with pytest.raises(HttpClientError, match="max_response_bytes"):
        await gz_small.get("https://api.example.com/gz")

    # Bounded stream aread() caches _content so body/json/repeated aread() all work.
    class _JsonStream(httpx2.AsyncByteStream):
        async def __aiter__(self) -> Any:
            yield b'{"streamed":true}'

    def stream_json_handler(_req: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, stream=_JsonStream())

    stream_client = (
        Client().with_transport(httpx2.MockTransport(stream_json_handler)).max_response_bytes(64)
    )
    async with stream_client.stream("GET", "https://api.example.com/s") as sresp:
        first_read = await sresp.aread()
        assert first_read == b'{"streamed":true}'
        assert sresp.body == b'{"streamed":true}'
        assert sresp.json() == {"streamed": True}
        assert await sresp.aread() == b'{"streamed":true}'


# ---------------------------------------------------------------------------
# SEC-16 (PendingProcess): repr() redacts _env and _input
# ---------------------------------------------------------------------------


def test_sec16_pending_process_repr_redacts_env_and_input() -> None:
    proc = PendingProcess().env({"API_SECRET": "top-secret-env"}).input("top-secret-stdin")
    rendered = repr(proc)
    assert "top-secret-env" not in rendered
    assert "top-secret-stdin" not in rendered
    assert proc._env == (("API_SECRET", "top-secret-env"),)
    assert proc._input == b"top-secret-stdin"
