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
