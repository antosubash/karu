"""Which Redis connections an app has, and which one a service uses. Needs no Redis client."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

__all__ = ["check_connection", "configured_urls", "connection_for"]


def configured_urls(options: Any, config: Any) -> dict[str, str]:
    """Each named Redis URL: REDIS_URL is ``default``, CACHE_URL is ``cache``, then the options."""
    urls = {
        "default": config.redis.url.get_secret_value().strip(),
        "cache": config.cache.url.get_secret_value().strip(),
    }
    return {name: url for name, url in urls.items() if url} | dict(options.redis_urls or {})


def connection_for(service: str, names: Collection[str]) -> str:
    """The connection called ``service``, or else ``default``. ``ValueError`` without either."""
    for name in (service, "default"):
        if name in names:
            return name
    variables = "CACHE_URL or REDIS_URL" if service == "cache" else "REDIS_URL"
    raise ValueError(
        f"{service.upper()}_DRIVER is 'redis' but no Redis connection is configured "
        f"(set {variables}, or pass options.redis_urls)."
    )


def check_connection(service: str, options: Any, config: Any, errors: list[Exception]) -> None:
    """Add to ``errors`` when ``service`` has no Redis connection to use."""
    try:
        connection_for(service, configured_urls(options, config))
    except ValueError as exc:
        errors.append(exc)
