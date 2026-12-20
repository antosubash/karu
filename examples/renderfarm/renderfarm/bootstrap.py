"""Explicit application wiring for the Render Farm.

Everything that makes this app *distributed* is assembled here:

* ``QUEUE_DRIVER=database`` → default connection ``database`` (Postgres ``jobs`` table) and the
  ``DatabaseBatchStore`` (batches therefore work on *every* connection).
* an extra ``redis`` queue connection (``RedisDriver``) when ``REDIS_URL`` is set.
* a shared Redis cache (``CACHE_DRIVER=redis``) for unique jobs, overlap locks, rate limits and
  ``--isolated`` console commands.
"""

from __future__ import annotations

from typing import Any

from karu import Options, Registrar, Routes
from karu.config import Env, read_env
from karu.config.models import Config
from karu.crypt import Encrypter
from karu.package import Package
from karu.queue import RedisDriver
from karu.storage import LocalDisk
from renderfarm import listeners, routes
from renderfarm.commands import COMMANDS
from renderfarm.diagnostics.package import DiagnosticsPackage
from renderfarm.jobs import JOBS
from renderfarm.migrations import MIGRATIONS
from renderfarm.seeders import SceneSeeder
from renderfarm.services.render_service import RenderService
from renderfarm.settings import APP_ROOT, Settings, settings_from_env


class RenderFarmPackage:
    """Domain package; pulls in the diagnostics package as a child (parent-then-child order)."""

    def register(self, r: Registrar) -> None:
        r.packages(DiagnosticsPackage())
        r.jobs(*JOBS)
        r.commands(*COMMANDS)
        r.migrations(*MIGRATIONS)
        r.seeders(SceneSeeder)


def _disks(env: Env, settings: Settings) -> dict[str, Any]:
    encrypter = Encrypter(env.string("APP_KEY")) if env.string("APP_KEY") else None
    root = settings.storage_root
    return {
        # private: scenes + frame/output files; only reachable through signed URLs
        "local": LocalDisk(root / "app", public=False, url_prefix="/files", encrypter=encrypter),
        # public: thumbnails/summaries/previews served by /storage/{path...}
        "public": LocalDisk(root / "public", public=True, url_prefix="/storage"),
    }


def _queue_connections(env: Env, settings: Settings) -> tuple[dict[str, Any], list[Any]]:
    if not settings.has_redis:
        return {}, []
    import redis.asyncio as aioredis

    client = aioredis.from_url(settings.redis_url)
    driver = RedisDriver(
        client,
        prefix=settings.redis_queue_prefix,
        retry_after=env.duration("QUEUE_RETRY_AFTER", 90.0),
    )
    return {"redis": driver}, [client]


def create_options(env: Env | None = None) -> Options:
    """Build Options; pass a testing ``Env`` to run fully in-process (SQLite, memory cache)."""
    env = env if env is not None else read_env(APP_ROOT)
    settings = settings_from_env(env)
    connections, closeables = _queue_connections(env, settings)

    def configure(cfg: Config, _env: Env) -> Config:
        return cfg

    def register(r: Registrar) -> None:
        for client in closeables:
            r.on_shutdown(client.aclose)

    return Options(
        env=env,
        configure=configure,
        packages=(RenderFarmPackage(),),
        register=register,
        routes=Routes(web=routes.web, api=routes.api),
        services=(settings, RenderService()),
        listeners=listeners.LISTENERS,
        jobs=(),
        disks=_disks(env, settings),
        queue_connections=connections,
        views_path=str(APP_ROOT / "resources" / "views"),
        public_path=str(settings.storage_root / "public"),
    )


__all__ = ["Package", "RenderFarmPackage", "create_options"]
