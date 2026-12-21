"""Regression tests for SEC-06, SEC-12, SEC-15, and SEC-16 (PendingProcess)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from karu import Options, Routes, process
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
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, content=b"0123456789abcdef")

    wired = client.with_transport(httpx.MockTransport(handler))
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
    capped = Client().with_transport(httpx.MockTransport(handler)).max_response_bytes(8)
    with pytest.raises(HttpClientError, match="max_response_bytes"):
        await capped.get("https://api.example.com/big")

    async with capped.stream("GET", "https://api.example.com/big") as stream_resp:
        with pytest.raises(HttpClientError, match="max_response_bytes"):
            await stream_resp.aread()

    ok_capped = Client().with_transport(httpx.MockTransport(handler)).max_response_bytes(64)
    resp = await ok_capped.get("https://api.example.com/small")
    assert resp.body == b"0123456789abcdef"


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
