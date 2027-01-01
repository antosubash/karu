"""Startup checks of what was configured: setting names, needed extras and risky values.

``missing_extras`` stops the app, because the feature it was told to use can't work. The rest
only warns: the app can run, but probably not the way it was meant to.
"""

from __future__ import annotations

import difflib
import importlib.util
from collections.abc import Collection, Iterator
from typing import Any

from karu._boot_lifecycle import log_app_warning
from karu._internal.redis_config import configured_urls
from karu.config._known import KNOWN_SETTINGS
from karu.config._paths import anchor_sqlite_url
from karu.config.env import is_production_env
from karu.config.models import DatabaseConfig
from karu.web._readiness import database_url_chosen

__all__ = [
    "missing_extras",
    "misspelled_settings",
    "multi_node_problems",
    "production_problems",
    "warn_risky_settings",
    "warn_setting_names",
]

_SIMILARITY = 0.83
# Other people's prefixes that are one letter from one of Karu's.
_FOREIGN_PREFIXES = ("OPENAI_",)
# Environments that are on a developer's machine or in a test run.
_LOCAL_ENVS = ("local", "testing")
_ENV_MISTAKES = {"dev": "local", "develop": "local", "development": "local", "test": "testing"}
_KNOWN_ENVS = (*_LOCAL_ENVS, "staging", "production", "prod")
# Built-in mailers that accept a message and send it nowhere.
_SILENT_MAILERS = ("log", "discard", "memory")


def misspelled_settings(env: Any) -> Iterator[tuple[str, str]]:
    """Yield ``(name, meant)`` for a variable that is nearly the name of a setting.

    A name the app has asked for itself is its own setting. When the real name is set too, the
    other one is taken to be something else.
    """
    known = KNOWN_SETTINGS | env.read_names()
    values = env.as_dict()
    for name in sorted(values.keys() - known):
        upper = name.upper()
        if upper.startswith(_FOREIGN_PREFIXES):
            continue
        close = [upper] if upper in KNOWN_SETTINGS else []
        close = close or difflib.get_close_matches(upper, KNOWN_SETTINGS, n=1, cutoff=_SIMILARITY)
        # The first word says whose setting it is: AWS_REGION is not a misspelled S3_REGION.
        if close and close[0] not in values and _same_family(upper, close[0]):
            yield name, close[0]


def _same_family(name: str, setting: str) -> bool:
    first, expected = name.split("_")[0], setting.split("_")[0]
    if len(expected) <= 3:
        return first == expected
    return difflib.SequenceMatcher(None, first, expected).ratio() >= 0.75


def warn_setting_names(app: Any) -> None:
    """Warn about settings that do nothing and an ``APP_ENV`` that is probably mistyped."""
    name = str(app.config.app.env).strip()
    if name.lower() == "testing":
        return
    for wrong, meant in misspelled_settings(app.env):
        log_app_warning(
            app.logger,
            "config.unknown_setting",
            f"{wrong} is set, but Karu has no setting by that name. Did you mean {meant}?",
        )
    meant = _mistyped_env(name.lower())
    if meant is None:
        return
    detail = "is treated like a deployed environment."
    if meant == "production":
        detail = "is not production: a missing APP_KEY or DB_URL does not stop the app."
    log_app_warning(
        app.logger, "config.unknown_env", f"APP_ENV={name} {detail} Did you mean {meant}?"
    )


def _mistyped_env(name: str) -> str | None:
    """The environment that ``name`` was probably meant to be.

    Any name may be an environment of its own, such as ``qa``, so only near misses count.
    """
    if name in _KNOWN_ENVS:
        return None
    if name in _ENV_MISTAKES:
        return _ENV_MISTAKES[name]
    close = difflib.get_close_matches(name, _KNOWN_ENVS, n=1, cutoff=0.8)  # "lcoal"
    if not close or abs(len(name) - len(close[0])) > 2:  # "preproduction" is its own name
        return None
    return "production" if close[0] == "prod" else close[0]


