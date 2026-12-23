"""Tests for v0.2.0 config/boot wiring, SQS queue boot, factory callables, and RequireFeature."""

from __future__ import annotations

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
    SlackConfig,
    SMSConfig,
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
from karu.queue.sqs import SQSDriver
from karu.search.engines import (
    DatabaseSearchEngine,
    MemorySearchEngine,
    NullSearchEngine,
    PgVectorSearchEngine,
)
from karu.search.http_engines import MeilisearchEngine, TurbopufferEngine, TypesenseEngine
from karu.slack.drivers import (
    ApiSlackDriver,
    LogSlackDriver,
    MemorySlackDriver,
    WebhookSlackDriver,
)
from karu.sms.drivers import LogSmsDriver, MemorySmsDriver, TwilioSmsDriver, VonageSmsDriver
from karu.testing import TestClient
from karu.web import Request, Response
from karu.web import json as json_response
from karu.workflow import DatabaseWorkflowStore, workflows_migration


class _DummyUser:
    def __init__(self, user_id: int) -> None:
        self.id = user_id


class _SampleEvent:
    pass


# --- 1. QUEUE_DRIVER=sqs ---


async def test_queue_driver_sqs_env_and_boot_wiring() -> None:
    env = read_testing_env(
        {
            "QUEUE_DRIVER": "sqs",
            "SQS_QUEUE_URL": "https://sqs.eu-central-1.amazonaws.com/123456789012/jobs",
            "AWS_REGION": "eu-central-1",
            "AWS_ACCESS_KEY_ID": "AKIA_TEST",
            "AWS_SECRET_ACCESS_KEY": "secret-test",
            "AWS_SESSION_TOKEN": "tok-test",
            "SQS_WAIT_TIME_SECONDS": "10",
            "SQS_VISIBILITY_TIMEOUT": "45",
        }
    )
    app = App(
        Options(
            env=env,
            register=lambda r: r.listen(
                _SampleEvent, lambda _e: None, queued=True, connection="sqs"
            ),
        )
    )
    try:
        drv = app.queue.use("sqs")
        assert isinstance(drv, SQSDriver)
        assert drv.region == "eu-central-1"
        assert drv.access_key_id == "AKIA_TEST"
        assert drv.queue_url == "https://sqs.eu-central-1.amazonaws.com/123456789012/jobs"
        assert drv.wait_time_seconds == 10
        assert drv.visibility_timeout == 45
    finally:
        await app.close()


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        (
            {
                "QUEUE_DRIVER": "sqs",
                "SQS_QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/123/q",
            },
            "SQS_ACCESS_KEY_ID",
        ),
        (
            {
                "QUEUE_DRIVER": "sqs",
                "AWS_ACCESS_KEY_ID": "AKIA_TEST",
                "AWS_SECRET_ACCESS_KEY": "secret",
            },
            "queue_url",
        ),
        (
            {
                "QUEUE_DRIVER": "sqs",
                "SQS_QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/123/q",
                "AWS_ACCESS_KEY_ID": "AKIA_TEST",
                "AWS_SECRET_ACCESS_KEY": "secret",
                "SQS_WAIT_TIME_SECONDS": "99",
            },
            "wait_time_seconds",
        ),
    ],
)
def test_queue_driver_sqs_boot_validation_errors(overrides: dict[str, str], match: str) -> None:
    with pytest.raises(StartupError, match=match):
        App(Options(env=read_testing_env(overrides)))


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


