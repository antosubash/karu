"""Regression tests for Karu v0.1.0 DX issues from karu-webhook-gateway (GW-001..009)."""

from __future__ import annotations

import asyncio
import io
import json
import logging
from pathlib import Path
from typing import Any

import httpx2
import pytest
from starlette.datastructures import MutableHeaders

from karu import App, Options, Routes, httpclient, log
from karu._internal.json import SecretStr
from karu.cache import DatabaseStore, create_cache_tables
from karu.config import DatabaseConfig
from karu.config.env import Env
from karu.config.models import from_env
from karu.crypt import generate_key
from karu.db import DBError, open_db
from karu.docs import read_doc
from karu.log import create_logger
from karu.routing import Router
from karu.scaffold._api_template import API_TEMPLATE_FILES
from karu.schedule.commands import ScheduleListCommand, ScheduleRunCommand, ScheduleWorkCommand
from karu.schema import Schema
from karu.testing import HttpFake, TestClient
from karu.testing.asgi import run_lifespan
from karu.web import Request, Response
from karu.web.response import json_response

# ---------------------------------------------------------------------------
# GW-001: Response(..., headers=dict) coerces to MutableHeaders
# ---------------------------------------------------------------------------

_KEY = generate_key()


def test_response_coerces_plain_mapping_headers_to_mutable_headers() -> None:
    raw_headers: Any = {"X-Proxied-Target": "echo"}
    resp = Response(status=200, headers=raw_headers, body=b"ok")
    assert isinstance(resp.headers, MutableHeaders)

    updated = resp.with_header("X-Gateway", "gw-1").with_vary("Accept")
    assert updated.headers["x-proxied-target"] == "echo"
    assert updated.headers["x-gateway"] == "gw-1"
    assert updated.headers["vary"] == "Accept"

    appended = updated.with_header("Set-Cookie", "a=1", append=True)
    appended = appended.with_header("Set-Cookie", "b=2", append=True)
    assert appended.headers.getlist("set-cookie") == ["a=1", "b=2"]


async def test_response_dict_headers_work_with_downstream_middleware() -> None:
    def _api(router: Router) -> None:
        async def handler(request: Request) -> Response:
            del request
            raw_headers: Any = {"X-Proxied-Target": "echo"}
            return Response(status=200, headers=raw_headers, body=b"proxied")

        router.get("/proxy", handler)

    def _mw(stacks: Any) -> None:
        async def add_header(request: Request, nxt: Any) -> Response:
            resp: Response = await nxt(request)
            return resp.with_header("X-Gateway-Handled", "yes")

        stacks.api.append(add_header)

    opts = Options(routes=Routes(api=_api), middleware=_mw)
    async with TestClient(opts) as client:
        res = await client.get("/api/proxy")
        res.assert_ok()
        res.assert_header("x-proxied-target", "echo")
        res.assert_header("x-gateway-handled", "yes")
        assert res.content == b"proxied"


# ---------------------------------------------------------------------------
# GW-002: HttpFake records requests raising httpx2.TransportError
# ---------------------------------------------------------------------------


async def test_http_fake_records_transport_errors_for_assertions() -> None:
    real_sleep = asyncio.sleep

    async def fast_sleep(_delay: float) -> None:
        await real_sleep(0)

    monkey = pytest.MonkeyPatch()
    monkey.setattr(asyncio, "sleep", fast_sleep)
    try:
        with HttpFake() as fake:
            fake.prevent_stray_requests()

            def _timeout(request: httpx2.Request) -> httpx2.Response:
                raise httpx2.ReadTimeout("timed out", request=request)

            fake.fake("https://slow.test/*", _timeout)
            fake.fake("https://ok.test/*", HttpFake.response(json={"ok": True}))

            with pytest.raises(httpclient.HttpConnectionError, match="timed out"):
                await httpclient.retry(2, backoff=0.01).get("https://slow.test/hook")

            fake.assert_sent("https://slow.test/hook")
            fake.assert_sent_count(3)
            with pytest.raises(AssertionError):
                fake.assert_not_sent("https://slow.test/*")
            with pytest.raises(AssertionError):
                fake.assert_nothing_sent()

            # Callable predicate skips failed (response=None) entries safely.
            fake.assert_not_sent(lambda req, res: req.method == "GET" and res.ok)
            assert all(resp is None for _, resp in fake.recorded())

            ok_resp = await httpclient.get("https://ok.test/ping")
            assert ok_resp.ok
            fake.assert_sent(lambda req, res: req.url.host == "ok.test" and res.ok)
            fake.assert_sent_count(4)

            # Stray blocked requests are still NOT recorded.
            with pytest.raises(AssertionError, match="Stray HTTP request prevented"):
                await httpclient.get("https://blocked.test/nope")
            fake.assert_sent_count(4)
    finally:
        monkey.undo()


# ---------------------------------------------------------------------------
# GW-003 & GW-004: log_access retains log.with_() attrs; Request.request_id
# ---------------------------------------------------------------------------