def database_tables(
    opts: Any, cfg: Any, env: Any, *, queue_names: Collection[str], workflows: bool
) -> Iterator[tuple[str, str, str]]:
    """Yield ``(setting, table, function that creates it)`` for each database-backed driver."""
    if cfg.queue.driver == "database" and "database" not in queue_names:
        yield "QUEUE_DRIVER=database", "jobs", "karu.queue.create_queue_tables"
    if workflows and opts.workflow_store is None and cfg.workflow.store == "database":
        yield "The registered workflows", "workflow_runs", "karu.workflow.create_workflow_tables"
    if opts.session_store is None and cfg.session.driver == "database":
        yield "SESSION_DRIVER=database", "sessions", "karu.session.create_sessions_table"
    if not opts.cache_stores and cfg.cache.driver == "database":
        yield "CACHE_DRIVER=database", "cache", "karu.cache.create_cache_tables"
    if opts.feature_store is None and cfg.features.store == "database":
        yield "FEATURE_STORE=database", "features", "karu.feature.create_features_table"
    if opts.settings_store is None and cfg.settings.store == "database":
        yield "SETTINGS_STORE=database", "settings", "karu.settings.create_settings_table"
    if opts.search_engine is None and cfg.search.driver == "database":
        create = "karu.search.create_search_documents_table"
        yield "SEARCH_DRIVER=database", "search_documents", create
    if opts.search_engine is None and cfg.search.driver == "pgvector":
        create = "karu.search.create_pgvector_documents_table"
        yield "SEARCH_DRIVER=pgvector", "search_vectors", create
    if getattr(opts.pwa, "push", None) is not None:  # not known yet if it is a function
        create = "karu.notification.create_push_subscriptions_table"
        yield "PWA(push=...)", "push_subscriptions", create
    # "database" is the default, so only an app that names it says it keeps conversations.
    if (
        opts.ai_conversation_store is None
        and env.has("AI_CONVERSATION_STORE")
        and cfg.ai.conversation_store == "database"
    ):
        create = "karu.ai.create_conversation_tables"
        yield "AI_CONVERSATION_STORE=database", "ai_conversations", create


def production_problems(opts: Any, cfg: Any, env: Any, registrar: Any) -> list[Exception]:
    """What keeps an app from serving or working in production: no APP_KEY, or no DB_URL.

    Without ``DB_URL`` an app with a database would use the default SQLite file, which a container
    loses when it is replaced. One-off commands and tests are not held to this.
    """
    if not is_production_env(cfg.app.env):
        return []
    problems: list[Exception] = []
    if not cfg.app.key.get_secret_value().strip():
        problems.append(
            ValueError(
                "Refusing to start in production without APP_KEY. Set it to the output of "
                "'karu key:generate --show'."
            )
        )
    needs_database = opts.db is None and (
        bool(opts.migrations or registrar.migration_items)
        or any(
            database_tables(
                opts,
                cfg,
                env,
                queue_names=_queue_names(opts, registrar),
                workflows=bool(registrar.workflow_items or opts.workflows),
            )
        )
    )
    if needs_database and not database_url_chosen(opts, cfg, env):
        problems.append(
            ValueError(
                "Refusing to start in production without DB_URL. Set it to your database, or to "
                f"{DatabaseConfig().url.get_secret_value()} to keep SQLite."
            )
        )
    return problems


def _queue_names(opts: Any, registrar: Any) -> set[str]:
    return {*dict(registrar.queue_connection_items), *(opts.queue_connections or {})}


def _database_modules(
    opts: Any, cfg: Any, env: Any, registrar: Any
) -> Iterator[tuple[str, str, str]]:
    if opts.db is not None:
        return
    drivers = database_tables(
        opts,
        cfg,
        env,
        queue_names=_queue_names(opts, registrar),
        workflows=bool(registrar.workflow_items or opts.workflows),
    )
    driver = next(drivers, None)
    if driver is None and not env.has("DB_URL"):
        return
    url = cfg.database.url.get_secret_value().strip()
    if not url:
        return
    setting = "DB_URL" if driver is None else driver[0]
    if importlib.util.find_spec("sqlalchemy") is None:
        # An app that uses no database itself may keep a DB_URL for a client of its own.
        if driver is not None or opts.migrations or registrar.migration_items:
            yield setting, "sqlalchemy", "db"
        return
    scheme = url.partition("://")[0].lower()
    if scheme.startswith("postgres"):
        yield setting, "psycopg", "postgres"
    elif scheme.startswith("sqlite"):
        yield setting, "aiosqlite", "sqlite"


