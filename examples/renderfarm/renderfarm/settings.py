"""Typed application settings derived from an immutable ``karu.config.Env`` snapshot."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from karu.config import Env

APP_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True, slots=True)
class Settings:
    """Render-farm specific knobs (everything else lives in ``karu.config.Config``)."""

    frame_ms: int
    storage_root: Path
    redis_url: str
    redis_queue_prefix: str

    @property
    def has_redis(self) -> bool:
        return bool(self.redis_url.strip())


def settings_from_env(env: Env) -> Settings:
    raw_storage = Path(env.string("RENDERFARM_STORAGE", "storage"))
    storage = raw_storage if raw_storage.is_absolute() else APP_ROOT / raw_storage
    return Settings(
        frame_ms=max(0, env.int_("RENDERFARM_FRAME_MS", 50)),
        storage_root=storage,
        redis_url=env.string("REDIS_URL", ""),
        redis_queue_prefix=env.string("RENDERFARM_REDIS_QUEUE_PREFIX", "renderfarm:q:"),
    )
