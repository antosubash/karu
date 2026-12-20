"""Capability check for SessionStore.write signatures."""

from __future__ import annotations

import functools
import inspect
from typing import Any

__all__ = ["write_accepts_client_meta"]


@functools.cache
def write_accepts_client_meta(store_type: Any) -> bool:
    """Capability check: does ``store_type.write`` accept ip_address and user_agent keywords?"""
    try:
        params = inspect.signature(store_type.write).parameters
    except (AttributeError, TypeError, ValueError):
        return False
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return True
    return "ip_address" in params and "user_agent" in params
