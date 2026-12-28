"""Tests for PR A v0.2.0 bug fixes, config polish, workflow queue persistence, and search splits."""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from karu import App, MetricsConfig, OpenAPIConfig, Options, StartupError
from karu._internal.json import SecretStr
from karu.config import MetricsEnvConfig, OpenAPIEnvConfig, from_env
from karu.config.env import read_testing_env
from karu.queue.drivers_local import MemoryDriver
from karu.search import (
    DatabaseSearchEngine,
    MemorySearchEngine,
    NullSearchEngine,
    PgVectorSearchEngine,
    SearchQuery,
    search_documents_migration,
)
from karu.search.engines import (
    DatabaseSearchEngine as FacadeDatabaseSearchEngine,
)
from karu.search.engines import (
    MemorySearchEngine as FacadeMemorySearchEngine,
)
from karu.search.engines import (
    NullSearchEngine as FacadeNullSearchEngine,
)
from karu.search.engines import (
    PgVectorSearchEngine as FacadePgVectorSearchEngine,
)
from karu.search.engines_db import DatabaseSearchEngine as SplitDatabaseSearchEngine
from karu.search.engines_memory import (
    MemorySearchEngine as SplitMemorySearchEngine,
)
from karu.search.engines_memory import (
    NullSearchEngine as SplitNullSearchEngine,
)
from karu.search.engines_pgvector import PgVectorSearchEngine as SplitPgVectorSearchEngine
from karu.testing import TestClient
from karu.workflow import DatabaseWorkflowStore, Workflow, WorkflowContext, workflows_migration

REPO_ROOT = Path(__file__).resolve().parents[2]


# --- 1. the live clients: default /ws & byte-identity ---


def test_live_transport_default_ws_and_template_parity() -> None:
    starter_lib = REPO_ROOT / "starter" / "resources" / "js" / "lib"
    template_lib = (
        REPO_ROOT / "packages" / "karu" / "src" / "karu" / "_starter_template"
    ) / "resources/js/lib"
    for name in ("karuLive.ts", "karuSocket.ts", "karuChannels.ts"):
        assert (starter_lib / name).read_bytes() == (template_lib / name).read_bytes(), name
    text = (starter_lib / "karuSocket.ts").read_text(encoding="utf-8")
    assert 'url = "/ws"' in text
    assert 'url = "/app"' not in text


# --- 5. METRICS_* & OPENAPI_* env wiring + MetricsConfig.auth_token SecretStr ---


async def test_metrics_and_openapi_env_wiring_and_secret_redaction() -> None:
    mc_str = MetricsConfig(auth_token="my-plain-token")
    assert isinstance(mc_str.auth_token, SecretStr)
    assert mc_str.auth_token.get_secret_value() == "my-plain-token"
    assert "my-plain-token" not in repr(mc_str)
    assert "my-plain-token" not in str(mc_str.auth_token)

    mc_sec = MetricsConfig(auth_token=SecretStr("my-sec-token"))
    assert isinstance(mc_sec.auth_token, SecretStr)
    assert mc_sec.auth_token.get_secret_value() == "my-sec-token"

    with pytest.raises(ValueError, match="auth_token"):
        MetricsConfig(auth_token=SecretStr("   "))

    with pytest.raises(StartupError, match="auth_token"):
        App(
            Options(
                env=read_testing_env(
                    {
                        "METRICS_ENABLED": "true",
                        "METRICS_AUTH_TOKEN": "   ",
                    }
                )
            )
        )

    env = read_testing_env(
        {
            "METRICS_ENABLED": "true",
            "METRICS_AUTH_TOKEN": "scrape-secret-123",
            "OPENAPI_ENABLED": "true",
        }
    )
    cfg = from_env(env)
    assert isinstance(cfg.metrics, MetricsEnvConfig)
    assert isinstance(cfg.openapi, OpenAPIEnvConfig)
    assert "scrape-secret-123" not in repr(cfg.metrics)

    app = App(
        Options(
            env=env,
            configure=lambda c, _: dataclasses.replace(
                c,
                metrics=dataclasses.replace(c.metrics, path="/internal/metrics"),
                openapi=dataclasses.replace(
                    c.openapi,
                    title="Env Demo API",
                    version="2.4.0",
                    path="/spec.json",
                    docs_path="/swagger",
                    scalar_path=None,
                ),
            ),
        )
    )
    try:
        assert app.metrics is not None
        assert app.config.openapi.scalar_path is None
        async with TestClient(app) as client:
            assert (await client.get("/internal/metrics")).status_code == 401
            ok_m = await client.get(
                "/internal/metrics", headers={"Authorization": "Bearer scrape-secret-123"}
            )
            assert ok_m.status_code == 200

            spec = await client.get("/spec.json")
            assert spec.status_code == 200
            body = spec.json()
            assert body["info"]["title"] == "Env Demo API"
            assert body["info"]["version"] == "2.4.0"

            assert (await client.get("/swagger")).status_code == 200
            assert (await client.get("/scalar")).status_code == 404
    finally:
        await app.close()

    # Explicit Options(...) takes precedence over env
    app_disabled = App(
        Options(
            env=env,
            metrics=MetricsConfig(enabled=False),
            openapi=OpenAPIConfig(enabled=False),
        )
    )
    try:
        assert app_disabled.metrics is None
        async with TestClient(app_disabled) as client:
            assert (await client.get("/internal/metrics")).status_code == 404
            assert (await client.get("/spec.json")).status_code == 404
    finally:
        await app_disabled.close()


