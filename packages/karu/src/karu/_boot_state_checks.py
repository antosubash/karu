"""Startup checks of what the app needs outside itself: services, migrations and tables.

Nothing here stops the app. A new app has to start before its first migration, and a service
that is down now may be back before the first request needs it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

from karu._boot_lifecycle import log_app_warning
from karu.web._readiness import _has_configured_db, _has_configured_redis

__all__ = ["pending_migrations", "warn_about_state"]

_TIMEOUT = 3.0


async def pending_migrations(app: Any) -> list[str]:
    """The registered migrations the database has no record of. Changes nothing."""
    return [status.name for status in await app.migrator().status() if not status.ran]


def _driver_tables(app: Any) -> Iterator[tuple[str, str, str]]:
    """Yield ``(setting, table, function that creates it)`` for the database-backed drivers."""
    cfg, opts = app.config, app.options
    if cfg.queue.driver == "database" and "database" not in app._queue_connections:
        yield "QUEUE_DRIVER=database", "jobs", "karu.queue.create_queue_tables"
    if app._workflow_classes and opts.workflow_store is None and cfg.workflow.store == "database":
        yield "The registered workflows", "workflow_runs", "karu.workflow.create_workflow_tables"
    if opts.session_store is None and cfg.session.driver == "database":
        yield "SESSION_DRIVER=database", "sessions", "karu.session.create_sessions_table"
    if not opts.cache_stores and cfg.cache.driver == "database":
        yield "CACHE_DRIVER=database", "cache", "karu.cache.create_cache_tables"


async def _check_database(app: Any) -> None:
    async with asyncio.timeout(_TIMEOUT):
        await app.db.scalar("SELECT 1")
    async with asyncio.timeout(_TIMEOUT):
        pending = await pending_migrations(app) if app.migrations else []
        if pending:
            noun = "migration has" if len(pending) == 1 else "migrations have"
            log_app_warning(
                app.logger,
                "database.pending_migrations",
                f"{len(pending)} {noun} not run (first: {pending[0]}). Run `karu migrate`.",
            )
            return  # which may well create the tables below
        tables = list(_driver_tables(app))
        if not tables:
            return
        from karu.schema.runner import Schema

        schema = Schema(app.db)
        for setting, table, create in tables:
            if not await schema.has_table(table):
                log_app_warning(
                    app.logger,
                    "database.missing_table",
                    f"{setting} needs the {table!r} table, which does not exist. Call "
                    f"{create}(schema) in a migration, then run `karu migrate`.",
                )


async def _check_redis(app: Any) -> None:
    async with asyncio.timeout(_TIMEOUT):
        await app.redis.from_("default").ping()


async def warn_about_state(app: Any) -> None:
    """Warn about unreachable services, migrations not run and missing driver tables."""
    config = getattr(app, "config", None)  # a stand-in app, in a command's own test, has none
    if config is None or str(config.app.env).strip().lower() == "testing":
        return
    # A database driver uses the default database when no DB_URL says otherwise.
    wants_database = bool(app.migrations) or _has_configured_db(app) or any(_driver_tables(app))
    for service, wanted, check in (
        ("database", wants_database, _check_database),
        ("Redis", _has_configured_redis(app), _check_redis),
    ):
        if not wanted:
            continue
        try:
            await check(app)
        except Exception as exc:
            reason = "no answer in time" if isinstance(exc, TimeoutError) else type(exc).__name__
            log_app_warning(
                app.logger,
                "startup.service_unreachable",
                f"Could not check the {service} at startup ({reason}). Is it running?",
            )