def _needed_modules(
    opts: Any, cfg: Any, env: Any, registrar: Any, pwa: Any
) -> Iterator[tuple[str, str, str]]:
    """Yield ``(setting, module, extra)`` for each optional package the settings call for."""
    yield from _database_modules(opts, cfg, env, registrar)
    if cfg.cache.driver == "redis" and not opts.cache_stores:
        yield "CACHE_DRIVER=redis", "redis", "redis"
    # The failover cache uses Redis only when there is a connection for it.
    failover = cfg.cache.driver == "failover" and not opts.cache_stores
    if failover and {"cache", "default"} & configured_urls(opts, cfg).keys():
        yield "CACHE_DRIVER=failover", "redis", "redis"
    if cfg.session.driver == "redis" and opts.session_store is None:
        yield "SESSION_DRIVER=redis", "redis", "redis"
    if cfg.queue.driver == "redis" and "redis" not in _queue_names(opts, registrar):
        yield "QUEUE_DRIVER=redis", "redis", "redis"
    if cfg.broadcast.driver == "redis":
        yield "BROADCAST_DRIVER=redis", "redis", "redis"
    mailers = {*dict(registrar.mailer_items), *(opts.mailers or {})}
    if cfg.mail.mailer.strip().lower() == "smtp" and "smtp" not in mailers:
        yield "MAIL_MAILER=smtp", "aiosmtplib", "mail"
    if cfg.hashing.driver.lower() == "bcrypt":
        yield "HASH_DRIVER=bcrypt", "bcrypt", "bcrypt"
    disks = {*dict(registrar.disk_items), *(opts.disks or {})}
    if cfg.filesystems.default.strip().lower() == "s3" and "s3" not in disks:
        yield "FILESYSTEM_DISK=s3", "obstore", "storage"
    if cfg.filesystems.public_driver == "s3" and "public" not in disks:
        yield "STORAGE_PUBLIC_DRIVER=s3", "obstore", "storage"
    if pwa is not None and pwa.pwa.push is not None:
        yield "PWA(push=...)", "http_ece", "push"
        yield "PWA(push=...)", "joserfc", "push"


def missing_extras(
    opts: Any, cfg: Any, env: Any, registrar: Any, pwa: Any = None
) -> list[Exception]:
    """One error for each package that the settings need and that is not installed."""
    missing: dict[str, Exception] = {}
    for setting, module, extra in _needed_modules(opts, cfg, env, registrar, pwa):
        if module not in missing and importlib.util.find_spec(module) is None:
            missing[module] = ValueError(
                f"{setting} needs the {module!r} package, which is not installed. "
                f'Add it with `uv add "karu[{extra}]"`.'
            )
    return list(missing.values())


