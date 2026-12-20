"""Redis-backed session store (own key prefix) and cookie→user resolution for WebSockets."""

from __future__ import annotations

from typing import Any

from karu._internal.scope import require_app
from karu.cookie import decrypt as decrypt_cookie
from karu.redis import RedisSessionStore
from karu.session import is_valid_session_id

SESSION_PREFIX = "kanban:sess:"


class LazyRedisSessionStore:
    """Resolve a ``RedisSessionStore`` on the active App the first time it is needed.

    ``Options`` is built before the App (and its event loop) exists, so the Redis client
    cannot be created in ``bootstrap.py``. The prefix keeps all keys under ``kanban:``.
    """

    def __init__(self, prefix: str = SESSION_PREFIX) -> None:
        self._prefix = prefix
        self._inner: RedisSessionStore | None = None

    def _store(self) -> RedisSessionStore:
        if self._inner is None:
            app = require_app("kanban.sessions")
            self._inner = RedisSessionStore(
                app.redis.from_("default"), prefix=self._prefix, clock=app.clock
            )
        return self._inner

    async def read(self, session_id: str) -> dict[str, Any] | None:
        return await self._store().read(session_id)

    async def write(
        self,
        session_id: str,
        data: dict[str, Any],
        lifetime: float,
        *,
        user_id: str | int | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        del ip_address, user_agent  # RedisSessionStore indexes by user id only
        await self._store().write(session_id, data, lifetime, user_id=user_id)

    async def destroy(self, session_id: str) -> bool:
        return await self._store().destroy(session_id)

    async def gc(self) -> int:
        return await self._store().gc()

    async def invalidate_user_sessions(self, user_id: str | int) -> int:
        return await self._store().invalidate_user_sessions(user_id)


async def session_user_id(ws: Any) -> int | None:
    """Resolve the logged-in user id from the encrypted session cookie of a WebSocket.

    HTTP middleware (``EncryptCookies`` / ``StartSession``) does not run for WebSocket
    handshakes, so the cookie is decrypted and the session store read by hand.
    """
    app = ws.app
    name = str(app.config.session.cookie)
    raw = ws.cookies.get(name)
    if not raw or app.encrypter is None:
        return None
    try:
        sid = decrypt_cookie(name, raw, app.encrypter)
    except Exception:
        return None
    store = app._session_store
    if not is_valid_session_id(sid) or store is None:
        return None
    data = await store.read(sid)
    if not data:
        return None
    uid = data.get("_user_id", data.get("user_id"))
    return int(uid) if isinstance(uid, (int, str)) and str(uid).isdigit() else None
