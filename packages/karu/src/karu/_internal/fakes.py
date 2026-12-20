"""Lazy ambient test-fake lookups without eagerly importing karu.testing."""

from __future__ import annotations

import sys
from typing import Any

__all__ = ["active_http_fake", "active_process_fake", "resolve_http_transport"]


def active_http_fake() -> Any:
    """Return the active HttpFake if karu.testing.httpclient is loaded, else None."""
    mod = sys.modules.get("karu.testing.httpclient")
    return mod.current_http_fake() if mod is not None else None


def resolve_http_transport(explicit: Any = None) -> Any:
    """Return explicit transport if set, otherwise active HttpFake transport, else None."""
    if explicit is not None:
        return explicit
    fake = active_http_fake()
    return fake.transport() if fake is not None else None


def active_process_fake() -> Any:
    """Return the active ProcessFake if karu.testing.process is loaded, else None."""
    mod = sys.modules.get("karu.testing.process")
    return mod.current_process_fake() if mod is not None else None
