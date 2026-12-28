"""Broadcasting configuration dataclass and its env loader (BROADCAST_*)."""

from __future__ import annotations

from dataclasses import dataclass

from karu.config._names import normalize_names
from karu.config.env import Env

__all__ = ["BROADCAST_DRIVERS", "BroadcastConfig", "broadcast_from_env", "server_workers_from_env"]

BROADCAST_DRIVERS = ("local", "redis", "log", "null")


@dataclass(frozen=True, slots=True)
class BroadcastConfig:
    driver: str = "local"
    redis_connection: str = "default"
    prefix: str = "karu_broadcast"
    outbox_size: int = 1024
    queue: str = ""
    queue_connection: str = ""
    history: int = 0
    history_ttl: float = 86400.0
    presence_ttl: float = 30.0
    presence_heartbeat: float = 10.0
    #: Extra browser origins allowed to open WebSockets ("*" = any). Same-origin, APP_URL and
    #: CORS_ALLOWED_ORIGINS are always allowed.
    allowed_origins: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        normalize_names(self, "driver")


def broadcast_from_env(env: Env, base: BroadcastConfig) -> BroadcastConfig:
    """Read BROADCAST_DRIVER from the environment (other options live on BroadcastConfig)."""
    return BroadcastConfig(
        driver=env.string("BROADCAST_DRIVER", base.driver),
        redis_connection=base.redis_connection,
        prefix=base.prefix,
        outbox_size=base.outbox_size,
        queue=base.queue,
        queue_connection=base.queue_connection,
        history=base.history,
        history_ttl=base.history_ttl,
        presence_ttl=base.presence_ttl,
        presence_heartbeat=base.presence_heartbeat,
        allowed_origins=base.allowed_origins,
    )


def server_workers_from_env(env: Env, default: int) -> int:
    """Read SERVER_WORKERS, falling back to uvicorn's WEB_CONCURRENCY, then default."""
    if env.has("SERVER_WORKERS") and env.string("SERVER_WORKERS").strip():
        return env.int_("SERVER_WORKERS", default)
    return env.int_("WEB_CONCURRENCY", default)
