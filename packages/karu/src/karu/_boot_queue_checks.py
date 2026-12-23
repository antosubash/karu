"""Boot-time validation for queue connections and unique jobs."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from karu.queue.connections import RedisQueueConnection

__all__ = ["validate_redis_queue_connections", "validate_unique_jobs"]


def validate_redis_queue_connections(
    opts: Any, cfg: Any, queue_connections: Mapping[str, Any], errors: list[Exception]
) -> None:
    known = set(opts.redis_urls or {})
    if cfg.redis.url.get_secret_value().strip():
        known.add("default")
    if cfg.cache.url.get_secret_value().strip():
        known.add("cache")
    for name, item in queue_connections.items():
        if isinstance(item, RedisQueueConnection) and item.redis not in known:
            errors.append(
                ValueError(
                    f"queue connection {name!r} uses Redis connection {item.redis!r}, which is "
                    f"not configured (known: {', '.join(sorted(known)) or 'none'}); set REDIS_URL "
                    "or pass options.redis_urls."
                )
            )


def validate_unique_jobs(
    opts: Any,
    cfg: Any,
    jobs: tuple[Any, ...],
    queue_connections: Mapping[str, Any],
    errors: list[Exception],
) -> None:
    """Fail at boot when a unique job runs on a shared queue with a process-local cache.

    ``QueueManager`` already refuses this at dispatch; the config makes it knowable at startup."""
    driver = str(cfg.queue.driver).strip().lower()
    instance = queue_connections.get(driver)
    shared = driver in ("redis", "database", "sqs") or bool(getattr(instance, "is_shared", False))
    stores = opts.cache_stores
    memory_cache = not stores and str(cfg.cache.driver).strip().lower() == "memory"
    if not (shared and memory_cache):
        return
    unique = sorted(
        str(getattr(j, "__karu_job_name__", None) or getattr(j, "__name__", j))
        for j in jobs
        if getattr(j, "unique", False) is True
    )
    if unique:
        errors.append(
            ValueError(
                f"Unique job(s) {', '.join(unique)} need a shared cache store, but QUEUE_DRIVER="
                f"{driver!r} is shared across processes and CACHE_DRIVER is 'memory'. "
                "Set CACHE_DRIVER=redis (or database/file) or drop unique=True."
            )
        )
