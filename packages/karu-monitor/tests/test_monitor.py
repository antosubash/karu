"""Feature tests for watchers, UI, runtime settings, access control, and commands."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from karu import Options, Routes, db
from karu.auth import Authenticatable
from karu.crypt import generate_key
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Request, Response, text

from karu_monitor import (
    MONITOR_IGNORED_PATHS,
    MONITOR_N_PLUS_ONE_THRESHOLD,
    MONITOR_RECORDING,
    MONITOR_SAMPLE_RATE,
    MONITOR_WATCH_QUERIES,
    MonitorPackage,
)
from karu_monitor.store import entries_in_batch, list_entries, list_exception_groups


@dataclass(slots=True)
class FakeUser(Authenticatable):
    id: int
    is_admin: bool = False

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return ""

    def remember_token(self) -> str:
        return ""

    def set_remember_token(self, token: str | None) -> None:
        del token


def _demo_routes(router: Router) -> None:
    async def home(_request: Request) -> Response:
        await db.select("SELECT 1 AS ok")
        return text("hello")

    async def n_plus_one(_request: Request) -> Response:
        for i in range(6):
            await db.select("SELECT :val AS item", {"val": i})
        return text("many")

    async def boom(_request: Request) -> Response:
        raise RuntimeError("kaboom secret_token=xyz999")

    router.get("/home", home).name("home")
    router.get("/n-plus-one", n_plus_one).name("n_plus_one")
    router.get("/boom", boom).name("boom")


async def test_records_requests_queries_n_plus_one_and_exceptions() -> None:
    async with (
        TestClient(
            Options(
                routes=Routes(web=_demo_routes),
                packages=(MonitorPackage(),),
            ),
            env={"APP_ENV": "local"},
        ) as client,
        client.refresh_database(),
    ):
        (await client.get("/home")).assert_ok()
        (await client.get("/n-plus-one")).assert_ok()
        (await client.get("/boom")).assert_status(500)
        (await client.get("/boom")).assert_status(500)

        async with client.app.scope():
            reqs = await list_entries("request")
            queries = await list_entries("query")
            n1_queries = await list_entries("query", tag="n+1")
            exc_groups = await list_exception_groups()

        assert len(reqs) == 4
        assert len(queries) >= 7
        assert len(n1_queries) == 6
        assert len(exc_groups) == 1
        assert exc_groups[0].count == 2

        # Verify exception correlates to the same batch_id as its parent /boom request
        boom_req = next(r for r in reqs if r.summary == "GET /boom")
        async with client.app.scope():
            batch_entries = await entries_in_batch(boom_req.batch_id)
        batch_types = [e.type for e in batch_entries]
        assert "request" in batch_types
        assert "exception" in batch_types
        exc_entry = next(e for e in batch_entries if e.type == "exception")
        assert "xyz999" not in str(exc_entry.content)
        assert "xyz999" not in exc_entry.summary

        # Visiting the monitor UI renders correlated views and does NOT record itself
        (await client.get("/monitor")).assert_ok().assert_see_text("Overview")
        (await client.get("/monitor/requests")).assert_ok().assert_see_text("GET /home")
        (await client.get(f"/monitor/requests/{boom_req.id}")).assert_ok().assert_see_text(
            "Exceptions in this Request"
        )
        (await client.get("/monitor/queries?tag=n%2B1")).assert_ok().assert_see_text("SELECT")
        (await client.get("/monitor/exceptions")).assert_ok().assert_see_text("RuntimeError")
        (await client.get(f"/monitor/exceptions/{exc_entry.id}")).assert_ok().assert_see_text(
            "Stack Trace"
        )

        async with client.app.scope():
            reqs_after = await list_entries("request")
        assert len(reqs_after) == 4


async def test_runtime_settings_ui_and_live_behavior() -> None:
    import re

    async with (
        TestClient(
            Options(
                routes=Routes(web=_demo_routes),
                packages=(MonitorPackage(),),
            ),
            env={"APP_ENV": "local"},
        ) as client,
        client.refresh_database(),
    ):
        # Open /monitor/settings and verify runtime settings appear
        settings_page = await client.get("/monitor/settings")
        settings_page.assert_ok().assert_see_text("monitor.recording")
        settings_page.assert_see_text("monitor.watch_queries")
        match = re.search(r'name="_token"\s+value="([^"]+)"', settings_page.text)
        assert match is not None
        csrf = match.group(1)

        # Disable query watcher at runtime via POST /monitor/settings/{key}
        res = await client.post(
            f"/monitor/settings/{MONITOR_WATCH_QUERIES.key}",
            data={"_token": csrf, "value": "false"},
        )
        res.assert_status(303)

        (await client.get("/home")).assert_ok()
        async with client.app.scope():
            assert len(await list_entries("request")) == 1
            assert len(await list_entries("query")) == 0

        # Pause recording via quick toggle button
        (await client.post("/monitor/settings/recording", data={"_token": csrf})).assert_status(303)
        (await client.get("/home")).assert_ok()
        async with client.app.scope():
            assert len(await list_entries("request")) == 1

        # Resume recording and set sample_rate=0.0 -> normal skipped, errors still recorded
        (await client.post("/monitor/settings/recording", data={"_token": csrf})).assert_status(303)
        (
            await client.post(
                f"/monitor/settings/{MONITOR_SAMPLE_RATE.key}",
                data={"_token": csrf, "value": "0.0"},
            )
        ).assert_status(303)

        (await client.get("/home")).assert_ok()
        (await client.get("/boom")).assert_status(500)
        async with client.app.scope():
            reqs = await list_entries("request")
        assert len(reqs) == 2  # initial /home + /boom (second /home sampled out)

        # Reset sample_rate back to default and ignore /home via runtime setting
        (
            await client.post(
                f"/monitor/settings/{MONITOR_SAMPLE_RATE.key}/reset",
                data={"_token": csrf},
            )
        ).assert_status(303)
        (
            await client.post(
                f"/monitor/settings/{MONITOR_IGNORED_PATHS.key}",
                data={"_token": csrf, "value": "/up,/ready,/metrics,/home"},
            )
        ).assert_status(303)
        (await client.get("/home")).assert_ok()
        async with client.app.scope():
            assert len(await list_entries("request")) == 2

        # Validation error flashes cleanly without crashing
        bad = await client.post(
            f"/monitor/settings/{MONITOR_N_PLUS_ONE_THRESHOLD.key}",
            data={"_token": csrf, "value": "1"},
        )
        bad.assert_status(303)

        # Clear all entries from UI
        (await client.post("/monitor/settings/clear", data={"_token": csrf})).assert_status(303)
        async with client.app.scope():
            assert len(await list_entries("request")) == 0


async def test_access_control_fail_closed_outside_local() -> None:
    prod_env = {"APP_ENV": "production", "APP_KEY": generate_key()}

    # No can_view in production -> 403 for everyone
    async with (
        TestClient(
            Options(
                routes=Routes(web=_demo_routes),
                packages=(MonitorPackage(),),
            ),
            env=prod_env,
        ) as client,
        client.refresh_database(),
    ):
        (await client.get("/monitor")).assert_status(403)

    # Explicit can_view -> 401 guest, 403 non-admin, 200 admin
    async with (
        TestClient(
            Options(
                routes=Routes(web=_demo_routes),
                packages=(MonitorPackage(can_view=lambda u: getattr(u, "is_admin", False)),),
            ),
            env=prod_env,
        ) as client,
        client.refresh_database(),
    ):
        (await client.get("/monitor")).assert_status(401)
        (await client.acting_as(FakeUser(id=1, is_admin=False)).get("/monitor")).assert_status(403)
        (await client.acting_as(FakeUser(id=2, is_admin=True)).get("/monitor")).assert_ok()


async def test_cli_commands_pause_resume_prune_and_clear() -> None:
    async with (
        TestClient(
            Options(
                routes=Routes(web=_demo_routes),
                packages=(MonitorPackage(),),
            ),
            env={"APP_ENV": "local"},
        ) as client,
        client.refresh_database(),
    ):
        (await client.get("/home")).assert_ok()

        # Pause & resume commands flip monitor.recording
        assert (await client.command().run("monitor:pause")).exit_code == 0
        async with client.app.scope():
            assert await client.app.settings.get(MONITOR_RECORDING) is False
        assert (await client.command().run("monitor:resume")).exit_code == 0
        async with client.app.scope():
            assert await client.app.settings.get(MONITOR_RECORDING) is True

        # Travel forward 25 hours and prune (default 24h retention)
        client.travel(timedelta(hours=25))
        assert (await client.command().run("monitor:prune")).exit_code == 0
        async with client.app.scope():
            assert len(await list_entries("request")) == 0

        # Record again then clear via CLI
        (await client.get("/home")).assert_ok()
        assert (await client.command().run("monitor:clear")).exit_code == 0
        async with client.app.scope():
            assert len(await list_entries("request")) == 0


async def test_sequential_scopes_create_fresh_batches() -> None:
    async with (
        TestClient(
            Options(
                routes=Routes(web=_demo_routes),
                packages=(MonitorPackage(),),
            ),
            env={"APP_ENV": "local"},
        ) as client,
        client.refresh_database(),
    ):
        async with client.app.scope():
            await db.select("SELECT 11 AS first_val")
        async with client.app.scope():
            await db.select("SELECT 22 AS second_val")

        async with client.app.scope():
            queries = await list_entries("query")
        assert len(queries) == 2
        assert queries[0].batch_id != queries[1].batch_id


async def test_monitor_builder_tag_with() -> None:
    from karu import Registrar, builder

    from karu_monitor import MonitorBuilder

    class CustomTaggerPackage:
        def register(self, r: Registrar) -> None:
            builder(r, MonitorBuilder).tag_with(lambda _entry: ["tenant:acme"])

    async with (
        TestClient(
            Options(
                routes=Routes(web=_demo_routes),
                packages=(MonitorPackage(), CustomTaggerPackage()),
            ),
            env={"APP_ENV": "local"},
        ) as client,
        client.refresh_database(),
    ):
        (await client.get("/home")).assert_ok()
        async with client.app.scope():
            tagged = await list_entries("request", tag="tenant:acme")
        assert len(tagged) == 1


async def test_exception_on_ignored_monitor_route_is_not_recorded() -> None:
    def routes_with_monitor_boom(router: Router) -> None:
        async def monitor_boom(_request: Request) -> Response:
            raise RuntimeError("monitor internal boom")

        router.get("/monitor/internal-boom", monitor_boom).name("monitor_boom")

    async with (
        TestClient(
            Options(
                routes=Routes(web=routes_with_monitor_boom),
                packages=(MonitorPackage(),),
            ),
            env={"APP_ENV": "local"},
        ) as client,
        client.refresh_database(),
    ):
        (await client.get("/monitor/internal-boom")).assert_status(500)
        async with client.app.scope():
            assert len(await list_entries("request")) == 0
            assert len(await list_entries("exception")) == 0
