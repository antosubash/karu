"""v0.2.0 boot validation and lazy runtime builders (features, sms, slack, search, workflow)."""

from __future__ import annotations

from typing import Any

from karu._internal.outbound import validate_https_url

_BUILTIN_FEATURE_STORES = frozenset({"memory", "database"})
_BUILTIN_WORKFLOW_STORES = frozenset({"memory", "database"})
_BUILTIN_SMS_DRIVERS = frozenset({"log", "memory", "twilio", "vonage", "telnyx"})
_BUILTIN_SLACK_DRIVERS = frozenset({"log", "memory", "webhook", "api"})
_BUILTIN_SEARCH_DRIVERS = frozenset(
    {"null", "memory", "database", "pgvector", "meilisearch", "typesense", "turbopuffer"}
)

__all__ = [
    "build_feature_manager",
    "build_search_engine",
    "build_slack_driver",
    "build_sms_driver",
    "build_workflow_store",
    "resolve_metrics_config",
    "resolve_openapi_config",
    "resolve_option_or_factory",
    "validate_v020_config",
]


def resolve_metrics_config(opts: Any, cfg: Any) -> Any:
    """Resolve effective MetricsConfig: explicit Options.metrics wins over METRICS_* env vars."""
    if opts.metrics is not None:
        return opts.metrics if opts.metrics.enabled else None
    mcfg = cfg.metrics
    if not mcfg.enabled:
        return None
    from karu.metrics.config import MetricsConfig

    raw_token = mcfg.auth_token.get_secret_value()
    return MetricsConfig(
        path=mcfg.path,
        enabled=True,
        auth_token=mcfg.auth_token if raw_token != "" else None,
    )


def resolve_openapi_config(opts: Any, cfg: Any) -> Any:
    """Resolve effective OpenAPIConfig: explicit Options.openapi wins over OPENAPI_* env vars."""
    if opts.openapi is not None:
        return opts.openapi if opts.openapi.enabled else None
    ocfg = cfg.openapi
    if not ocfg.enabled:
        return None
    from karu.openapi.config import OpenAPIConfig

    return OpenAPIConfig(
        title=ocfg.title,
        version=ocfg.version,
        spec_path=ocfg.path,
        swagger_path=ocfg.docs_path,
        scalar_path=ocfg.scalar_path,
        enabled=True,
    )


def resolve_option_or_factory(opt: Any, app: Any) -> Any:
    """Resolve an Options backend value that may be an instance or ``Callable[[App], T]``."""
    return opt(app) if callable(opt) else opt


def _build_twilio_driver(sms_cfg: Any) -> Any:
    from karu.sms.drivers import TwilioSmsDriver

    return TwilioSmsDriver(
        account_sid=sms_cfg.twilio_account_sid.strip(),
        auth_token=sms_cfg.twilio_auth_token,
        from_number=sms_cfg.from_number,
    )


def _build_turbopuffer_engine(search_cfg: Any) -> Any:
    from karu.search.http_engines import TurbopufferEngine

    return TurbopufferEngine(
        api_key=search_cfg.turbopuffer_api_key,
        region=search_cfg.turbopuffer_region,
    )


def _validate_sms_config(opts: Any, cfg: Any, registrar: Any, errors: list[Exception]) -> None:
    if opts.sms_driver is not None or registrar.sms_driver_item is not None:
        return
    driver = str(cfg.sms.driver).strip().lower()
    if driver not in _BUILTIN_SMS_DRIVERS:
        errors.append(ValueError(f"Unsupported SMS_DRIVER: {driver!r}."))
        return
    if driver == "twilio":
        sid = cfg.sms.twilio_account_sid.strip()
        token = cfg.sms.twilio_auth_token.get_secret_value().strip()
        if not sid or not token:
            errors.append(
                ValueError(
                    "SMS_DRIVER is 'twilio' but TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN "
                    "are not configured."
                )
            )
            return
        try:
            _build_twilio_driver(cfg.sms)
        except ValueError as exc:
            errors.append(exc)
    elif driver == "vonage":
        api_key = cfg.sms.vonage_api_key.strip()
        api_secret = cfg.sms.vonage_api_secret.get_secret_value().strip()
        if not api_key or not api_secret:
            errors.append(
                ValueError(
                    "SMS_DRIVER is 'vonage' but VONAGE_API_KEY / VONAGE_API_SECRET "
                    "are not configured."
                )
            )
    elif driver == "telnyx" and not cfg.sms.telnyx_api_key.get_secret_value().strip():
        errors.append(ValueError("SMS_DRIVER is 'telnyx' but TELNYX_API_KEY is not configured."))


