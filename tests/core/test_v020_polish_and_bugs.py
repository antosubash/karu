"""Tests for PR A v0.2.0 bug fixes, config polish, workflow queue persistence, and search splits."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from karu import App, MetricsConfig, OpenAPIConfig, Options, Routes, StartupError
from karu._internal.json import SecretStr
from karu.config import MetricsEnvConfig, OpenAPIEnvConfig, from_env
from karu.config.env import read_testing_env
from karu.mail.ses import SESTransport
from karu.queue.drivers_local import MemoryDriver
from karu.queue.sqs import SQSDriver
from karu.search import (
    DatabaseSearchEngine,
    MeilisearchEngine,
    MemorySearchEngine,
    NullSearchEngine,
    PgVectorSearchEngine,
    SearchQuery,
    TurbopufferEngine,
    TypesenseEngine,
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
from karu.search.engines_meilisearch import MeilisearchEngine as SplitMeilisearchEngine
from karu.search.engines_memory import (
    MemorySearchEngine as SplitMemorySearchEngine,
)
from karu.search.engines_memory import (
    NullSearchEngine as SplitNullSearchEngine,
)
from karu.search.engines_pgvector import PgVectorSearchEngine as SplitPgVectorSearchEngine
from karu.search.engines_turbopuffer import TurbopufferEngine as SplitTurbopufferEngine
from karu.search.engines_typesense import TypesenseEngine as SplitTypesenseEngine
from karu.search.http_engines import (
    MeilisearchEngine as FacadeMeilisearchEngine,
)
from karu.search.http_engines import (
    TurbopufferEngine as FacadeTurbopufferEngine,
)
from karu.search.http_engines import (
    TypesenseEngine as FacadeTypesenseEngine,
)
from karu.slack import VerifySlackSignature, sign_slack_request
from karu.testing import HttpFake, TestClient
from karu.web import Request, Response
from karu.web import json as json_response
from karu.workflow import DatabaseWorkflowStore, Workflow, WorkflowContext, workflows_migration

REPO_ROOT = Path(__file__).resolve().parents[2]


# --- 1. useLiveProps.ts default /ws & byte-identity ---


def test_use_live_props_default_ws_and_template_parity() -> None:
    starter_hook = REPO_ROOT / "starter" / "resources" / "js" / "hooks" / "useLiveProps.ts"
    template_hook = (
        REPO_ROOT
        / "packages"
        / "karu"
        / "src"
        / "karu"
        / "_starter_template"
        / "resources"
        / "js"
        / "hooks"
        / "useLiveProps.ts"
    )
    starter_bytes = starter_hook.read_bytes()
    assert starter_bytes == template_hook.read_bytes()
    text = starter_bytes.decode("utf-8")
    assert 'url = "/ws"' in text
    assert 'url = "/app"' not in text


# --- 2. VerifySlackSignature config fallback ---


async def test_verify_slack_signature_config_fallback() -> None:
    async def ok_handler(r: Request) -> Response:
        del r
        return json_response({"ok": True})

    def web(router: Any) -> None:
        router.middleware(VerifySlackSignature()).group(
            lambda rt: rt.post("/slack/events", ok_handler)
        )
        router.middleware(VerifySlackSignature("explicit-secret")).group(
            lambda rt: rt.post("/slack/explicit", ok_handler)
        )

    # Configured SLACK_SIGNING_SECRET -> VerifySlackSignature() resolves from app.config
    app = App(
        Options(
            env=read_testing_env({"SLACK_SIGNING_SECRET": "env-slack-secret"}),
            routes=Routes(web=web),
        )
    )
    try:
        async with TestClient(app) as client:
            ts = str(int(app.clock.now().timestamp()))
            body = b'{"type":"url_verification"}'
            sig = sign_slack_request("env-slack-secret", ts, body)
            ok = await client.post(
                "/slack/events",
                content=body,
                headers={"X-Slack-Signature": sig, "X-Slack-Request-Timestamp": ts},
            )
            assert ok.status_code == 200

            bad = await client.post(
                "/slack/events",
                content=body,
                headers={"X-Slack-Signature": "v0=deadbeef", "X-Slack-Request-Timestamp": ts},
            )
            assert bad.status_code == 401
            assert bad.headers.get("x-karu-reason") == "slack-signature-mismatch"

            # Explicit secret overrides env secret
            explicit_sig = sign_slack_request("explicit-secret", ts, body)
            res_exp = await client.post(
                "/slack/explicit",
                content=body,
                headers={"X-Slack-Signature": explicit_sig, "X-Slack-Request-Timestamp": ts},
            )
            assert res_exp.status_code == 200
    finally:
        await app.close()

    # Missing SLACK_SIGNING_SECRET -> fails closed with 401 slack-signature-missing-secret
    app_no_secret = App(Options(env=read_testing_env(), routes=Routes(web=web)))
    try:
        async with TestClient(app_no_secret) as client:
            res = await client.post("/slack/events", content=b"{}")
            assert res.status_code == 401
            assert res.headers.get("x-karu-reason") == "slack-signature-missing-secret"
    finally:
        await app_no_secret.close()


# --- 3. TurbopufferEngine filter validation & pagination ---


async def test_turbopuffer_filter_validation_and_pagination() -> None:
    from karu._internal.json import decode_json

    engine = TurbopufferEngine(api_key="tp-test-key", region="gcp-us-central1")
    with HttpFake() as fake:
        fake.fake(
            "https://gcp-us-central1.turbopuffer.com/v2/namespaces/docs/query",
            HttpFake.response(
                {
                    "rows": [
                        {"id": "1", "title": "First", "$dist": 0.1},
                        {"id": "2", "title": "Second", "$dist": 0.2},
                        {"id": "3", "title": "Third", "$dist": 0.3},
                        {"id": "4", "title": "Fourth", "$dist": 0.4},
                    ]
                }
            ),
        )
        with pytest.raises(ValueError, match="Invalid search filter field name"):
            await engine.search(SearchQuery("docs", query="hello", filters={"bad field; --": "x"}))
        with pytest.raises(ValueError, match="Invalid search filter field name"):
            await engine.search(SearchQuery("docs", query="hello", filters={"$or": "x"}))

        result = await engine.search(
            SearchQuery(
                "docs",
                query="hello",
                filters={"status": "published"},
                limit=2,
                page=2,
            )
        )
        reqs = fake.recorded()
    assert len(reqs) == 1
    body = decode_json(reqs[0][0].content)
    assert body["top_k"] == 4
    assert body["filters"] == ["status", "Eq", "published"]
    assert [h.id for h in result.hits] == ["3", "4"]
    assert result.total == 4
    assert result.page == 2
    assert result.per_page == 2


# --- 4. Local dev allow_http toggles ---


async def test_allow_http_env_toggles_for_sqs_ses_and_search() -> None:
    # Default allow_http=False rejects http:// endpoints at boot
    for overrides in (
        {
            "QUEUE_DRIVER": "sqs",
            "SQS_ENDPOINT": "http://127.0.0.1:4566",
            "SQS_QUEUE_URL": "http://127.0.0.1:4566/000000000000/jobs",
            "AWS_ACCESS_KEY_ID": "test",
            "AWS_SECRET_ACCESS_KEY": "test",
        },
        {
            "MAIL_MAILER": "ses",
            "AWS_SES_ENDPOINT": "http://127.0.0.1:4566",
            "AWS_ACCESS_KEY_ID": "test",
            "AWS_SECRET_ACCESS_KEY": "test",
        },
        {
            "SEARCH_DRIVER": "meilisearch",
            "MEILISEARCH_HOST": "http://127.0.0.1:7700",
        },
        {
            "SEARCH_DRIVER": "typesense",
            "TYPESENSE_HOST": "http://127.0.0.1:8108",
            "TYPESENSE_KEY": "ts-key",
        },
    ):
        with pytest.raises(StartupError, match="https://"):
            App(Options(env=read_testing_env(overrides)))

    # With *_ALLOW_HTTP=true, all local http:// endpoints boot and wire cleanly
    env = read_testing_env(
        {
            "QUEUE_DRIVER": "sqs",
            "SQS_ENDPOINT": "http://127.0.0.1:4566",
            "SQS_QUEUE_URL": "http://127.0.0.1:4566/000000000000/jobs",
            "SQS_ALLOW_HTTP": "true",
            "MAIL_MAILER": "ses",
            "AWS_SES_ENDPOINT": "http://127.0.0.1:4566",
            "AWS_SES_ALLOW_HTTP": "true",
            "AWS_ACCESS_KEY_ID": "test",
            "AWS_SECRET_ACCESS_KEY": "test",
            "SEARCH_DRIVER": "meilisearch",
            "MEILISEARCH_HOST": "http://127.0.0.1:7700",
            "SEARCH_ALLOW_HTTP": "true",
        }
    )
    app = App(Options(env=env))
    try:
        sqs_drv = app.queue.use("sqs")
        assert isinstance(sqs_drv, SQSDriver)
        assert sqs_drv.allow_http_for_testing is True
        assert sqs_drv.endpoint_url == "http://127.0.0.1:4566"

        ses_transport = app.mail._transports["ses"]
        assert isinstance(ses_transport, SESTransport)
        assert ses_transport.allow_http_for_testing is True
        assert ses_transport.endpoint.startswith("http://127.0.0.1:4566/")

        assert isinstance(app.search.engine, MeilisearchEngine)
        assert app.search.engine.allow_http_for_testing is True
        assert app.search.engine.base_url == "http://127.0.0.1:7700"
    finally:
        await app.close()

    ts_app = App(
        Options(
            env=read_testing_env(
                {
                    "SEARCH_DRIVER": "typesense",
                    "TYPESENSE_HOST": "http://127.0.0.1:8108",
                    "TYPESENSE_KEY": "ts-key",
                    "SEARCH_ALLOW_HTTP": "true",
                }
            )
        )
    )
    try:
        assert isinstance(ts_app.search.engine, TypesenseEngine)
        assert ts_app.search.engine.allow_http_for_testing is True
        assert ts_app.search.engine.base_url == "http://127.0.0.1:8108"
    finally:
        await ts_app.close()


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
            "METRICS_PATH": "/internal/metrics",
            "METRICS_AUTH_TOKEN": "scrape-secret-123",
            "OPENAPI_ENABLED": "true",
            "OPENAPI_TITLE": "Env Demo API",
            "OPENAPI_VERSION": "2.4.0",
            "OPENAPI_PATH": "/spec.json",
            "OPENAPI_DOCS_PATH": "/swagger",
            "OPENAPI_SCALAR_PATH": "",
        }
    )
    cfg = from_env(env)
    assert isinstance(cfg.metrics, MetricsEnvConfig)
    assert isinstance(cfg.openapi, OpenAPIEnvConfig)
    assert "scrape-secret-123" not in repr(cfg.metrics)
    assert cfg.openapi.scalar_path is None

    app = App(Options(env=env))
    try:
        assert app.metrics is not None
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
    assert MeilisearchEngine is FacadeMeilisearchEngine is SplitMeilisearchEngine
    assert TypesenseEngine is FacadeTypesenseEngine is SplitTypesenseEngine
    assert TurbopufferEngine is FacadeTurbopufferEngine is SplitTurbopufferEngine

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
