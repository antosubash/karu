"""API key issuing, hashing and lookup."""

from __future__ import annotations

import hashlib
import secrets
from typing import Any

from karu import model, once_for
from pulse.models import ApiKey
from pulse.runtime import current_app

__all__ = ["KEY_CACHE_TTL", "cache_key", "find_key", "hash_key", "issue_key"]

KEY_CACHE_TTL = 30.0

KEY_PREFIX = "pk_"


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def issue_key(name: str, rate_limit: int) -> tuple[ApiKey, str]:
    """Create a key row and return it with the plaintext key (shown exactly once)."""
    plain = KEY_PREFIX + secrets.token_urlsafe(24)
    row = await model.create(
        ApiKey,
        {
            "name": name,
            "key_hash": hash_key(plain),
            "key_prefix": plain[:8],
            "rate_limit": rate_limit,
            "active": True,
        },
    )
    return row, plain


def cache_key(key_hash: str) -> str:
    return f"apikey:{key_hash}"


@once_for
async def find_key(key_hash: str) -> ApiKey | None:
    """Resolve a key hash: per-unit memoized (``once_for``) over a 30s shared cache entry."""
    cache = current_app().cache

    async def _load() -> dict[str, Any] | None:
        row = await model.query(ApiKey).where("key_hash", key_hash).where("active", True).first()
        if row is None or row.id is None:
            return None
        return {"id": row.id, "name": row.name, "rate_limit": row.rate_limit}

    data = await cache.remember(cache_key(key_hash), KEY_CACHE_TTL, _load)
    if data is None:
        return None
    return ApiKey(
        id=int(data["id"]),
        name=str(data["name"]),
        key_hash=key_hash,
        key_prefix="",
        rate_limit=int(data["rate_limit"]),
    )
