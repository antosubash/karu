"""Tests for v0.2.0 config/boot wiring, factory callables, and RequireFeature."""

from __future__ import annotations

import dataclasses
import tomllib
from pathlib import Path
from typing import Any

import pytest

import karu.cli as karu_cli
from karu import App, Options, Routes
from karu._internal.errors import StartupError
from karu._internal.protocols import NoOpTracer
from karu.auth.via import via
from karu.config import (
    FeaturesConfig,
    SearchConfig,
    WorkflowConfig,
    from_env,
)
from karu.config.env import read_testing_env
from karu.feature import (
    DatabaseFeatureStore,
    MemoryFeatureStore,
    RequireFeature,
    features_migration,
)
from karu.middleware import RequireFeature as MiddlewareRequireFeature
from karu.search.engines import (
    DatabaseSearchEngine,
    MemorySearchEngine,
    NullSearchEngine,
    PgVectorSearchEngine,
)
from karu.testing import TestClient
from karu.web import Request, Response, json_response
from karu.workflow import DatabaseWorkflowStore, workflows_migration


class _DummyUser:
    def __init__(self, user_id: int) -> None:
        self.id = user_id


class _SampleEvent:
    pass


# --- 1. Removed drivers ---


@pytest.mark.parametrize(
    ("key", "driver"),
    [
        ("QUEUE_DRIVER", "sqs"),
        ("MAIL_MAILER", "resend"),
        ("MAIL_MAILER", "ses"),
        ("SEARCH_DRIVER", "meilisearch"),
        ("SEARCH_DRIVER", "typesense"),
        ("SEARCH_DRIVER", "turbopuffer"),
    ],
)
def test_removed_outside_service_drivers_fail_at_boot(key: str, driver: str) -> None:
    with pytest.raises(StartupError, match=f"Unsupported {key}: '{driver}'"):
        App(Options(env=read_testing_env({key: driver})))


# --- 2. Factory callables, Database*Store(app), and v0.2.0 Config wiring ---


async def test_options_factory_callables_and_database_stores_with_app(tmp_path: Path) -> None:
    db_path = tmp_path / "v020_factories.db"
    seen: list[str] = []

    def make_feature_store(app: App) -> DatabaseFeatureStore:
        seen.append("feature")
        return DatabaseFeatureStore(app)

    def make_workflow_store(app: App) -> DatabaseWorkflowStore:
        seen.append("workflow")
        return DatabaseWorkflowStore(app)

    def make_search_engine(app: App) -> MemorySearchEngine:
        seen.append("search")
        assert isinstance(app, App)
        return MemorySearchEngine()

    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_path}"}),
            migrations=(features_migration(), workflows_migration()),
            feature_store=make_feature_store,
            workflow_store=make_workflow_store,
            search_engine=make_search_engine,
        )
    )
    try:
        # Factories are lazy until accessed
        assert seen == []
        async with app.scope():
            await app.migrator().run()
            await app.features.activate("beta")
            assert await app.features.active("beta") is True
            assert isinstance(app.workflows.store, DatabaseWorkflowStore)
            assert await app.workflows.list_runs() == []
            assert isinstance(app.search.engine, MemorySearchEngine)
        assert seen == ["feature", "workflow", "search"]
    finally:
        await app.close()


async def test_env_config_wiring_for_features_workflow_and_search(tmp_path: Path) -> None:
    db_path = tmp_path / "v020_env.db"
    env = read_testing_env(
        {
            "DB_URL": f"sqlite+aiosqlite:///{db_path}",
            "FEATURE_STORE": "database",
            "WORKFLOW_STORE": "database",
            "SEARCH_DRIVER": "memory",
            "TRACING_HEADERS": "Authorization=Bearer tok, X-Env=prod",
        }
    )
    cfg = from_env(env)
    assert isinstance(cfg.features, FeaturesConfig)
    assert isinstance(cfg.search, SearchConfig)
    assert isinstance(cfg.workflow, WorkflowConfig)
    assert cfg.tracing.sample_ratio == 1.0
    assert cfg.tracing.headers == {"Authorization": "Bearer tok", "X-Env": "prod"}
    assert cfg.search.queue == ""
    assert cfg.workflow.queue == ""

    app = App(
        Options(
            env=env,
            migrations=(features_migration(), workflows_migration()),
        )
    )
    try:
        assert isinstance(app.features.store, DatabaseFeatureStore)
        assert isinstance(app.workflows.store, DatabaseWorkflowStore)
        assert isinstance(app.search.engine, MemorySearchEngine)
    finally:
        await app.close()


