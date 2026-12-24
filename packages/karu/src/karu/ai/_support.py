"""Shared pieces of ``karu.ai`` that must load without the ``karu[ai]`` extra."""

from __future__ import annotations

from karu._internal.errors import KaruError

__all__ = ["AIError", "require_ai_extra"]


class AIError(KaruError):
    """Raised when ``karu.ai`` is not set up for what the app asks of it."""


def require_ai_extra() -> None:
    """Raise a helpful ``ImportError`` when Pydantic AI is not installed."""
    try:
        import pydantic_ai  # noqa: F401
    except ModuleNotFoundError as exc:
        if exc.name != "pydantic_ai":
            raise
        raise ImportError(
            "karu.ai needs Pydantic AI. Install the extra with `uv add 'karu[ai]'`, plus the "
            "provider you use, for example `uv add 'pydantic-ai-slim[anthropic]'`.",
            name="pydantic_ai",
        ) from exc
