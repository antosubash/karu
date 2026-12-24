"""Readiness probe endpoint checking shutdown drain, DB, and Redis reachability."""

from __future__ import annotations

import asyncio
from typing import Any

from karu._internal.redis_config import configured_urls
from karu.config._paths import anchor_sqlite_url
from karu.config.models import DatabaseConfig
from karu.web.response import Response, json_response, text

__all__ = ["DEFAULT_READINESS_TIMEOUT", "build_readiness_response", "probe_response"]

DEFAULT_READINESS_TIMEOUT = 2.0
_DEFAULT_DB_URL = DatabaseConfig().url.get_secret_value()


def _has_configured_db(app: Any) -> bool:
    if getattr(app, "_db", None) is not None:
        return True
    cfg = getattr(app, "config", None)
    db_cfg = getattr(cfg, "database", None)
    raw_url = getattr(db_cfg, "url", None)
    url_str = str(raw_url.get_secret_value()).strip() if raw_url is not None else ""
    if not url_str:
        return False
    env = getattr(app, "env", None)
    if env is not None and callable(getattr(env, "has", None)) and env.has("DB_URL"):
        return True
    opts = getattr(app, "options", None)
    if getattr(opts, "config", None) is not None:
        return True
    anchored_default = anchor_sqlite_url(_DEFAULT_DB_URL, getattr(env, "root", None))
    return url_str not in (_DEFAULT_DB_URL, anchored_default)


def _has_configured_redis(app: Any) -> bool:
    existing = getattr(app, "_redis", None)
    if existing is not None:
        names = getattr(existing, "names", None)
        return "default" in names() if callable(names) else False
    options, config = getattr(app, "options", None), getattr(app, "config", None)
    if options is None or config is None:
        return False
    return "default" in configured_urls(options, config)


async def _check_db(app: Any, timeout: float) -> str:
    try:
        db = app.db
        await asyncio.wait_for(db.scalar("SELECT 1"), timeout=timeout)
        return "ok"
    except Exception:
        return "error"


async def _check_redis(app: Any, timeout: float) -> str:
    try:
        client = app.redis.from_("default")
        await asyncio.wait_for(client.ping(), timeout=timeout)
        return "ok"
    except Exception:
        return "error"


async def build_readiness_response(
    app: Any,
    *,
    timeout: float = DEFAULT_READINESS_TIMEOUT,
) -> Response:
    """Build the JSON readiness probe response (200 ok, 503 shutting_down / degraded)."""
    stop_event = getattr(app, "stop_event", None)
    if stop_event is not None and stop_event.is_set():
        return json_response({"status": "shutting_down", "checks": {}}, status=503)

    checks: dict[str, str] = {}
    if _has_configured_db(app):
        checks["db"] = await _check_db(app, timeout)
    if _has_configured_redis(app):
        checks["redis"] = await _check_redis(app, timeout)

    if all(state == "ok" for state in checks.values()):
        return json_response({"status": "ok", "checks": checks}, status=200)
    return json_response({"status": "degraded", "checks": checks}, status=503)


async def probe_response(
    app: Any, method: str, path: str, *, health: str | None, ready: str | None
) -> Response | None:
    """Answer the health and readiness probes; ``None`` when the request is for neither."""
    if method not in ("GET", "HEAD"):
        return None
    if path == health:
        return text("ok")
    if path == ready:
        return await build_readiness_response(app)
    return None
