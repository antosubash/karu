"""Tests for the ``Routes(ready="/ready")`` readiness probe endpoint."""

from __future__ import annotations

from karu import Options, Routes
from karu.testing import TestClient


async def test_readiness_probe_disabled_by_default() -> None:
    async with TestClient(Options()) as client:
        res = await client.get("/ready")
        res.assert_not_found()


async def test_readiness_probe_healthy_and_head_request() -> None:
    opts = Options(routes=Routes(ready="/ready"))
    async with TestClient(opts) as client:
        res = await client.get("/ready")
        res.assert_ok()
        body = res.json()
        assert body["status"] == "ok"
        assert body["checks"]["db"] == "ok"

        head = await client.head("/ready")
        head.assert_ok()
        assert head.content == b""


async def test_readiness_probe_returns_503_when_shutting_down() -> None:
    opts = Options(routes=Routes(ready="/ready"))
    async with TestClient(opts) as client:
        client.app.stop_event.set()
        res = await client.get("/ready")
        res.assert_status(503)
        assert res.json() == {"status": "shutting_down", "checks": {}}

        head = await client.head("/ready")
        head.assert_status(503)
        assert head.content == b""


async def test_readiness_probe_returns_503_on_db_failure_without_leaking_details() -> None:
    class _BrokenDB:
        async def scalar(self, sql: str) -> int:
            raise RuntimeError("secret-db-password-leak@10.0.0.5")

    opts = Options(routes=Routes(ready="/ready"), db=_BrokenDB())
    async with TestClient(opts) as client:
        res = await client.get("/ready")
        res.assert_status(503)
        assert res.json() == {"status": "degraded", "checks": {"db": "error"}}
        assert "secret-db-password-leak" not in res.text


async def test_readiness_probe_returns_503_on_redis_failure_without_leaking_details() -> None:
    class _FailingRedisClient:
        async def ping(self) -> bool:
            raise ConnectionError("redis://:super-secret@redis.internal:6379 refused")

    class _FakeRedisConnections:
        def names(self) -> tuple[str, ...]:
            return ("default",)

        def from_(self, name: str = "default") -> _FailingRedisClient:
            return _FailingRedisClient()

        async def close(self) -> None:
            return None

    opts = Options(routes=Routes(ready="/ready"))
    async with TestClient(opts) as client:
        client.app._redis = _FakeRedisConnections()
        res = await client.get("/ready")
        res.assert_status(503)
        body = res.json()
        assert body["status"] == "degraded"
        assert body["checks"]["db"] == "ok"
        assert body["checks"]["redis"] == "error"
        assert "super-secret" not in res.text


async def test_readiness_probe_handles_configure_db_and_empty_db_url(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from dataclasses import replace

    from karu._internal.json import SecretStr
    from karu.config import Config, DatabaseConfig

    custom_url = f"sqlite+aiosqlite:///{tmp_path / 'configured.db'}"
    opts_configured = Options(
        routes=Routes(ready="/ready"),
        configure=lambda cfg, _env: replace(
            cfg, database=DatabaseConfig(url=SecretStr(custom_url))
        ),
    )
    async with TestClient(opts_configured) as client:
        res = await client.get("/ready")
        res.assert_ok()
        assert res.json() == {"status": "ok", "checks": {"db": "ok"}}

    opts_empty = Options(
        routes=Routes(ready="/ready"),
        config=Config(database=DatabaseConfig(url=SecretStr(""))),
    )
    async with TestClient(opts_empty) as client:
        res = await client.get("/ready")
        res.assert_ok()
        assert res.json() == {"status": "ok", "checks": {}}


async def test_readiness_probe_skips_anchored_default_db_without_creating_file(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import json

    from karu import App
    from karu.config import Env
    from karu.testing import call_asgi

    app = App(Options(routes=Routes(ready="/ready"), env=Env({}, root=tmp_path)))
    try:
        res = await call_asgi(app, path="/ready")
        assert res.status == 200
        assert json.loads(res.text) == {"status": "ok", "checks": {}}
        assert app._db is None
        assert not (tmp_path / "storage" / "karu.db").exists()
    finally:
        await app.close()


async def test_graceful_server_handle_exit_sets_stop_event_for_readiness() -> None:
    import asyncio
    import signal

    from karu.console._serve import GracefulServer, build_uvicorn_config

    opts = Options(routes=Routes(ready="/ready"))
    async with TestClient(opts) as client:
        uv_config = build_uvicorn_config(client.app, host="127.0.0.1", port=0, shutdown_timeout=1.0)
        server = GracefulServer(uv_config, on_exit=client.app.stop_event.set)
        assert not client.app.stop_event.is_set()

        server.handle_exit(signal.SIGTERM, None)
        await asyncio.sleep(0)
        assert client.app.stop_event.is_set()

        res = await client.get("/ready")
        res.assert_status(503)
        assert res.json() == {"status": "shutting_down", "checks": {}}