async def test_env_config_wiring_for_features_workflow_sms_slack_search(tmp_path: Path) -> None:
    db_path = tmp_path / "v020_env.db"
    env = read_testing_env(
        {
            "DB_URL": f"sqlite+aiosqlite:///{db_path}",
            "FEATURE_STORE": "database",
            "WORKFLOW_STORE": "database",
            "WORKFLOW_QUEUE": "workflows",
            "SMS_DRIVER": "memory",
            "SMS_FROM": "+15551234567",
            "SLACK_DRIVER": "memory",
            "SLACK_DEFAULT_CHANNEL": "#alerts",
            "SLACK_SIGNING_SECRET": "slack-sec",
            "SEARCH_DRIVER": "memory",
            "SEARCH_QUEUE": "indexing",
            "TRACING_SAMPLE_RATIO": "0.25",
            "TRACING_HEADERS": "Authorization=Bearer tok, X-Env=prod",
        }
    )
    cfg = from_env(env)
    assert isinstance(cfg.features, FeaturesConfig)
    assert isinstance(cfg.sms, SMSConfig)
    assert isinstance(cfg.slack, SlackConfig)
    assert isinstance(cfg.search, SearchConfig)
    assert isinstance(cfg.workflow, WorkflowConfig)
    assert cfg.tracing.sample_ratio == 0.25
    assert cfg.tracing.headers == {"Authorization": "Bearer tok", "X-Env": "prod"}
    assert cfg.slack.signing_secret.get_secret_value() == "slack-sec"
    assert cfg.search.queue == "indexing"
    assert cfg.workflow.queue == "workflows"

    app = App(
        Options(
            env=env,
            migrations=(features_migration(), workflows_migration()),
        )
    )
    try:
        assert isinstance(app.features.store, DatabaseFeatureStore)
        assert isinstance(app.workflows.store, DatabaseWorkflowStore)
        assert isinstance(app.sms.driver, MemorySmsDriver)
        assert app.sms.default_from == "+15551234567"
        assert isinstance(app.slack.driver, MemorySlackDriver)
        assert app.slack.default_channel == "#alerts"
        assert isinstance(app.search.engine, MemorySearchEngine)
    finally:
        await app.close()


async def test_env_wiring_for_all_sms_slack_search_drivers() -> None:
    cases: list[tuple[dict[str, str], Any]] = [
        (
            {
                "SMS_DRIVER": "twilio",
                "SMS_FROM": "+15550001111",
                "TWILIO_ACCOUNT_SID": "AC123456",
                "TWILIO_AUTH_TOKEN": "tok",
                "SLACK_DRIVER": "webhook",
                "SLACK_WEBHOOK_URL": "https://hooks.slack.com/services/T00/B00/XXX",
                "SEARCH_DRIVER": "meilisearch",
                "MEILISEARCH_HOST": "https://search.example.com",
                "MEILISEARCH_KEY": "mkey",
            },
            (TwilioSmsDriver, WebhookSlackDriver, MeilisearchEngine),
        ),
        (
            {
                "SMS_DRIVER": "vonage",
                "SMS_FROM": "Karu",
                "VONAGE_API_KEY": "vkey",
                "VONAGE_API_SECRET": "vsec",
                "SLACK_DRIVER": "api",
                "SLACK_BOT_TOKEN": "xoxb-token",
                "SLACK_DEFAULT_CHANNEL": "#ops",
                "SEARCH_DRIVER": "typesense",
                "TYPESENSE_HOST": "https://ts.example.com",
                "TYPESENSE_KEY": "tkey",
            },
            (VonageSmsDriver, ApiSlackDriver, TypesenseEngine),
        ),
        (
            {
                "SMS_DRIVER": "log",
                "SLACK_DRIVER": "log",
                "SEARCH_DRIVER": "turbopuffer",
                "TURBOPUFFER_API_KEY": "tp-key",
                "TURBOPUFFER_REGION": "aws-us-east-1",
            },
            (LogSmsDriver, LogSlackDriver, TurbopufferEngine),
        ),
        (
            {"SEARCH_DRIVER": "database"},
            (LogSmsDriver, LogSlackDriver, DatabaseSearchEngine),
        ),
        (
            {"SEARCH_DRIVER": "pgvector"},
            (LogSmsDriver, LogSlackDriver, PgVectorSearchEngine),
        ),
        (
            {"SEARCH_DRIVER": "null"},
            (LogSmsDriver, LogSlackDriver, NullSearchEngine),
        ),
    ]
    for env_overrides, (sms_cls, slack_cls, search_cls) in cases:
        app = App(Options(env=read_testing_env(env_overrides)))
        try:
            assert isinstance(app.sms.driver, sms_cls)
            assert isinstance(app.slack.driver, slack_cls)
            assert isinstance(app.search.engine, search_cls)
        finally:
            await app.close()


