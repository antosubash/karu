"""Exceptions raised by the Karu async subprocess runner."""

from __future__ import annotations

from typing import Any

from karu._internal.errors import KaruError

__all__ = ["ProcessError", "ProcessTimeoutError"]


class ProcessError(KaruError):
    """Raised when a subprocess exits with a non-zero return code."""

    def __init__(self, result: Any, message: str | None = None) -> None:
        self.result = result
        if message is None:
            returncode = getattr(result, "returncode", "unknown")
            stderr = getattr(result, "stderr", "")
            detail = f": {stderr.strip()}" if isinstance(stderr, str) and stderr.strip() else ""
            message = f"Process failed with exit code {returncode}{detail}"
        super().__init__(message)


class ProcessTimeoutError(ProcessError):
    """Raised when a subprocess exceeds its wall-clock timeout or idle timeout."""
