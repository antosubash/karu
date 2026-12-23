"""Per-App SlackManager holding the active Slack driver (zero global state)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from karu.slack.drivers import LogSlackDriver
from karu.slack.types import SlackDriver, SlackMessage, SlackReceipt

__all__ = ["SlackManager"]


class SlackManager:
    """Per-application Slack manager wrapping a single SlackDriver."""

    def __init__(
        self,
        driver: SlackDriver | None = None,
        *,
        default_channel: str | None = None,
        logger: Any = None,
    ) -> None:
        self._driver: SlackDriver = driver if driver is not None else LogSlackDriver(logger=logger)
        self._default_channel: str | None = (
            default_channel.strip()
            if isinstance(default_channel, str) and default_channel.strip()
            else None
        )
        self._interaction_router: Any = None

    @property
    def driver(self) -> SlackDriver:
        return self._driver

    @property
    def default_channel(self) -> str | None:
        return self._default_channel

    @property
    def interaction_router(self) -> Any:
        return self._interaction_router

    def set_interaction_router(self, router: Any) -> None:
        """Bind a per-App ``SlackInteractionRouter`` for queued interaction jobs."""
        self._interaction_router = router

    def swap_driver(self, driver: SlackDriver) -> SlackDriver:
        """Replace the active SlackDriver and return the previous one."""
        previous = self._driver
        self._driver = driver
        return previous

    async def send(
        self,
        message: SlackMessage | str,
        *,
        channel: str | None = None,
        blocks: Sequence[dict[str, Any]] = (),
        username: str | None = None,
        thread_ts: str | None = None,
    ) -> SlackReceipt:
        """Send a ``SlackMessage`` or plain text string through the configured driver."""
        if isinstance(message, SlackMessage):
            resolved = message
            target_channel = channel or self._default_channel
            if resolved.channel is None and target_channel is not None:
                resolved = replace(resolved, channel=target_channel)
            if blocks and not resolved.blocks:
                resolved = replace(resolved, blocks=tuple(dict(b) for b in blocks))
            if username is not None and resolved.username is None:
                resolved = replace(resolved, username=username)
            if thread_ts is not None and resolved.thread_ts is None:
                resolved = replace(resolved, thread_ts=thread_ts)
        else:
            resolved = SlackMessage(
                text=message,
                channel=channel if channel is not None else self._default_channel,
                blocks=tuple(dict(b) for b in blocks),
                username=username,
                thread_ts=thread_ts,
            )
        return await self._driver.send(resolved)
