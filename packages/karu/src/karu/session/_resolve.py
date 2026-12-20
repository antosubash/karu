"""Lazy SessionStore resolution from the active App and SESSION_DRIVER config."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from karu.session.stores import (
    CookieSessionStore,
    FileSessionStore,
    MemorySessionStore,
    SessionStore,
)
from karu.web.request import Request

__all__ = ["resolve_session_store"]


def resolve_session_store(r: Request, scfg: Any, cookie_name: str) -> SessionStore:
    """Resolve a SessionStore lazily from r.app._session_store or app.config.session.driver."""
    app = r.app
    if app is None:
        raise RuntimeError("StartSession(store=None) requires an active App on the request.")
    existing = getattr(app, "_session_store", None)
    if existing is not None:
        return existing

    driver = str(getattr(scfg, "driver", "cookie")).strip().lower()
    clock = getattr(app, "clock", None)
    if driver == "cookie":
        encrypter = getattr(app, "encrypter", None)
        if encrypter is None:
            raise RuntimeError(
                "SESSION_DRIVER='cookie' requires an active Encrypter (set APP_KEY)."
            )
        return CookieSessionStore(encrypter, cookie_name=cookie_name, clock=clock)
    if driver == "database":
        from karu.session.database import DatabaseSessionStore

        return DatabaseSessionStore(app.db, clock=clock)
    if driver == "memory":
        store = MemorySessionStore(clock=clock)
        app._session_store = store
        return store
    if driver == "file":
        env = getattr(app, "env", None)
        root = getattr(env, "root", None)
        base = Path(root) if root is not None else Path.cwd()
        raw_dir = env.string("SESSION_FILES_PATH", "").strip() if env is not None else ""
        if raw_dir:
            candidate = Path(raw_dir)
            sessions_dir = candidate if candidate.is_absolute() else base / candidate
        else:
            sessions_dir = base / "storage" / "sessions"
        store = FileSessionStore(sessions_dir, clock=clock)
        app._session_store = store
        return store
    if driver == "redis":
        from karu.redis.stores import RedisSessionStore

        names = app.redis.names()
        conn_name = "session" if "session" in names else "default"
        if conn_name not in names:
            raise ValueError(
                "SESSION_DRIVER is 'redis' but no Redis connection is configured "
                "(set REDIS_URL or pass options.redis_urls)."
            )
        store = RedisSessionStore(app.redis.from_(conn_name), clock=clock)
        app._session_store = store
        return store
    raise ValueError(f"Unsupported SESSION_DRIVER: {driver!r}.")