# --- 6. Workflow per-run queue persistence across sleep/signal/retry ---


@pytest.mark.parametrize("store_mode", ["memory", "database"])
async def test_workflow_per_run_queue_preserved_across_resume_paths(
    tmp_path: Path, store_mode: str
) -> None:
    class _SleepAndSignalWorkflow(Workflow):
        name = "test.queue_persist"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> dict[str, Any]:
            del payload
            await ctx.sleep(timedelta(seconds=30))
            sig = await ctx.wait_for_signal("approved")
            return {"approved": sig}

    class _ChildWorkflow(Workflow):
        name = "test.queue_persist_child"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> dict[str, Any]:
            del ctx
            return {"child_echo": payload.get("v")}

    class _ParentWorkflow(Workflow):
        name = "test.queue_persist_parent"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> dict[str, Any]:
            res = await ctx.child(_ChildWorkflow, {"v": payload.get("v")}, queue="child_q")
            return {"from_child": res}

    class _FailOnceWorkflow(Workflow):
        name = "test.queue_persist_retry"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> dict[str, Any]:
            del ctx
            if payload.get("boom"):
                raise RuntimeError("boom")
            return {"ok": True}

    from karu._internal.clock import FrozenClock

    clock = FrozenClock()
    clock.freeze()
    mem_queue = MemoryDriver(clock=clock)
    env_overrides: dict[str, str] = {
        "QUEUE_DRIVER": "memory",
        "WORKFLOW_QUEUE": "workflows",
    }
    migrations: tuple[Any, ...] = ()
    if store_mode == "database":
        db_path = tmp_path / "wf_queue.db"
        env_overrides["DB_URL"] = f"sqlite+aiosqlite:///{db_path}"
        env_overrides["WORKFLOW_STORE"] = "database"
        migrations = (workflows_migration(),)

    app = App(
        Options(
            env=read_testing_env(env_overrides),
            migrations=migrations,
            queue_connections={"memory": mem_queue},
            workflows=(
                _SleepAndSignalWorkflow,
                _ChildWorkflow,
                _ParentWorkflow,
                _FailOnceWorkflow,
            ),
        )
    )
    app.set_clock(clock)
    try:
        async with app.scope():
            if store_mode == "database":
                assert isinstance(app.workflows.store, DatabaseWorkflowStore)
                await app.migrator().run()

            rid = await app.workflows.start(_SleepAndSignalWorkflow, {}, queue="priority")
            run = await app.workflows.status(rid)
            assert run.queue == "priority"
            assert await mem_queue.size("priority") == 1
            assert await mem_queue.size("workflows") == 0

            # Pop initial turn and run -> suspends on sleep, re-enqueues on "priority"
            popped1 = await mem_queue.pop(("priority",))
            assert popped1 is not None
            await mem_queue.ack(popped1[0])
            await app.workflows.run_once(rid)
            assert (await app.workflows.status(rid)).status == "waiting"
            assert await mem_queue.size("priority") == 1
            assert await mem_queue.size("workflows") == 0

            # Advance past sleep and run -> suspends on wait_for_signal
            clock.travel(timedelta(seconds=60))
            popped2 = await mem_queue.pop(("priority",))
            assert popped2 is not None
            await mem_queue.ack(popped2[0])
            await app.workflows.run_once(rid)
            assert (await app.workflows.status(rid)).waiting_signal == "approved"
            assert await mem_queue.size("priority") == 0

            # Signal wakes workflow on "priority" (not "workflows" or "default")
            await app.workflows.signal(rid, "approved", {"by": "alice"})
            assert await mem_queue.size("priority") == 1
            assert await mem_queue.size("workflows") == 0

            popped3 = await mem_queue.pop(("priority",))
            assert popped3 is not None
            await mem_queue.ack(popped3[0])
            done = await app.workflows.run_once(rid)
            assert done is not None
            assert done.status == "completed"
            assert done.result == {"approved": {"by": "alice"}}

            # Retry preserves per-run queue
            rid_fail = await app.workflows.start(_FailOnceWorkflow, {"boom": True}, queue="vip")
            popped_f = await mem_queue.pop(("vip",))
            assert popped_f is not None
            await mem_queue.ack(popped_f[0])
            failed = await app.workflows.run_once(rid_fail)
            assert failed is not None
            assert failed.status == "failed"

            await app.workflows.retry(rid_fail)
            assert await mem_queue.size("vip") == 1
            assert await mem_queue.size("workflows") == 0

            # Parent/child wakeup preserves parent's per-run queue
            parent_id = await app.workflows.start(_ParentWorkflow, {"v": 7}, queue="parent_q")
            popped_p1 = await mem_queue.pop(("parent_q",))
            assert popped_p1 is not None
            await mem_queue.ack(popped_p1[0])
            await app.workflows.run_once(parent_id)
            assert (await app.workflows.status(parent_id)).status == "waiting"
            assert await mem_queue.size("child_q") == 1
            assert await mem_queue.size("parent_q") == 0

            popped_c = await mem_queue.pop(("child_q",))
            assert popped_c is not None
            await mem_queue.ack(popped_c[0])
            child_rid = popped_c[1].payload["run_id"]
            child_done = await app.workflows.run_once(child_rid)
            assert child_done is not None
            assert child_done.status == "completed"
            assert await mem_queue.size("parent_q") == 1
            assert await mem_queue.size("workflows") == 0

            popped_p2 = await mem_queue.pop(("parent_q",))
            assert popped_p2 is not None
            await mem_queue.ack(popped_p2[0])
            parent_done = await app.workflows.run_once(parent_id)
            assert parent_done is not None
            assert parent_done.status == "completed"
            assert parent_done.result == {"from_child": {"child_echo": 7}}
    finally:
        await app.close()