async def test_env_wiring_for_all_search_drivers() -> None:
    cases: tuple[tuple[str, type[Any]], ...] = (
        ("database", DatabaseSearchEngine),
        ("pgvector", PgVectorSearchEngine),
        ("null", NullSearchEngine),
    )
    for driver, engine_cls in cases:
        app = App(Options(env=read_testing_env({"SEARCH_DRIVER": driver})))
        try:
            assert isinstance(app.search.engine, engine_cls)
        finally:
            await app.close()


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"FEATURE_STORE": "bogus"}, "FEATURE_STORE"),
        ({"WORKFLOW_STORE": "bogus"}, "WORKFLOW_STORE"),
        ({"SEARCH_DRIVER": "bogus"}, "SEARCH_DRIVER"),
        ({"TRACING_HEADERS": "malformed-header"}, "TRACING_HEADERS"),
    ],
)
def test_v020_boot_validation_rejects_invalid_configs(
    overrides: dict[str, str], match: str
) -> None:
    with pytest.raises(StartupError, match=match):
        App(Options(env=read_testing_env(overrides)))


def test_tracing_env_passes_sample_ratio_and_headers_to_otel_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[Any] = []

    class _FakeOTelTracer:
        @classmethod
        def from_config(cls, cfg: Any) -> Any:
            captured.append(cfg)
            return NoOpTracer()

    monkeypatch.setattr("karu.tracing.otel.OTelTracer", _FakeOTelTracer)
    env = read_testing_env(
        {
            "TRACING_ENABLED": "true",
            "TRACING_ENDPOINT": "https://otel.example.com/v1/traces",
            "TRACING_HEADERS": "x-api-key=secret123",
        }
    )
    app = App(
        Options(
            env=env,
            configure=lambda cfg, _: dataclasses.replace(
                cfg,
                tracing=dataclasses.replace(cfg.tracing, service_name="billing", sample_ratio=0.5),
            ),
        )
    )
    assert len(captured) == 1
    assert captured[0].service_name == "billing"
    assert captured[0].otlp_endpoint == "https://otel.example.com/v1/traces"
    assert captured[0].sample_ratio == 0.5
    assert captured[0].headers == {"x-api-key": "secret123"}
    assert app.config.tracing.sample_ratio == 0.5


# --- 3. RequireFeature middleware ---


async def test_require_feature_middleware_flows() -> None:
    assert RequireFeature is MiddlewareRequireFeature

    async def ok_handler(request: Request) -> Response:
        del request
        return json_response({"ok": True})

    def custom_inactive(request: Request, names: tuple[str, ...]) -> Response:
        del request
        return json_response({"disabled": list(names)}, status=403)

    def web(router: Any) -> None:
        router.middleware(RequireFeature("beta")).group(
            lambda rt: rt.get("/beta", ok_handler),
        )
        router.middleware(RequireFeature("beta", "v2", status=403)).group(
            lambda rt: rt.get("/multi", ok_handler),
        )
        router.middleware(
            RequireFeature(
                "vip",
                scope=lambda req: req.headers.get("x-tenant"),
                on_inactive=custom_inactive,
            )
        ).group(lambda rt: rt.get("/vip", ok_handler))
        router.middleware(RequireFeature("user-only")).group(
            lambda rt: rt.get("/guest-only", ok_handler),
        )
        router.middleware(
            via(
                lambda req: (
                    _DummyUser(int(req.headers["x-user"])) if "x-user" in req.headers else None
                )
            ),
            RequireFeature("user-only"),
        ).group(lambda rt: rt.get("/user-only", ok_handler))

    app = App(
        Options(
            env=read_testing_env(),
            routes=Routes(web=web),
            feature_store=MemoryFeatureStore(),
            features={
                "beta": False,
                "v2": True,
                "vip": lambda tenant: tenant == "acme",
                "user-only": lambda user: user is not None and user.id == 7,
            },
        )
    )
    try:
        async with TestClient(app) as client:
            # Inactive default 404
            res_beta = await client.get("/beta")
            assert res_beta.status_code == 404
            assert res_beta.json() == {"message": "Not Found"}
            # Multiple features: one inactive -> custom 403 with matching HTTP phrase
            res_multi = await client.get("/multi")
            assert res_multi.status_code == 403
            assert res_multi.json() == {"message": "Forbidden"}

            # Activate beta -> both single and multi pass
            async with app.scope():
                await app.features.activate("beta")
            assert (await client.get("/beta")).status_code == 200
            assert (await client.get("/multi")).status_code == 200

            # Custom scope + custom on_inactive
            res_no = await client.get("/vip", headers={"x-tenant": "other"})
            assert res_no.status_code == 403
            assert res_no.json() == {"disabled": ["vip"]}
            res_yes = await client.get("/vip", headers={"x-tenant": "acme"})
            assert res_yes.status_code == 200

            # Default request.user() scope (guest -> None, authenticated -> user)
            assert (await client.get("/guest-only")).status_code == 404
            assert (await client.get("/user-only", headers={"x-user": "1"})).status_code == 404
            assert (await client.get("/user-only", headers={"x-user": "7"})).status_code == 200
    finally:
        await app.close()