async def test_registrar_sms_and_slack_driver() -> None:
    sms_drv = MemorySmsDriver()
    slack_drv = MemorySlackDriver()
    app = App(
        Options(
            env=read_testing_env({"SMS_DRIVER": "invalid", "SLACK_DRIVER": "invalid"}),
            register=lambda r: (r.sms_driver(sms_drv), r.slack_driver(slack_drv)),
        )
    )
    try:
        assert app.sms.driver is sms_drv
        assert app.slack.driver is slack_drv
    finally:
        await app.close()


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"FEATURE_STORE": "bogus"}, "FEATURE_STORE"),
        ({"WORKFLOW_STORE": "bogus"}, "WORKFLOW_STORE"),
        ({"SMS_DRIVER": "bogus"}, "SMS_DRIVER"),
        ({"SMS_DRIVER": "twilio"}, "TWILIO_ACCOUNT_SID"),
        ({"SMS_DRIVER": "vonage"}, "VONAGE_API_KEY"),
        ({"SLACK_DRIVER": "bogus"}, "SLACK_DRIVER"),
        ({"SLACK_DRIVER": "webhook"}, "SLACK_WEBHOOK_URL"),
        ({"SLACK_DRIVER": "api"}, "SLACK_BOT_TOKEN"),
        ({"SEARCH_DRIVER": "bogus"}, "SEARCH_DRIVER"),
        ({"SEARCH_DRIVER": "meilisearch"}, "MEILISEARCH_HOST"),
        ({"SEARCH_DRIVER": "typesense"}, "TYPESENSE_HOST"),
        ({"SEARCH_DRIVER": "turbopuffer"}, "TURBOPUFFER_API_KEY"),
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
            "TRACING_SERVICE_NAME": "billing",
            "TRACING_ENDPOINT": "https://otel.example.com/v1/traces",
            "TRACING_SAMPLE_RATIO": "0.5",
            "TRACING_HEADERS": "x-api-key=secret123",
        }
    )
    app = App(Options(env=env))
    assert len(captured) == 1
    assert captured[0].service_name == "billing"
    assert captured[0].otlp_endpoint == "https://otel.example.com/v1/traces"
    assert captured[0].sample_ratio == 0.5
    assert captured[0].headers == {"x-api-key": "secret123"}
    assert app.config.tracing.sample_ratio == 0.5


# --- 3. RequireFeature middleware ---


async def test_require_feature_middleware_flows() -> None:
    assert RequireFeature is MiddlewareRequireFeature

    async def ok_handler(r: Request) -> Response:
        del r
        return json_response({"ok": True})

    def custom_inactive(r: Request, names: tuple[str, ...]) -> Response:
        del r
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


def test_sqs_blank_env_vars_fallback_to_aws_vars() -> None:
    env = read_testing_env(
        {
            "QUEUE_DRIVER": "sqs",
            "SQS_QUEUE_URL": "https://sqs.eu-west-1.amazonaws.com/123456789012/jobs",
            "SQS_ACCESS_KEY_ID": "",
            "SQS_REGION": "   ",
            "SQS_ENDPOINT": "",
            "AWS_ACCESS_KEY_ID": "AKIA_FALLBACK",
            "AWS_SECRET_ACCESS_KEY": "secret-fallback",
            "AWS_REGION": "eu-west-1",
            "AWS_SQS_ENDPOINT": "https://sqs-proxy.example.com",
        }
    )
    cfg = from_env(env)
    assert cfg.queue.sqs_access_key_id == "AKIA_FALLBACK"
    assert cfg.queue.sqs_region == "eu-west-1"
    assert cfg.queue.sqs_endpoint == "https://sqs-proxy.example.com"


def test_sqs_unique_job_with_memory_cache_fails_at_boot() -> None:
    class _UniqueJob:
        __karu_job_name__ = "test.sqs_unique"
        unique = True

        async def handle(self) -> None:
            return None

    env = read_testing_env(
        {
            "QUEUE_DRIVER": "sqs",
            "CACHE_DRIVER": "memory",
            "SQS_QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/123456789012/jobs",
            "SQS_ACCESS_KEY_ID": "AKIA_TEST",
            "SQS_SECRET_ACCESS_KEY": "secret-test",
        }
    )
    with pytest.raises(StartupError, match="Unique job"):
        App(Options(env=env, jobs=(_UniqueJob,)))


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

    async def ok_handler(r: Request) -> Response:
        del r
        return json_response({"ok": True})

    async def async_scope(r: Request) -> str | None:
        return r.headers.get("x-org")

    async def one_arg_inactive(r: Request) -> Response:
        return json_response({"path": r.path}, status=418)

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
            env=read_testing_env({"QUEUE_DRIVER": "memory", "WORKFLOW_QUEUE": "workflows"}),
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
