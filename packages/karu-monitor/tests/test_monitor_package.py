"""Package contract and isolation tests for ``karu-monitor``."""

from __future__ import annotations

from karu import Options, Routes, db
from karu.routing import Router
from karu.testing import TestClient
from karu.testing.contracts import contract_package
from karu.web import Request, Response, text

from karu_monitor import MonitorPackage
from karu_monitor.store import list_entries


async def test_package_contract() -> None:
    await contract_package(MonitorPackage())


async def test_monitor_disabled_via_env_mounts_no_routes() -> None:
    def web_routes(router: Router) -> None:
        async def ping(_request: Request) -> Response:
            return text("pong")

        router.get("/ping", ping).name("ping")

    async with (
        TestClient(
            Options(
                routes=Routes(web=web_routes),
                packages=(MonitorPackage(),),
            ),
            env={"APP_ENV": "local", "MONITOR_ENABLED": "false"},
        ) as client,
        client.refresh_database(),
    ):
        (await client.get("/ping")).assert_ok()
        (await client.get("/monitor")).assert_not_found()


async def test_two_apps_remain_isolated() -> None:
    def make_options(label: str) -> Options:
        def web_routes(router: Router) -> None:
            async def hit(_request: Request) -> Response:
                await db.select("SELECT 1 AS n")
                return text(label)

            router.get(f"/{label}", hit).name(label)

        return Options(
            routes=Routes(web=web_routes),
            packages=(MonitorPackage(),),
        )

    async with (
        TestClient(make_options("alpha"), env={"APP_ENV": "local"}) as alpha,
        TestClient(make_options("beta"), env={"APP_ENV": "local"}) as beta,
        alpha.refresh_database(),
        beta.refresh_database(),
    ):
        (await alpha.get("/alpha")).assert_ok()
        (await beta.get("/beta")).assert_ok()

        async with alpha.app.scope():
            alpha_reqs = await list_entries("request")
        async with beta.app.scope():
            beta_reqs = await list_entries("request")

        assert [r.summary for r in alpha_reqs] == ["GET /alpha"]
        assert [r.summary for r in beta_reqs] == ["GET /beta"]
