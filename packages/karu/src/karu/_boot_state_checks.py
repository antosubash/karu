"""Startup checks of what the app needs outside itself: services, migrations and tables.

Nothing here stops the app. A new app has to start before its first migration, and a service
that is down now may be back before the first request needs it.
"""

from __future__ import annotations

import asyncio
import importlib.util
import re
from typing import Any

from karu._boot_checks import database_tables
from karu._boot_lifecycle import log_app_warning
from karu._internal.redis_config import configured_urls
from karu.web._readiness import _has_configured_db

__all__ = ["pending_migrations", "warn_about_state"]

_TIMEOUT = 3.0


async def pending_migrations(app: Any) -> list[str]:
    """The registered migrations the database has no record of. Changes nothing."""
    return [status.name for status in await app.migrator().status() if not status.ran]


def _driver_tables(app: Any) -> list[tuple[str, str, str]]:
    return list(
        database_tables(
            app.options,
            app.config,
            app.env,
            queue_names=app._queue_connections,
            workflows=bool(app._workflow_classes),
        )
    )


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
        tables = _driver_tables(app)
        if not tables:
            return
        from karu.schema.runner import Schema

        schema = Schema(app.db)
        for setting, table, create in tables:
            if not await schema.has_table(table):
                log_app_warning(
                    app.logger,
                    "database.missing_table",
                    f"{setting} needs the {table!r} table, which does not exist. Run "
                    f"`karu make:migration {create.rsplit('.', 1)[1]}`, or call {create}(schema) "
                    "in a migration of yours, then run `karu migrate`.",
                )


async def _check_redis(app: Any) -> None:
    for name in configured_urls(app.options, app.config):
        async with asyncio.timeout(_TIMEOUT):
            await app.redis.from_(name).ping()


def _reason(exc: Exception) -> str:
    """The error's name, and what the database server said when it refused the connection.

    Nothing else of the message: a driver that can't read a URL quotes parts of it, and those
    may be parts of a password.
    """
    name = type(exc).__name__
    said = re.search(r"FATAL:\s*([^\n]+)", str(exc))
    return f"{name}: {said[1][:200]}" if said else name


async def warn_about_state(app: Any) -> None:
    """Warn about unreachable services, migrations not run and missing driver tables."""
    config = getattr(app, "config", None)  # a stand-in app, in a command's own test, has none
    if config is None or str(config.app.env).strip().lower() == "testing":
        return
    # A database driver uses the default database when no DB_URL says otherwise.
    wants_database = bool(app.migrations) or _has_configured_db(app) or bool(_driver_tables(app))
    for service, package, wanted, check in (
        ("database", "sqlalchemy", wants_database, _check_database),
        ("Redis", "redis", bool(configured_urls(app.options, config)), _check_redis),
    ):
        # Without its package, a URL is for a client of the app's own: missing_extras
        # has already stopped an app that needs it.
        if not wanted or importlib.util.find_spec(package) is None:
            continue
        try:
            await check(app)
        except Exception as exc:
            reason = "no answer in time" if isinstance(exc, TimeoutError) else _reason(exc)
            log_app_warning(
                app.logger,
                "startup.service_unreachable",
                f"Could not check the {service} at startup ({reason}). Is it running?",
            )
