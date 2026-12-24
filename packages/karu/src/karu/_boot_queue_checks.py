"""Boot-time validation for queue connections, unique jobs, and debounced jobs."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from karu.queue.connections import RedisQueueConnection

__all__ = ["validate_cache_backed_jobs", "validate_redis_queue_connections"]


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


def validate_cache_backed_jobs(
    opts: Any,
    cfg: Any,
    jobs: tuple[Any, ...],
    queue_connections: Mapping[str, Any],
    errors: list[Exception],
) -> None:
    """Fail at boot when a unique or debounced job needs a shared cache and has a local one.

    ``QueueManager`` already refuses this at dispatch; the config makes it knowable at startup."""
    driver = str(cfg.queue.driver).strip().lower()
    instance = queue_connections.get(driver)
    shared = driver in ("redis", "database") or bool(getattr(instance, "is_shared", False))
    if opts.cache_stores:
        return
    cache = str(cfg.cache.driver).strip().lower()
    if cache == "discard" and driver not in ("sync", "discard"):
        if names := _jobs_with(jobs, "debounce_for"):
            errors.append(
                ValueError(
                    f"Debounced job(s) {names} need a cache store, but CACHE_DRIVER is 'discard', "
                    "which stores nothing. Set another CACHE_DRIVER or drop debounce_for."
                )
            )
        return
    if not (shared and cache == "memory"):
        return
    for label, option in (("Unique", "unique"), ("Debounced", "debounce_for")):
        if names := _jobs_with(jobs, option):
            errors.append(
                ValueError(
                    f"{label} job(s) {names} need a shared cache store, but "
                    f"QUEUE_DRIVER={driver!r} is shared across processes and CACHE_DRIVER is "
                    f"'memory'. Set CACHE_DRIVER=redis (or database/file) or drop {option}."
                )
            )


def _jobs_with(jobs: tuple[Any, ...], option: str) -> str:
    return ", ".join(
        sorted(
            str(getattr(j, "__karu_job_name__", None) or getattr(j, "__name__", j))
            for j in jobs
            if _option_set(getattr(j, option, None))
        )
    )


def _option_set(value: Any) -> bool:
    return value is True or (isinstance(value, (int, float)) and value > 0)