# --- 6. Minor packaging hygiene ---


def test_packaging_hygiene_markupsafe_and_cli_all() -> None:
    pyproject_path = Path(__file__).resolve().parents[2] / "packages" / "karu" / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    deps = data["project"]["dependencies"]
    assert any(d.lower().startswith("markupsafe") for d in deps)
    assert hasattr(karu_cli, "__all__")
    assert "main" in karu_cli.__all__


# --- 7. Review regression tests ---


def test_tracing_headers_malformed_redacts_secret_values() -> None:
    for bad in ("Bearer super-secret-token", "=super-secret-token"):
        env = read_testing_env({"TRACING_HEADERS": bad})
        with pytest.raises(StartupError) as exc_info:
            App(Options(env=env))
        assert "super-secret-token" not in str(exc_info.value)


async def test_require_feature_boundaries_and_async_callbacks() -> None:
    with pytest.raises(ValueError, match="at least one"):
        RequireFeature()
    for bad_status in (True, 99, 600):
        with pytest.raises(ValueError, match="HTTP status"):
            RequireFeature("beta", status=bad_status)
    bad_callable: Any = "not-callable"
    with pytest.raises(TypeError, match="scope"):
        RequireFeature("beta", scope=bad_callable)
    with pytest.raises(TypeError, match="on_inactive"):
        RequireFeature("beta", on_inactive=bad_callable)

    async def ok_handler(request: Request) -> Response:
        del request
        return json_response({"ok": True})

    async def async_scope(request: Request) -> str | None:
        return request.headers.get("x-org")

    async def one_arg_inactive(request: Request) -> Response:
        return json_response({"path": request.path}, status=418)

    def web(router: Any) -> None:
        router.middleware(
            RequireFeature("org-feat", scope=async_scope, on_inactive=one_arg_inactive)
        ).group(lambda rt: rt.get("/org", ok_handler))
        router.middleware(RequireFeature("org-feat", status=599)).group(
            lambda rt: rt.get("/nonstandard", ok_handler)
        )

    app = App(
        Options(
            env=read_testing_env(),
            routes=Routes(web=web),
            feature_store=MemoryFeatureStore(),
            features={"org-feat": lambda org: org == "allowed"},
        )
    )
    try:
        async with TestClient(app) as client:
            res_deny = await client.get("/org", headers={"x-org": "denied"})
            assert res_deny.status_code == 418
            assert res_deny.json() == {"path": "/org"}

            res_allow = await client.get("/org", headers={"x-org": "allowed"})
            assert res_allow.status_code == 200

            res_599 = await client.get("/nonstandard")
            assert res_599.status_code == 599
            assert res_599.json() == {"message": "Feature Not Available"}
    finally:
        await app.close()


async def test_workflow_queue_default_and_subclass_override() -> None:
    from karu.queue.drivers_local import MemoryDriver
    from karu.workflow import Workflow, WorkflowContext

    class _DefaultQueueWf(Workflow):
        name = "test.wf_default_q"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> dict[str, Any]:
            del ctx
            return payload

    class _PriorityQueueWf(Workflow):
        name = "test.wf_priority_q"
        queue = "priority"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> dict[str, Any]:
            del ctx
            return payload

    mem_queue = MemoryDriver()
    app = App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": "memory"}),
            configure=lambda cfg, _: dataclasses.replace(
                cfg, workflow=dataclasses.replace(cfg.workflow, queue="workflows")
            ),
            queue_connections={"memory": mem_queue},
            workflows=(_DefaultQueueWf, _PriorityQueueWf),
        )
    )
    try:
        async with app.scope():
            await app.workflows.start(_DefaultQueueWf, {"a": 1})
            assert await mem_queue.size("workflows") == 1
            assert await mem_queue.size("priority") == 0

            await app.workflows.start(_PriorityQueueWf, {"b": 2})
            assert await mem_queue.size("priority") == 1
    finally:
        await app.close()


def test_db_pool_env_config_and_validation() -> None:
    cfg = from_env(read_testing_env({"DB_POOL_SIZE": "25", "DB_MAX_OVERFLOW": "0"}))
    assert cfg.database.pool_size == 25
    assert cfg.database.max_overflow == 0

    with pytest.raises(StartupError, match="DB_POOL_SIZE"):
        App(Options(env=read_testing_env({"DB_POOL_SIZE": "0"})))
    with pytest.raises(StartupError, match="DB_MAX_OVERFLOW"):
        App(Options(env=read_testing_env({"DB_MAX_OVERFLOW": "-1"})))