def _validate_slack_config(opts: Any, cfg: Any, registrar: Any, errors: list[Exception]) -> None:
    if opts.slack_driver is not None or registrar.slack_driver_item is not None:
        return
    driver = str(cfg.slack.driver).strip().lower()
    if driver not in _BUILTIN_SLACK_DRIVERS:
        errors.append(ValueError(f"Unsupported SLACK_DRIVER: {driver!r}."))
        return
    if driver == "webhook":
        url = cfg.slack.webhook_url.get_secret_value().strip()
        if not url:
            errors.append(
                ValueError("SLACK_DRIVER is 'webhook' but SLACK_WEBHOOK_URL is not configured.")
            )
            return
        try:
            validate_https_url(url, label="SLACK_WEBHOOK_URL")
        except ValueError as exc:
            errors.append(exc)
    elif driver == "api" and not cfg.slack.bot_token.get_secret_value().strip():
        errors.append(ValueError("SLACK_DRIVER is 'api' but SLACK_BOT_TOKEN is not configured."))


def _validate_search_config(opts: Any, cfg: Any, errors: list[Exception]) -> None:
    if opts.search_engine is not None:
        return
    driver = str(cfg.search.driver).strip().lower()
    if driver not in _BUILTIN_SEARCH_DRIVERS:
        errors.append(ValueError(f"Unsupported SEARCH_DRIVER: {driver!r}."))
        return
    if driver == "meilisearch":
        host = cfg.search.meilisearch_host.strip()
        if not host:
            errors.append(
                ValueError("SEARCH_DRIVER is 'meilisearch' but MEILISEARCH_HOST is not configured.")
            )
            return
        try:
            validate_https_url(host, label="MEILISEARCH_HOST", allow_http=cfg.search.allow_http)
        except ValueError as exc:
            errors.append(exc)
    elif driver == "typesense":
        host = cfg.search.typesense_host.strip()
        key = cfg.search.typesense_key.get_secret_value().strip()
        if not host or not key:
            errors.append(
                ValueError(
                    "SEARCH_DRIVER is 'typesense' but TYPESENSE_HOST / TYPESENSE_KEY "
                    "are not configured."
                )
            )
            return
        try:
            validate_https_url(host, label="TYPESENSE_HOST", allow_http=cfg.search.allow_http)
        except ValueError as exc:
            errors.append(exc)
    elif driver == "turbopuffer":
        key = cfg.search.turbopuffer_api_key.get_secret_value().strip()
        if not key:
            errors.append(
                ValueError(
                    "SEARCH_DRIVER is 'turbopuffer' but TURBOPUFFER_API_KEY is not configured."
                )
            )
            return
        try:
            _build_turbopuffer_engine(cfg.search)
        except ValueError as exc:
            errors.append(exc)


def validate_v020_config(opts: Any, cfg: Any, registrar: Any, errors: list[Exception]) -> None:
    """Validate FEATURE_STORE, WORKFLOW_STORE, SMS_DRIVER, SLACK_DRIVER, and SEARCH_DRIVER."""
    if opts.feature_store is None:
        feature_store = str(cfg.features.store).strip().lower()
        if feature_store not in _BUILTIN_FEATURE_STORES:
            errors.append(ValueError(f"Unsupported FEATURE_STORE: {feature_store!r}."))
    if opts.workflow_store is None:
        wf_store = str(cfg.workflow.store).strip().lower()
        if wf_store not in _BUILTIN_WORKFLOW_STORES:
            errors.append(ValueError(f"Unsupported WORKFLOW_STORE: {wf_store!r}."))
    _validate_sms_config(opts, cfg, registrar, errors)
    _validate_slack_config(opts, cfg, registrar, errors)
    _validate_search_config(opts, cfg, errors)


