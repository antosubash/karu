"""Explicit application wiring for Pulse (``create_options`` is the only entry point)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from karu import Options, Registrar, Routes
from karu.config import Config, Env, read_env
from karu.middleware import MiddlewareStacks, TrustHosts
from karu.middleware.spoofing import SpoofMethods
from karu.queue import RedisDriver
from pulse import routes
from pulse.listeners import LISTENERS
from pulse.middleware import NoStore
from pulse.migrations import MIGRATIONS
from pulse.package import PulsePackage
from pulse.seeders import DemoSeeder
from pulse.settings import PulseSettings

ROOT = Path(__file__).resolve().parent.parent
QUEUE_REDIS_PREFIX = "pulse:q:"


def create_options(env: Env | None = None, *, logger: Any = None) -> Options:
    """Build ``Options`` from an env snapshot (``.env`` + process env unless one is given)."""
    env = env if env is not None else read_env(ROOT)
    settings = PulseSettings.from_env(env)

    def configure_middleware(stacks: MiddlewareStacks, cfg: Config) -> None:
        stacks.global_.replace(
            TrustHosts,
            TrustHosts(hosts=settings.trusted_hosts, app_url=cfg.app.url, env=cfg.app.env),
        )
        stacks.global_.remove(SpoofMethods)  # pure JSON API: no HTML form method spoofing
        stacks.api.append(NoStore())

    queue_connections: dict[str, object] = {}
    redis_clients: list[Any] = []
    if env.string("QUEUE_DRIVER", "sync") == "redis" and env.string("REDIS_URL"):
        import redis.asyncio as aioredis

        client = aioredis.from_url(env.string("REDIS_URL"))
        redis_clients.append(client)
        queue_connections["redis"] = RedisDriver(client, prefix=QUEUE_REDIS_PREFIX)

    def register(r: Registrar) -> None:
        for client in redis_clients:
            r.on_shutdown(client.aclose)

    return Options(
        env=env,
        packages=(PulsePackage(settings),),
        routes=Routes(api=routes.api, health="/up"),
        middleware=configure_middleware,
        migrations=MIGRATIONS,
        listeners=LISTENERS,
        seeders=(DemoSeeder,),
        queue_connections=queue_connections,
        register=register,
        logger=logger,
    )
