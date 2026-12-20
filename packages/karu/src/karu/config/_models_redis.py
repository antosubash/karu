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
    """Read REDIS_URL / REDIS_MAX_CONNECTIONS / REDIS_POOL_TIMEOUT; collect invalid values."""
    base = base or RedisConfig()
    max_connections = env.int_("REDIS_MAX_CONNECTIONS", base.max_connections)
    if max_connections < 1:
        env.errors.append(ValueError(f"REDIS_MAX_CONNECTIONS must be >= 1, got {max_connections}"))
        max_connections = base.max_connections
    pool_timeout = env.duration("REDIS_POOL_TIMEOUT", base.pool_timeout)
    if pool_timeout <= 0:
        env.errors.append(ValueError(f"REDIS_POOL_TIMEOUT must be > 0 seconds, got {pool_timeout}"))
        pool_timeout = base.pool_timeout
    return RedisConfig(
        url=env.secret("REDIS_URL", ""), max_connections=max_connections, pool_timeout=pool_timeout
    )