def build_feature_manager(app: Any) -> Any:
    """Create the per-App FeatureManager lazily from Options or FeaturesConfig."""
    from karu._boot_runtime import AppClockProxy
    from karu.feature.manager import FeatureManager
    from karu.feature.store import DatabaseFeatureStore, MemoryFeatureStore

    opt = app.options.feature_store
    if opt is not None:
        store = resolve_option_or_factory(opt, app)
    elif str(app.config.features.store).strip().lower() == "database":
        store = DatabaseFeatureStore(app, clock=AppClockProxy(app))
    else:
        store = MemoryFeatureStore()
    return FeatureManager(store=store, definitions=app._feature_defs)


def build_workflow_store(app: Any) -> Any:
    """Resolve the WorkflowStore from Options.workflow_store or WorkflowConfig."""
    from karu._boot_runtime import AppClockProxy

    opt = app.options.workflow_store
    if opt is not None:
        return resolve_option_or_factory(opt, app)
    if str(app.config.workflow.store).strip().lower() == "database":
        from karu.workflow.store_db import DatabaseWorkflowStore

        return DatabaseWorkflowStore(app, clock=AppClockProxy(app))
    return None


def build_sms_driver(app: Any) -> Any:
    """Resolve the SmsDriver from Options, Registrar, or SMSConfig."""
    if app.options.sms_driver is not None:
        return app.options.sms_driver
    if app._sms_driver is not None:
        return app._sms_driver
    from karu.sms.drivers import LogSmsDriver, MemorySmsDriver, TelnyxSmsDriver, VonageSmsDriver

    cfg = app.config.sms
    driver = str(cfg.driver).strip().lower()
    if driver == "memory":
        return MemorySmsDriver()
    if driver == "twilio":
        return _build_twilio_driver(cfg)
    if driver == "vonage":
        return VonageSmsDriver(
            api_key=cfg.vonage_api_key,
            api_secret=cfg.vonage_api_secret,
            from_number=cfg.from_number,
        )
    if driver == "telnyx":
        return TelnyxSmsDriver(
            api_key=cfg.telnyx_api_key,
            from_number=cfg.from_number,
            messaging_profile_id=cfg.telnyx_messaging_profile_id.strip() or None,
        )
    return LogSmsDriver(logger=app.logger)


def build_slack_driver(app: Any) -> Any:
    """Resolve the SlackDriver from Options, Registrar, or SlackConfig."""
    if app.options.slack_driver is not None:
        return app.options.slack_driver
    if app._slack_driver is not None:
        return app._slack_driver
    from karu.slack.drivers import (
        ApiSlackDriver,
        LogSlackDriver,
        MemorySlackDriver,
        WebhookSlackDriver,
    )

    cfg = app.config.slack
    driver = str(cfg.driver).strip().lower()
    if driver == "memory":
        return MemorySlackDriver()
    if driver == "webhook":
        return WebhookSlackDriver(webhook_url=cfg.webhook_url)
    if driver == "api":
        return ApiSlackDriver(
            bot_token=cfg.bot_token,
            default_channel=cfg.default_channel.strip() or None,
        )
    return LogSlackDriver(logger=app.logger)


def build_search_engine(app: Any) -> Any:
    """Resolve the SearchEngine from Options.search_engine or SearchConfig."""
    opt = app.options.search_engine
    if opt is not None:
        return resolve_option_or_factory(opt, app)
    from karu.search.engines import (
        DatabaseSearchEngine,
        MemorySearchEngine,
        NullSearchEngine,
        PgVectorSearchEngine,
    )

    cfg = app.config.search
    driver = str(cfg.driver).strip().lower()
    if driver == "memory":
        return MemorySearchEngine()
    if driver == "database":
        return DatabaseSearchEngine(app)
    if driver == "pgvector":
        return PgVectorSearchEngine(app)
    if driver == "meilisearch":
        from karu.search.http_engines import MeilisearchEngine

        return MeilisearchEngine(
            host=cfg.meilisearch_host,
            api_key=cfg.meilisearch_key.get_secret_value().strip() or None,
            allow_http_for_testing=cfg.allow_http,
        )
    if driver == "typesense":
        from karu.search.http_engines import TypesenseEngine

        return TypesenseEngine(
            host=cfg.typesense_host,
            api_key=cfg.typesense_key,
            allow_http_for_testing=cfg.allow_http,
        )
    if driver == "turbopuffer":
        return _build_turbopuffer_engine(cfg)
    return NullSearchEngine()
