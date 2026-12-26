"""Lazy SessionStore resolution from the active App and SESSION_DRIVER config."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from karu._internal.clock import AppClockProxy
from karu._internal.redis_config import connection_for
from karu.session.session import Session
from karu.session.stores import (
    CookieSessionStore,
    FileSessionStore,
    MemorySessionStore,
    SessionStore,
)
from karu.web.request import Request

SESSION_STORE_SCOPE_KEY = "karu.session_store"

__all__ = [
    "SESSION_STORE_SCOPE_KEY",
    "is_still_stored",
    "request_session_store",
    "resolve_session_store",
]


def request_session_store(request: Request) -> Any:
    """Return the session store attached to the request scope, else the App's own store."""
    active = request.scope.get(SESSION_STORE_SCOPE_KEY)
    if active is not None:
        return active
    return getattr(request.app, "_session_store", None) if request.app is not None else None


async def is_still_stored(request: Request, session: Session) -> bool:
    """Return whether no logout has destroyed the stored session that ``session`` continues.

    A cookie session is only in the browser, so nothing can end it.
    """
    store = request_session_store(request)
    if session.loaded_id is None or store is None or isinstance(store, CookieSessionStore):
        return True
    return await store.read(session.loaded_id) is not None


def _cache_resolved(app: Any, key: tuple[Any, ...], factory: Any) -> SessionStore:
    cache: dict[tuple[Any, ...], SessionStore] | None = getattr(
        app, "_resolved_session_stores", None
    )
    if cache is None:
        cache = {}
        app._resolved_session_stores = cache
    existing = cache.get(key)
    if existing is not None:
        return existing
    store: SessionStore = factory()
    cache[key] = store
    return store


def _record_scope_store(request: Request, store: SessionStore) -> SessionStore:
    if isinstance(request.scope, dict):
        request.scope[SESSION_STORE_SCOPE_KEY] = store
    return store


def resolve_session_store(request: Request, scfg: Any, cookie_name: str) -> SessionStore:
    """Resolve a SessionStore lazily from explicit app._session_store or scfg.driver."""
    app = request.app
    if app is None:
        raise RuntimeError("StartSession(store=None) requires an active App on the request.")
    existing = getattr(app, "_session_store", None)
    if existing is not None:
        return _record_scope_store(request, existing)

    driver = getattr(scfg, "driver", "cookie")
    clock = AppClockProxy(app)
    if driver == "cookie":
        encrypter = getattr(app, "encrypter", None)
        if encrypter is None:
            raise RuntimeError(
                "SESSION_DRIVER='cookie' requires an active Encrypter (set APP_KEY)."
            )
        return _record_scope_store(
            request, CookieSessionStore(encrypter, cookie_name=cookie_name, clock=clock)
        )
    if driver == "database":
        from karu.session.database import DatabaseSessionStore

        return _record_scope_store(request, DatabaseSessionStore(app.db, clock=clock))
    if driver == "memory":
        return _record_scope_store(
            request,
            _cache_resolved(app, ("memory", cookie_name), lambda: MemorySessionStore(clock=clock)),
        )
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
        key = ("file", str(sessions_dir.resolve()))
        return _record_scope_store(
            request, _cache_resolved(app, key, lambda: FileSessionStore(sessions_dir, clock=clock))
        )
    if driver == "redis":
        from karu.redis.stores import RedisSessionStore

        conn_name = connection_for("session", app.redis.names())
        prefix = str(getattr(scfg, "prefix", "") or "karu_sess:")
        key = ("redis", conn_name, prefix)
        return _record_scope_store(
            request,
            _cache_resolved(
                app,
                key,
                lambda: RedisSessionStore(app.redis.from_(conn_name), prefix=prefix, clock=clock),
            ),
        )
    raise ValueError(f"Unsupported SESSION_DRIVER: {driver!r}.")
