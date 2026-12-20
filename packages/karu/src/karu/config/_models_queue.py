"""Queue configuration dataclass and its env loader (QUEUE_*)."""

from __future__ import annotations

from dataclasses import dataclass

from karu.config.env import Env

__all__ = ["QueueConfig", "queue_from_env"]


@dataclass(frozen=True, slots=True)
class QueueConfig:
    driver: str = "sync"
    default_queue: str = "default"
    retry_after: float = 90.0
    timeout: float = 60.0
    prefix: str = "karu_q:"


def queue_from_env(env: Env, base: QueueConfig) -> QueueConfig:
    """Read QUEUE_DRIVER/DEFAULT/RETRY_AFTER/TIMEOUT/PREFIX (validated at App boot)."""
    return QueueConfig(
        driver=env.string("QUEUE_DRIVER", base.driver),
        default_queue=env.string("QUEUE_DEFAULT", base.default_queue),
        retry_after=env.duration("QUEUE_RETRY_AFTER", base.retry_after),
        timeout=env.duration("QUEUE_TIMEOUT", base.timeout),
        prefix=env.string("QUEUE_PREFIX", base.prefix),
    )