# --- 7. App.close() clears all lazy caches ---


async def test_app_close_clears_all_lazy_caches() -> None:
    app = App(Options(env=read_testing_env()))
    old_features = app.features
    old_storage = app.storage
    old_rate_limiter = app.rate_limiter
    old_social = app.social
    old_views = app.views
    old_vite = app.vite
    old_inertia = app.inertia

    cache_attrs = (
        "_features",
        "_storage",
        "_rate_limiter",
        "_social",
        "_views",
        "_vite",
        "_inertia",
    )
    for attr in cache_attrs:
        assert getattr(app, attr) is not None

    await app.close()

    for attr in cache_attrs:
        assert getattr(app, attr) is None

    try:
        assert app.features is not old_features
        assert app.storage is not old_storage
        assert app.rate_limiter is not old_rate_limiter
        assert app.social is not old_social
        assert app.views is not old_views
        assert app.vite is not old_vite
        assert app.inertia is not old_inertia
    finally:
        await app.close()


# --- 8. DatabaseSearchEngine SQL pagination pushdown & split re-exports ---


async def test_database_search_sql_pagination_pushdown_and_split_exports(tmp_path: Path) -> None:
    assert DatabaseSearchEngine is FacadeDatabaseSearchEngine is SplitDatabaseSearchEngine
    assert MemorySearchEngine is FacadeMemorySearchEngine is SplitMemorySearchEngine
    assert NullSearchEngine is FacadeNullSearchEngine is SplitNullSearchEngine
    assert PgVectorSearchEngine is FacadePgVectorSearchEngine is SplitPgVectorSearchEngine

    executed_sql: list[str] = []

    def _capture_query(event: Any) -> None:
        executed_sql.append(str(event.sql))

    db_path = tmp_path / "search_pushdown.db"
    app = App(
        Options(
            env=read_testing_env(
                {
                    "DB_URL": f"sqlite+aiosqlite:///{db_path}",
                    "SEARCH_DRIVER": "database",
                }
            ),
            migrations=(search_documents_migration(),),
            query_listeners=(_capture_query,),
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()
            engine = app.search.engine
            assert isinstance(engine, DatabaseSearchEngine)
            await engine.upsert(
                "articles",
                [
                    {"id": "1", "title": "Alpha", "tag": "news", "updated_at": "2024-01-01"},
                    {"id": "2", "title": "Beta", "tag": "news", "updated_at": "2025-01-01"},
                    {"id": "3", "title": "Gamma", "tag": "news", "updated_at": "2023-01-01"},
                    {"id": "4", "title": "Delta", "tag": "news", "updated_at": "2026-01-01"},
                ],
            )
            executed_sql.clear()
            res = await engine.search(
                SearchQuery(
                    "articles",
                    limit=2,
                    page=2,
                )
            )
            assert [h.id for h in res.hits] == ["3", "4"]
            assert res.total == 4
            assert any("LIMIT" in sql.upper() and "OFFSET" in sql.upper() for sql in executed_sql)

            # Custom order_by (e.g. document-field updated_at) must sort by payload consistently
            res_unfiltered = await engine.search(
                SearchQuery(
                    "articles",
                    limit=4,
                    page=1,
                    order_by=(("updated_at", "desc"),),
                )
            )
            res_filtered = await engine.search(
                SearchQuery(
                    "articles",
                    limit=4,
                    page=1,
                    filters={"tag": "news"},
                    order_by=(("updated_at", "desc"),),
                )
            )
            assert [h.id for h in res_unfiltered.hits] == ["4", "2", "1", "3"]
            assert [h.id for h in res_filtered.hits] == ["4", "2", "1", "3"]
    finally:
        await app.close()