async def test_access_log_includes_scope_attrs_without_leaking_and_exposes_request_id() -> None:
    cfg = from_env(
        Env(
            {
                "APP_ENV": "local",
                "LOG_LEVEL": "INFO",
                "LOG_FORMAT": "json",
                "LOG_ACCESS_LEVEL": "info",
            }
        )
    )
    buf = io.StringIO()
    logger = create_logger(cfg.log, env=cfg.app.env, stream=buf)

    def _api(router: Router) -> None:
        async def tagged(request: Request) -> Response:
            log.with_(gateway_client_ip=request.ip, custom_tag="alpha")
            return json_response({"request_id": request.request_id})

        async def plain(request: Request) -> Response:
            return json_response({"request_id": request.request_id})

        router.get("/tagged", tagged)
        router.get("/plain", plain)

    opts = Options(config=cfg, logger=logger, routes=Routes(api=_api))
    async with TestClient(opts) as client:
        res1 = await client.get("/api/tagged")
        res1.assert_ok()
        rid1 = res1.json()["request_id"]
        assert len(rid1) == 32
        assert res1.headers["x-request-id"] == rid1

        res2 = await client.get("/api/plain", headers={"X-Request-Id": "req-fixed-42"})
        res2.assert_ok()
        assert res2.json()["request_id"] == "req-fixed-42"
        assert res2.headers["x-request-id"] == "req-fixed-42"

    lines = [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]
    assert len(lines) == 2

    first, second = lines
    assert first["event"] == "http.request"
    assert first["path"] == "/api/tagged"
    assert first["request_id"] == rid1
    assert first["custom_tag"] == "alpha"
    assert "gateway_client_ip" in first

    assert second["event"] == "http.request"
    assert second["path"] == "/api/plain"
    assert second["request_id"] == "req-fixed-42"
    assert "custom_tag" not in second
    assert "gateway_client_ip" not in second


# ---------------------------------------------------------------------------
# GW-005: Headless --api template documents TrimStrings / ConvertEmptyStrings
# ---------------------------------------------------------------------------


def test_api_template_documents_middleware_opt_out_and_trusted_proxies() -> None:
    bootstrap = API_TEMPLATE_FILES["app/bootstrap.py"]
    assert "TrimStrings" in bootstrap
    assert "ConvertEmptyStrings" in bootstrap
    assert "configure_middleware" in bootstrap

    env_example = API_TEMPLATE_FILES[".env.example"]
    assert "TRUSTED_PROXIES" in env_example


# ---------------------------------------------------------------------------
# GW-006: Wildcard TRUSTED_PROXIES emits production startup warning
# ---------------------------------------------------------------------------


async def test_wildcard_trusted_proxies_warns_in_production_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    default_prod_cfg = from_env(Env({"APP_ENV": "production"}))
    assert default_prod_cfg.server.trusted_proxies == ()

    prod_cfg = from_env(Env({"APP_ENV": "production", "APP_KEY": _KEY, "TRUSTED_PROXIES": "*"}))
    assert prod_cfg.server.trusted_proxies == ("*",)
    with caplog.at_level(logging.WARNING, logger="karu.runtime"):
        caplog.clear()
        async with run_lifespan(
            App(Options(config=prod_cfg, logger=logging.getLogger("karu.runtime")))
        ):
            pass
    assert any(
        "security.trusted_proxies_wildcard" in rec.message and rec.levelno == logging.WARNING
        for rec in caplog.records
    )

    explicit_cfg = from_env(
        Env({"APP_ENV": "production", "APP_KEY": _KEY, "TRUSTED_PROXIES": "127.0.0.1,::1"})
    )
    with caplog.at_level(logging.WARNING, logger="karu.runtime"):
        caplog.clear()
        async with run_lifespan(
            App(Options(config=explicit_cfg, logger=logging.getLogger("karu.runtime")))
        ):
            pass
    assert not any("security.trusted_proxies_wildcard" in rec.message for rec in caplog.records)

    local_cfg = from_env(Env({"APP_ENV": "local", "TRUSTED_PROXIES": "*"}))
    with caplog.at_level(logging.WARNING, logger="karu.runtime"):
        caplog.clear()
        async with run_lifespan(
            App(Options(config=local_cfg, logger=logging.getLogger("karu.runtime")))
        ):
            pass
    assert not any("security.trusted_proxies_wildcard" in rec.message for rec in caplog.records)


# ---------------------------------------------------------------------------
# GW-007: DatabaseStore missing-table error hints create_cache_tables(schema)
# ---------------------------------------------------------------------------


async def test_database_cache_store_hints_create_cache_tables_when_missing(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'cache.db'}")))
    try:
        store = DatabaseStore(db)
        with pytest.raises(DBError, match="create_cache_tables"):
            await store.get("k")
        with pytest.raises(DBError, match="create_cache_tables"):
            await store.put("k", "v", 60.0)
        with pytest.raises(DBError, match="create_cache_tables"):
            await store.acquire_lock("lk", "owner", 10.0)

        await create_cache_tables(Schema(db))
        assert await store.put("k", "v", 60.0) is True
        assert await store.get("k") == "v"
        assert await store.acquire_lock("lk", "owner", 10.0) is True
        assert await store.release_lock("lk", "owner") is True
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# GW-007 / GW-008 / GW-009: Docs & schedule usage coverage
# ---------------------------------------------------------------------------


@pytest.mark.docs
def test_docs_cover_cache_tables_testclient_host_and_stream_proxy() -> None:
    assert "create_cache_tables" in read_doc("database-and-migrations.md")
    assert "create_cache_tables" in read_doc("async-and-operations.md")
    assert "base_url" in read_doc("testing.md")
    assert "TrustHosts" in read_doc("testing.md")

    io_doc = read_doc("integrations-and-io.md")
    assert "Client.stream()" in io_doc
    assert "aiter_bytes()" in io_doc

    cfg_doc = read_doc("structure-and-config.md")
    assert "security.trusted_proxies_wildcard" in read_doc("http-and-routing.md")
    assert "TRUSTED_PROXIES" in cfg_doc

    for cmd_cls in (ScheduleRunCommand, ScheduleWorkCommand, ScheduleListCommand):
        assert cmd_cls.description
