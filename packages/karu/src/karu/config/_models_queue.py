"""Queue configuration dataclass and its env loader (QUEUE_*)."""

from __future__ import annotations

from dataclasses import dataclass

from karu.config._names import normalize_names
from karu.config.env import Env

__all__ = ["QueueConfig", "queue_from_env"]


@dataclass(frozen=True, slots=True)
class QueueConfig:
    driver: str = "sync"
    default_queue: str = "default"
    retry_after: float = 90.0
    timeout: float = 60.0
    prefix: str = "karu_q:"
    cache_store: str = ""

    def __post_init__(self) -> None:
        normalize_names(self, "driver")


def queue_from_env(env: Env, base: QueueConfig) -> QueueConfig:
    """Read QUEUE_DRIVER and QUEUE_CACHE_STORE from the environment."""
    return QueueConfig(
        driver=env.string("QUEUE_DRIVER", base.driver),
        default_queue=base.default_queue,
        retry_after=base.retry_after,
        timeout=base.timeout,
        prefix=base.prefix,
        cache_store=env.string("QUEUE_CACHE_STORE", base.cache_store).strip(),
    )