def multi_node_problems(opts: Any, cfg: Any, env: Any, registrar: Any) -> list[Exception]:
    """Fail fast on process-local or host-local drivers in multi-worker / APP_CLUSTER mode."""
    cluster = bool(cfg.app.cluster)
    workers = int(cfg.server.workers)
    env_name = str(cfg.app.env).strip().lower()
    enforce_workers = workers > 1 and env_name not in _LOCAL_ENVS
    if not cluster and not enforce_workers:
        return []
    problems: list[Exception] = []
    mode = "APP_CLUSTER=true" if cluster else f"SERVER_WORKERS={workers}"
    if not opts.cache_stores:
        cache_driver = cfg.cache.driver
        if cluster and cache_driver in ("memory", "file", "discard"):
            problems.append(
                ValueError(
                    f"CACHE_DRIVER={cache_driver!r} is not shared across nodes ({mode}); "
                    "set CACHE_DRIVER=redis or CACHE_DRIVER=database."
                )
            )
        elif not cluster and cache_driver == "memory":
            problems.append(
                ValueError(
                    f"CACHE_DRIVER='memory' is process-local ({mode}); "
                    "set CACHE_DRIVER=redis, database, or file."
                )
            )
    if opts.session_store is None:
        session_driver = cfg.session.driver
        if cluster and session_driver in ("memory", "file"):
            problems.append(
                ValueError(
                    f"SESSION_DRIVER={session_driver!r} is not shared across nodes ({mode}); "
                    "set SESSION_DRIVER=cookie, redis, or database."
                )
            )
        elif not cluster and session_driver == "memory":
            problems.append(
                ValueError(
                    f"SESSION_DRIVER='memory' is process-local ({mode}); "
                    "set SESSION_DRIVER=cookie, redis, database, or file."
                )
            )
    if cfg.queue.driver == "memory" and "memory" not in _queue_names(opts, registrar):
        problems.append(
            ValueError(
                f"QUEUE_DRIVER='memory' is process-local ({mode}); "
                "set QUEUE_DRIVER=database or QUEUE_DRIVER=redis."
            )
        )
    if (
        opts.feature_store is None
        and cfg.features.store == "memory"
        and (opts.features or registrar.feature_items)
    ):
        problems.append(
            ValueError(
                f"FEATURE_STORE='memory' is process-local ({mode}); set FEATURE_STORE=database."
            )
        )
    if (
        opts.settings_store is None
        and cfg.settings.store == "memory"
        and (opts.settings or registrar.setting_items)
    ):
        problems.append(
            ValueError(
                f"SETTINGS_STORE='memory' is process-local ({mode}); set SETTINGS_STORE=database."
            )
        )
    if cluster and opts.db is None:
        raw_url = cfg.database.url.get_secret_value().strip()
        url = raw_url.lower()
        default_db_url = DatabaseConfig().url.get_secret_value()
        anchored_default = anchor_sqlite_url(default_db_url, getattr(env, "root", None))
        explicit_db_url = env.has("DB_URL") or raw_url not in ("", default_db_url, anchored_default)
        uses_db = (
            bool(opts.migrations or registrar.migration_items)
            or explicit_db_url
            or any(
                database_tables(
                    opts,
                    cfg,
                    env,
                    queue_names=_queue_names(opts, registrar),
                    workflows=bool(registrar.workflow_items or opts.workflows),
                )
            )
        )
        if uses_db and url.startswith("sqlite"):
            problems.append(
                ValueError(
                    "SQLite DB_URL is local to one node (APP_CLUSTER=true); "
                    "use PostgreSQL (postgresql+psycopg://...) for multi-node deployments."
                )
            )
    return problems


