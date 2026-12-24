"""HMAC-SHA256 signatures that keep verifying while ``APP_KEY`` is being rotated."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Sequence

__all__ = ["sign_message", "verify_message"]


def sign_message(keys: Sequence[bytes], message: bytes) -> str:
    """Return the hex signature of ``message`` made with the current (first) key."""
    return hmac.new(keys[0], message, hashlib.sha256).hexdigest()


def verify_message(keys: Sequence[bytes], message: bytes, signature: str) -> bool:
    """Return True if any key, current or previous, produced ``signature``."""
    given = signature.encode("utf-8")
    return any(
        hmac.compare_digest(sign_message((key,), message).encode("ascii"), given) for key in keys
    )
