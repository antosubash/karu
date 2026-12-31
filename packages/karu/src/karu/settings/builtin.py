"""Built-in framework runtime settings seeded from Config defaults."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from karu.settings.types import Setting

if TYPE_CHECKING:
    from karu.config.models import Config

__all__ = ["builtin_settings"]


def _check_timezone(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Timezone cannot be empty.")
    try:
        ZoneInfo(cleaned)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown timezone: {cleaned!r}.") from exc
    return cleaned


def _check_non_negative(value: float) -> float:
    if value < 0:
        raise ValueError(f"Timeout must be 0 or more seconds, got {value}.")
    return value


def _check_non_empty(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Value cannot be empty.")
    return cleaned


def builtin_settings(cfg: Config) -> tuple[Setting[Any], ...]:
    """Return Karu's built-in runtime settings, using ``cfg`` for their defaults."""
    return (
        Setting(
            key="app.name",
            default=cfg.app.name,
            label="Application name",
            description="Display name of the application.",
            group="app",
            validator=_check_non_empty,
        ),
        Setting(
            key="app.locale",
            default=cfg.app.locale,
            label="Default locale",
            description="Fallback language code when a visitor has no preference.",
            group="app",
            validator=_check_non_empty,
        ),
        Setting(
            key="app.timezone",
            default=cfg.app.timezone,
            label="Timezone",
            description="IANA timezone name used for formatting dates and schedules.",
            group="app",
            validator=_check_timezone,
        ),
        Setting(
            key="mail.from_address",
            default=cfg.mail.from_address,
            label="Mail from address",
            description="Default sender email address for outgoing mail.",
            group="mail",
            validator=_check_non_empty,
        ),
        Setting(
            key="mail.from_name",
            default=cfg.mail.from_name or "",
            label="Mail from name",
            description="Default sender display name (empty falls back to the app brand name).",
            group="mail",
        ),
        Setting(
            key="ai.model",
            default=cfg.ai.model,
            label="Default AI model",
            description="Model ID passed to Pydantic AI (e.g. anthropic:claude-sonnet-5-6).",
            group="ai",
        ),
        Setting(
            key="ai.embedding_model",
            default=cfg.ai.embedding_model,
            label="Default AI embedding model",
            description="Embedding model ID for Pydantic AI (e.g. openai:text-embedding-3-small).",
            group="ai",
        ),
        Setting(
            key="ai.timeout",
            default=cfg.ai.timeout,
            label="AI request timeout",
            description="Seconds one request to a model may take (0 for no limit).",
            group="ai",
            validator=_check_non_negative,
        ),
        Setting(
            key="ai.trace_content",
            default=cfg.ai.trace_content,
            label="Trace AI content",
            description="Include prompts and model answers in telemetry traces.",
            group="ai",
        ),
    )