def _risks(app: Any) -> Iterator[tuple[str, str]]:
    from karu._boot import resolve_metrics_config, resolve_openapi_config

    cfg = app.config
    env_name = str(cfg.app.env).strip().lower()
    metrics = resolve_metrics_config(app.options, cfg)
    if metrics is not None and cfg.server.workers > 1:
        yield (
            "metrics.per_process",
            f"{metrics.path} counts one process only. With SERVER_WORKERS={cfg.server.workers} "
            "behind one address, each scrape may reach another: run one worker per scraped "
            "address.",
        )
    if cfg.app.cluster and (
        (cfg.filesystems.default.strip().lower() == "local" and "local" not in app._disks)
        or (cfg.filesystems.public_driver == "local" and "public" not in app._disks)
    ):
        yield (
            "cluster.local_storage",
            "APP_CLUSTER=true with local filesystem storage: files written on one node will not "
            "be visible on other nodes. Set FILESYSTEM_DISK=s3 (and STORAGE_PUBLIC_DRIVER=s3) "
            "or mount a shared filesystem.",
        )
    if not cfg.app.key.get_secret_value().strip():
        yield (
            "security.app_key_missing",
            "APP_KEY is empty, so encrypted columns, cookies and signed URLs will fail. "
            "Run `karu key:generate`.",
        )
    if getattr(app, "_workflow_classes", ()) and cfg.queue.driver == "sync":
        yield (
            "workflow.sync_queue",
            "Workflows can't sleep or wait for a step's retry on QUEUE_DRIVER=sync: they stay "
            "waiting until workflow:recover runs. Set QUEUE_DRIVER to database or redis.",
        )
    if env_name in _LOCAL_ENVS:
        return
    if app.options.session_store is None and not cfg.session.secure:
        yield (
            "security.session_cookie_insecure",
            "SESSION_SECURE_COOKIE is false, so the session cookie also travels over plain HTTP.",
        )
    mailer = cfg.mail.mailer.strip().lower()
    if mailer in _SILENT_MAILERS and mailer not in app._mailers:
        yield (
            "mail.not_delivered",
            f"MAIL_MAILER={mailer} delivers nothing. Set MAIL_MAILER=smtp or add your own mailer.",
        )
    if not is_production_env(env_name):
        return
    openapi = resolve_openapi_config(app.options, cfg)
    if openapi is not None:
        paths = (openapi.spec_path, openapi.swagger_path, openapi.scalar_path)
        yield (
            "security.api_docs_public",
            f"The API documentation is public: {', '.join(p for p in paths if p)}.",
        )
    if metrics is not None and metrics.auth_token is None:
        yield (
            "security.metrics_public",
            f"{metrics.path} is public. Set METRICS_AUTH_TOKEN.",
        )


def warn_risky_settings(app: Any) -> None:
    """Warn, when the app starts serving, about values that are unsafe or do nothing."""
    if str(app.config.app.env).strip().lower() == "testing":
        return
    for event, detail in _risks(app):
        log_app_warning(app.logger, event, detail)


_BUILTIN_AI_STORES = frozenset({"memory", "database"})


def validate_ai_config(opts: Any, cfg: Any, errors: list[Exception]) -> None:
    """Validate AI conversation store, timeout, model, and embedding model settings at boot."""
    if opts.ai_conversation_store is None:
        store = cfg.ai.conversation_store
        if store not in _BUILTIN_AI_STORES:
            errors.append(
                ValueError(
                    f"Unsupported AI_CONVERSATION_STORE: {store!r}. "
                    f"Use one of: {', '.join(sorted(_BUILTIN_AI_STORES))}."
                )
            )
    if not 0 <= cfg.ai.timeout < float("inf"):
        errors.append(ValueError(f"AI_TIMEOUT must be 0 or more seconds, got {cfg.ai.timeout}."))
    if isinstance(opts.ai_model, str):
        setting, model = "Options.ai_model", opts.ai_model.strip()
    else:
        setting, model = "AI_MODEL", str(cfg.ai.model).strip() if opts.ai_model is None else ""
    if isinstance(opts.ai_embedding_model, str):
        emb_setting, emb_model = "Options.ai_embedding_model", opts.ai_embedding_model.strip()
    else:
        emb_setting = "AI_EMBEDDING_MODEL"
        emb_model = str(cfg.ai.embedding_model).strip() if opts.ai_embedding_model is None else ""
    if not model and not emb_model:
        return
    import importlib.util

    has_pydantic_ai = importlib.util.find_spec("pydantic_ai") is not None
    if model:
        if not has_pydantic_ai:
            errors.append(ValueError(f"{setting} is set, but `karu[ai]` is not installed."))
        elif model != "test":
            from karu.ai.providers import check_model_name

            if problem := check_model_name(model):
                errors.append(ValueError(f"{setting} {problem}"))
    if emb_model:
        if not has_pydantic_ai:
            errors.append(ValueError(f"{emb_setting} is set, but `karu[ai]` is not installed."))
        elif emb_model != "test":
            from karu.ai.providers import check_embedding_model_name

            if problem := check_embedding_model_name(emb_model):
                errors.append(ValueError(f"{emb_setting} {problem}"))
