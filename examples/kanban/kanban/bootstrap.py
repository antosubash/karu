"""Explicit application wiring: every package, service, listener and driver is named here."""

from __future__ import annotations

from pathlib import Path

from kanban import routes
from kanban.auth import AuthService
from kanban.events import LISTENERS
from kanban.migrations import MIGRATIONS
from kanban.models import MORPHS
from kanban.realtime import BoardRealtime
from kanban.seeders import SEEDERS
from kanban.sessions import LazyRedisSessionStore
from karu import Options, Routes
from karu.config import Env, read_env
from karu.head import HeadConfig
from karu.session import MemorySessionStore

ROOT = Path(__file__).resolve().parent.parent


def create_options(env: Env | None = None) -> Options:
    """Build ``Options`` without touching ``os.environ``.

    ``SESSION_DRIVER=redis`` selects a Redis session store shared by every node;
    ``CACHE_DRIVER=redis`` (+ ``REDIS_URL``) shares the cache the same way.
    """
    resolved = env if env is not None else read_env(ROOT)
    driver = resolved.string("SESSION_DRIVER", "memory")
    session_store = LazyRedisSessionStore() if driver == "redis" else MemorySessionStore()
    auth = AuthService()
    return Options(
        env=resolved,
        routes=Routes(web=lambda r: routes.web(r, auth), api=routes.api),
        middleware=routes.configure_middleware,
        migrations=MIGRATIONS,
        seeders=SEEDERS,
        morphs=MORPHS,
        listeners=LISTENERS,
        services=(auth, BoardRealtime()),
        session_store=session_store,
        head=HeadConfig(site_name="Kanban Live", title_template="{title} · {site}"),
        views_path=str(ROOT / "resources" / "views"),
        public_path=str(ROOT / "public"),
    )
