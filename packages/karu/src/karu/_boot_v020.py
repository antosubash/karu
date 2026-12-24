"""v0.2.0 boot validation and lazy runtime builders (features, search, workflow, AI)."""

from __future__ import annotations

from typing import Any

_BUILTIN_FEATURE_STORES = frozenset({"memory", "database"})
_BUILTIN_WORKFLOW_STORES = frozenset({"memory", "database"})
_BUILTIN_SEARCH_DRIVERS = frozenset({"null", "memory", "database", "pgvector"})
_BUILTIN_AI_STORES = frozenset({"memory", "database"})

__all__ = [
    "build_ai_manager",
    "build_feature_manager",
    "build_search_engine",
    "build_translations",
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


def _validate_search_config(opts: Any, cfg: Any, registrar: Any, errors: list[Exception]) -> None:
    driver = str(cfg.search.driver).strip().lower()
    if opts.search_engine is None and driver not in _BUILTIN_SEARCH_DRIVERS:
        errors.append(ValueError(f"Unsupported SEARCH_DRIVER: {driver!r}."))
    models = (*registrar.searchable_items, *(opts.searchable_models or ()))
    if not models:
        return
    from karu.search.manager import SearchManager

    manager = SearchManager()
    for model_cls in models:
        try:
            manager.register_model(model_cls)
        except Exception as exc:  # searchable_as() is the app's code
            errors.append(exc)


def _validate_ai_config(opts: Any, cfg: Any, errors: list[Exception]) -> None:
    if opts.ai_conversation_store is None:
        store = str(cfg.ai.conversation_store).strip().lower()
        if store not in _BUILTIN_AI_STORES:
            errors.append(ValueError(f"Unsupported AI_CONVERSATION_STORE: {store!r}."))
    model = str(cfg.ai.model).strip()
    if opts.ai_model is None and model:
        if ":" not in model and model != "test":
            errors.append(ValueError(f"AI_MODEL must look like `provider:model`, got {model!r}."))
        import importlib.util

        if importlib.util.find_spec("pydantic_ai") is None:
            errors.append(ValueError("AI_MODEL is set, but `karu[ai]` is not installed."))


def validate_v020_config(opts: Any, cfg: Any, registrar: Any, errors: list[Exception]) -> None:
    """Validate the feature, workflow, search and AI settings, and the searchable models."""
    if opts.feature_store is None:
        feature_store = str(cfg.features.store).strip().lower()
        if feature_store not in _BUILTIN_FEATURE_STORES:
            errors.append(ValueError(f"Unsupported FEATURE_STORE: {feature_store!r}."))
    if opts.workflow_store is None:
        wf_store = str(cfg.workflow.store).strip().lower()
        if wf_store not in _BUILTIN_WORKFLOW_STORES:
            errors.append(ValueError(f"Unsupported WORKFLOW_STORE: {wf_store!r}."))
    _validate_search_config(opts, cfg, registrar, errors)
    _validate_ai_config(opts, cfg, errors)


def build_translations(app: Any, registrar: Any) -> Any:
    """Load every language at boot. Raises ``TranslationFileError`` or ``ValueError``."""
    from karu._internal.fs import resolve_app_dir
    from karu.i18n.catalog import Translations

    raw, cfg = app.options.locales_path, app.config
    path = None if raw is None else resolve_app_dir(app, raw, fallback_cwd=True)
    return Translations(
        path,
        default=cfg.app.locale,
        package_paths=tuple(reversed(registrar.translation_dirs)),
        auto_reload=cfg.app.env == "local" or cfg.app.debug,
    )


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
    return NullSearchEngine()


def build_ai_manager(app: Any) -> Any:
    """Create the per-App AIManager from Options and AIConfig (needs ``karu[ai]`` only in use)."""
    from karu.ai.manager import AIManager

    return AIManager(app)
