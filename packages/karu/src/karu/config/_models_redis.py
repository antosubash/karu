"""Redis typed configuration and env loader (URL plus bounded connection pool)."""

from __future__ import annotations

from dataclasses import dataclass, field

from karu._internal.json import SecretStr
from karu.config.env import Env

__all__ = ["RedisConfig", "redis_from_env"]


@dataclass(frozen=True, slots=True)
class RedisConfig:
    url: SecretStr = field(default_factory=lambda: SecretStr(""))
    max_connections: int = 50
    pool_timeout: float = 5.0


def redis_from_env(env: Env, base: RedisConfig | None = None) -> RedisConfig:
    """Read REDIS_URL from the environment (pool sizing lives on RedisConfig)."""
    base = base or RedisConfig()
    return RedisConfig(
        url=env.secret("REDIS_URL", ""),
        max_connections=base.max_connections,
        pool_timeout=base.pool_timeout,
    )
