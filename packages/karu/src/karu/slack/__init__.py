"""Karu Slack subsystem: JSON messages, Block Kit helpers, drivers, signature middleware."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from karu._internal.scope import require_app
from karu.slack.drivers import (
    ApiSlackDriver,
    LogSlackDriver,
    MemorySlackDriver,
    WebhookSlackDriver,
)
from karu.slack.interactions import (
    SlackAction,
    SlackInteraction,
    SlackInteractionJob,
    SlackInteractionRouter,
)
from karu.slack.manager import SlackManager
from karu.slack.middleware import VerifySlackSignature, sign_slack_request
from karu.slack.oauth import SlackOAuthInstall, authorize_url, install
from karu.slack.types import (
    SlackDriver,
    SlackError,
    SlackMessage,
    SlackReceipt,
    context_block,
    divider_block,
    header_block,
    section_block,
)

__all__ = [
    "ApiSlackDriver",
    "LogSlackDriver",
    "MemorySlackDriver",
    "SlackAction",
    "SlackDriver",
    "SlackError",
    "SlackInteraction",
    "SlackInteractionJob",
    "SlackInteractionRouter",
    "SlackManager",
    "SlackMessage",
    "SlackOAuthInstall",
    "SlackReceipt",
    "VerifySlackSignature",
    "WebhookSlackDriver",
    "authorize_url",
    "context_block",
    "divider_block",
    "header_block",
    "install",
    "section_block",
    "send",
    "sign_slack_request",
]


async def send(
    message: SlackMessage | str,
    *,
    channel: str | None = None,
    blocks: Sequence[dict[str, Any]] = (),
    username: str | None = None,
    thread_ts: str | None = None,
) -> SlackReceipt:
    """Send a Slack message using the active UnitScope's ``app.slack`` manager."""
    app = require_app("karu.slack.send")
    return await app.slack.send(
        message,
        channel=channel,
        blocks=blocks,
        username=username,
        thread_ts=thread_ts,
    )
