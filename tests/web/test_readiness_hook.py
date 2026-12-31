"""Tests for ``Registrar.readiness_check()`` and public ``karu.testing.Fake`` / ``track``."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from karu import App, Options, Registrar, Routes, StartupError, require_app
from karu.config.env import read_testing_env
from karu.testing import Fake, InstalledFake, TestClient, track
from karu.web._readiness import build_readiness_response


def _app(register: Any) -> App:
    return App(
        Options(
            env=read_testing_env(),
            routes=Routes(ready="/ready"),
            register=register,
        )
    )


async def test_readiness_check_sync_async_and_degraded_states() -> None:
    ready_state = {"ml": "loading"}

    def _reg(r: Registrar) -> None:
        r.readiness_check("ml", lambda: ready_state["ml"])

        async def _scope_check() -> bool:
            return require_app("readiness").config.app.env == "testing"

        r.readiness_check("scope_ok", _scope_check)

    app = _app(_reg)
    async with TestClient(app) as client:
        res1 = await client.get("/ready")
        res1.assert_status(503)
        assert res1.json()["status"] == "degraded"
        assert res1.json()["checks"]["ml"] == "loading"
        assert res1.json()["checks"]["scope_ok"] == "ok"

        ready_state["ml"] = "ok"
        res2 = await client.get("/ready")
        res2.assert_status(200)
        assert res2.json()["status"] == "ok"
        assert res2.json()["checks"]["ml"] == "ok"


async def test_readiness_check_timeout_and_exception_never_leak_details() -> None:
    def _reg(r: Registrar) -> None:
        async def _slow() -> str:
            await asyncio.sleep(5.0)
            return "ok"

        def _boom() -> str:
            raise RuntimeError("secret-internal-dsn-password")

        r.readiness_check("slow", _slow)
        r.readiness_check("boom", _boom)

    app = _app(_reg)
    async with app:
        resp = await build_readiness_response(app, timeout=0.05)
    assert resp.status == 503
    body = resp.body.decode("utf-8")
    assert "secret-internal-dsn-password" not in body
    assert '"slow":"error"' in body.replace(" ", "")
    assert '"boom":"error"' in body.replace(" ", "")


def test_readiness_check_boot_validation() -> None:
    with pytest.raises(StartupError, match="non-empty string"):
        _app(lambda r: r.readiness_check("  ", lambda: True))
    with pytest.raises(StartupError, match="reserved"):
        _app(lambda r: r.readiness_check("db", lambda: True))
    with pytest.raises(StartupError, match="Duplicate readiness_check"):

        def _dup(r: Registrar) -> None:
            r.readiness_check("ml", lambda: True)
            r.readiness_check("ml", lambda: True)

        _app(_dup)
    with pytest.raises(StartupError, match="must be callable"):
        _app(lambda r: r.readiness_check("ml", "not-callable"))


async def test_public_fake_and_track_exports() -> None:
    assert issubclass(InstalledFake, Fake)

    class _DummyFake(Fake):
        reads = ("seen",)

        def __init__(self) -> None:
            self.installed = False
            self._seen: list[str] = []

        @property
        def seen(self) -> list[str]:
            return self._seen

        def _install(self) -> None:
            self.installed = True

        def _uninstall(self) -> None:
            self.installed = False

    app = App(Options(env=read_testing_env()))
    async with TestClient(app) as client:
        fake = track(client, _DummyFake(), "fake_dummy")
        with pytest.raises(RuntimeError):
            _ = fake.seen
        with fake:
            assert fake.installed is True
            assert fake.seen == []
        assert fake.installed is False
