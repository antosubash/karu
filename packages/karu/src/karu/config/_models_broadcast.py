"""Broadcasting configuration dataclass and its env loader (BROADCAST_*)."""

from __future__ import annotations

from dataclasses import dataclass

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


def broadcast_from_env(env: Env, base: BroadcastConfig) -> BroadcastConfig:
    """Read BROADCAST_DRIVER/REDIS_CONNECTION/PREFIX/OUTBOX_SIZE/QUEUE/QUEUE_CONNECTION."""
    return BroadcastConfig(
        driver=env.string("BROADCAST_DRIVER", base.driver).strip().lower(),
        redis_connection=env.string("BROADCAST_REDIS_CONNECTION", base.redis_connection).strip(),
        prefix=env.string("BROADCAST_PREFIX", base.prefix).strip(),
        outbox_size=env.int_("BROADCAST_OUTBOX_SIZE", base.outbox_size),
        queue=env.string("BROADCAST_QUEUE", base.queue).strip(),
        queue_connection=env.string("BROADCAST_QUEUE_CONNECTION", base.queue_connection).strip(),
    )


def server_workers_from_env(env: Env, default: int) -> int:
    """Read SERVER_WORKERS, falling back to uvicorn's WEB_CONCURRENCY, then default."""
    if env.has("SERVER_WORKERS") and env.string("SERVER_WORKERS").strip():
        return env.int_("SERVER_WORKERS", default)
    return env.int_("WEB_CONCURRENCY", default)
