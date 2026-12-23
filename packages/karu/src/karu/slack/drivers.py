"""Slack delivery drivers: Memory, Log, Incoming Webhook, and Web API (karu.httpclient)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from karu._internal.json import SecretStr
from karu.httpclient.client import Client
from karu.httpclient.errors import HttpClientError, HttpConnectionError
from karu.slack.types import SlackError, SlackMessage, SlackReceipt

__all__ = [
    "ApiSlackDriver",
    "LogSlackDriver",
    "MemorySlackDriver",
    "WebhookSlackDriver",
]


def _validate_slack_endpoint(url: str, driver_name: str, allow_http: bool) -> str:
    cleaned = url.strip()
    scheme = urlsplit(cleaned).scheme.lower()
    if scheme != "https" and not (allow_http and scheme == "http"):
        raise ValueError(f"{driver_name} requires an https:// URL (got {url!r}).")
    return cleaned


class MemorySlackDriver:
    """In-memory Slack driver storing sent messages and receipts for tests."""

    def __init__(self) -> None:
        self.messages: list[SlackMessage] = []
        self.receipts: list[SlackReceipt] = []

    async def send(self, message: SlackMessage) -> SlackReceipt:
        self.messages.append(message)
        ts = f"mem-{len(self.messages)}"
        receipt = SlackReceipt(
            provider="memory",
            message_id=ts,
            channel=message.channel,
            ts=ts,
        )
        self.receipts.append(receipt)
        return receipt

    def clear(self) -> None:
        self.messages.clear()
        self.receipts.clear()


class LogSlackDriver:
    """Write outbound Slack message summaries to a structured/stdlib logger."""

    def __init__(self, logger: Any = None) -> None:
        self._logger: Any = logger if logger is not None else logging.getLogger("karu.slack")
        self._counter = 0

    async def send(self, message: SlackMessage) -> SlackReceipt:
        self._counter += 1
        msg_id = f"log-{self._counter}"
        if hasattr(self._logger, "bind"):
            self._logger.info(
                "slack.sent",
                channel=message.channel,
                text_length=len(message.text),
                blocks=len(message.blocks),
            )
        else:
            self._logger.info(
                "slack.sent channel=%s text_length=%d blocks=%d",
                message.channel,
                len(message.text),
                len(message.blocks),
            )
        return SlackReceipt(
            provider="log",
            message_id=msg_id,
            channel=message.channel,
            ts=msg_id,
        )


@dataclass(slots=True)
class WebhookSlackDriver:
    """Deliver Slack messages to an Incoming Webhook URL over ``karu.httpclient``."""

    webhook_url: str | SecretStr = field(repr=False)
    http_client: Client | None = field(default=None, kw_only=True, repr=False)
    timeout: float = field(default=15.0, kw_only=True)
    allow_http_for_testing: bool = field(default=False, kw_only=True)

    def _resolved_url(self) -> str:
        raw = (
            self.webhook_url.get_secret_value()
            if isinstance(self.webhook_url, SecretStr)
            else self.webhook_url
        )
        return _validate_slack_endpoint(raw, "WebhookSlackDriver", self.allow_http_for_testing)

    def __post_init__(self) -> None:
        self._resolved_url()

    async def send(self, message: SlackMessage) -> SlackReceipt:
        url = self._resolved_url()
        payload = message.to_payload()
        client = (
            self.http_client if self.http_client is not None else Client().timeout(self.timeout)
        )
        owns_client = self.http_client is None
        try:
            response = await client.post(url, json=payload)
        except (HttpClientError, HttpConnectionError) as exc:
            raise SlackError(f"Slack webhook request failed: {exc}") from exc
        finally:
            if owns_client:
                await client.close()

        if response.status < 200 or response.status >= 300:
            raise SlackError(f"Slack webhook rejected message with HTTP {response.status}.")

        return SlackReceipt(
            provider="webhook",
            message_id="webhook-ok",
            channel=message.channel,
            raw={"body": response.text},
        )


@dataclass(slots=True)
class ApiSlackDriver:
    """Deliver Slack messages via Slack Web API ``chat.postMessage`` over ``karu.httpclient``."""

    bot_token: str | SecretStr = field(repr=False)
    default_channel: str | None = None
    endpoint_url: str = field(default="https://slack.com/api/chat.postMessage", kw_only=True)
    http_client: Client | None = field(default=None, kw_only=True, repr=False)
    timeout: float = field(default=15.0, kw_only=True)
    allow_http_for_testing: bool = field(default=False, kw_only=True)
    _endpoint: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if self.default_channel is not None:
            cleaned = self.default_channel.strip()
            self.default_channel = cleaned or None
        self._endpoint = _validate_slack_endpoint(
            self.endpoint_url, "ApiSlackDriver", self.allow_http_for_testing
        )

    @property
    def endpoint(self) -> str:
        return self._endpoint

    async def send(self, message: SlackMessage) -> SlackReceipt:
        token = (
            self.bot_token.get_secret_value()
            if isinstance(self.bot_token, SecretStr)
            else self.bot_token
        ).strip()
        if not token:
            raise SlackError("ApiSlackDriver requires a non-empty bot_token.")
        channel = message.channel or self.default_channel
        if not channel:
            raise SlackError("ApiSlackDriver requires a message channel or default_channel.")

        payload = message.to_payload(default_channel=channel)
        base_client = (
            self.http_client if self.http_client is not None else Client().timeout(self.timeout)
        )
        owns_client = self.http_client is None
        req_client = base_client.with_token(token).accept_json()
        try:
            response = await req_client.post(self._endpoint, json=payload)
        except (HttpClientError, HttpConnectionError) as exc:
            raise SlackError(f"Slack Web API request failed: {exc}") from exc
        finally:
            if owns_client:
                await base_client.close()

        if response.status < 200 or response.status >= 300:
            raise SlackError(f"Slack Web API rejected message with HTTP {response.status}.")

        raw_data = response.json() if response.body.strip() else {}
        data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
        if data.get("ok") is not True:
            err = str(data.get("error") or "unknown_error")
            raise SlackError(f"Slack Web API returned error: {err}")

        ts = str(data.get("ts", ""))
        return SlackReceipt(
            provider="api",
            message_id=ts,
            channel=str(data.get("channel") or channel),
            ts=ts or None,
            raw=data,
        )
