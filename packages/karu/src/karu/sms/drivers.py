"""SMS delivery drivers: Memory, Log, Twilio, and Vonage (over karu.httpclient)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from karu._internal.json import SecretStr
from karu.httpclient.client import Client
from karu.httpclient.errors import HttpClientError, HttpConnectionError
from karu.sms.types import SmsError, SmsMessage, SmsReceipt

__all__ = [
    "LogSmsDriver",
    "MemorySmsDriver",
    "TwilioSmsDriver",
    "VonageSmsDriver",
]


def _unwrap_secret(value: str | SecretStr) -> str:
    return value.get_secret_value() if isinstance(value, SecretStr) else str(value)


def _check_https_url(url: str, *, label: str, allow_http: bool) -> str:
    cleaned = url.strip()
    scheme = urlsplit(cleaned).scheme.lower()
    if scheme != "https" and not (allow_http and scheme == "http"):
        raise ValueError(f"{label} requires an https:// endpoint (got {url!r}).")
    return cleaned


class MemorySmsDriver:
    """In-memory SMS driver recording sent messages and receipts for tests."""

    def __init__(self) -> None:
        self.messages: list[SmsMessage] = []
        self.receipts: list[SmsReceipt] = []

    async def send(self, message: SmsMessage) -> SmsReceipt:
        self.messages.append(message)
        receipt = SmsReceipt(
            provider="memory",
            message_id=f"mem-{len(self.messages)}",
            to=message.to,
            status="sent",
        )
        self.receipts.append(receipt)
        return receipt

    def clear(self) -> None:
        self.messages.clear()
        self.receipts.clear()


class LogSmsDriver:
    """Write outbound SMS summaries to a structured/stdlib logger without sending."""

    def __init__(self, logger: Any = None) -> None:
        self._logger: Any = logger if logger is not None else logging.getLogger("karu.sms")
        self._counter = 0

    async def send(self, message: SmsMessage) -> SmsReceipt:
        self._counter += 1
        msg_id = f"log-{self._counter}"
        if hasattr(self._logger, "bind"):
            self._logger.info(
                "sms.sent",
                to=message.to,
                from_=message.from_,
                body_length=len(message.body),
            )
        else:
            self._logger.info(
                "sms.sent to=%s from=%s body_length=%d",
                message.to,
                message.from_,
                len(message.body),
            )
        return SmsReceipt(provider="log", message_id=msg_id, to=message.to, status="logged")


@dataclass(slots=True)
class TwilioSmsDriver:
    """Twilio REST API SMS driver using HTTP Basic Auth over ``karu.httpclient``."""

    account_sid: str
    auth_token: str | SecretStr = field(repr=False)
    from_number: str
    endpoint_url: str | None = field(default=None, kw_only=True)
    http_client: Client | None = field(default=None, kw_only=True, repr=False)
    timeout: float = field(default=15.0, kw_only=True)
    allow_http_for_testing: bool = field(default=False, kw_only=True)
    _endpoint: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.account_sid = self.account_sid.strip()
        self.from_number = self.from_number.strip()
        if not self.account_sid:
            raise ValueError("TwilioSmsDriver requires a non-empty account_sid.")
        raw_url = (
            self.endpoint_url
            if self.endpoint_url is not None and self.endpoint_url.strip()
            else f"https://api.twilio.com/2010-04-01/Accounts/{self.account_sid}/Messages.json"
        )
        self._endpoint = _check_https_url(
            raw_url, label="TwilioSmsDriver", allow_http=self.allow_http_for_testing
        )

    @property
    def endpoint(self) -> str:
        return self._endpoint

    async def send(self, message: SmsMessage) -> SmsReceipt:
        token = _unwrap_secret(self.auth_token).strip()
        if not token:
            raise SmsError("TwilioSmsDriver requires a non-empty auth_token.")
        sender = (message.from_ or self.from_number).strip()
        if not sender:
            raise SmsError("TwilioSmsDriver requires a non-empty from_number or message.from_.")

        base_client = (
            self.http_client if self.http_client is not None else Client().timeout(self.timeout)
        )
        owns_client = self.http_client is None
        req_client = base_client.with_basic_auth(self.account_sid, token).as_form().accept_json()
        try:
            response = await req_client.post(
                self._endpoint,
                data={"To": message.to, "From": sender, "Body": message.body},
            )
        except (HttpClientError, HttpConnectionError) as exc:
            raise SmsError(f"Twilio API request failed: {exc}") from exc
        finally:
            if owns_client:
                await base_client.close()

        if response.status < 200 or response.status >= 300:
            raise SmsError(f"Twilio API rejected SMS with HTTP {response.status}.")

        raw_data = response.json() if response.body.strip() else {}
        data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
        return SmsReceipt(
            provider="twilio",
            message_id=str(data.get("sid", "")),
            to=message.to,
            status=str(data.get("status", "queued")),
            raw=data,
        )


@dataclass(slots=True)
class VonageSmsDriver:
    """Vonage (Nexmo) SMS API driver using JSON POST over ``karu.httpclient``."""

    api_key: str
    api_secret: str | SecretStr = field(repr=False)
    from_number: str
    endpoint_url: str = field(default="https://rest.nexmo.com/sms/json", kw_only=True)
    http_client: Client | None = field(default=None, kw_only=True, repr=False)
    timeout: float = field(default=15.0, kw_only=True)
    allow_http_for_testing: bool = field(default=False, kw_only=True)
    _endpoint: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.api_key = self.api_key.strip()
        self.from_number = self.from_number.strip()
        if not self.api_key:
            raise ValueError("VonageSmsDriver requires a non-empty api_key.")
        self._endpoint = _check_https_url(
            self.endpoint_url, label="VonageSmsDriver", allow_http=self.allow_http_for_testing
        )

    @property
    def endpoint(self) -> str:
        return self._endpoint

    async def send(self, message: SmsMessage) -> SmsReceipt:
        secret = _unwrap_secret(self.api_secret).strip()
        if not secret:
            raise SmsError("VonageSmsDriver requires a non-empty api_secret.")
        sender = (message.from_ or self.from_number).strip()
        if not sender:
            raise SmsError("VonageSmsDriver requires a non-empty from_number or message.from_.")

        payload = {
            "api_key": self.api_key,
            "api_secret": secret,
            "from": sender,
            "to": message.to,
            "text": message.body,
        }
        base_client = (
            self.http_client if self.http_client is not None else Client().timeout(self.timeout)
        )
        owns_client = self.http_client is None
        try:
            response = await base_client.accept_json().post(self._endpoint, json=payload)
        except (HttpClientError, HttpConnectionError) as exc:
            raise SmsError(f"Vonage API request failed: {exc}") from exc
        finally:
            if owns_client:
                await base_client.close()

        if response.status < 200 or response.status >= 300:
            raise SmsError(f"Vonage API rejected SMS with HTTP {response.status}.")

        raw_data = response.json() if response.body.strip() else {}
        data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
        messages = data.get("messages")
        first: dict[str, Any] = (
            messages[0]
            if isinstance(messages, list) and messages and isinstance(messages[0], dict)
            else {}
        )
        status_code = str(first.get("status", "0"))
        if status_code != "0":
            err_text = str(first.get("error-text") or f"status {status_code}")
            raise SmsError(f"Vonage API rejected SMS: {err_text}")
        return SmsReceipt(
            provider="vonage",
            message_id=str(first.get("message-id", "")),
            to=message.to,
            status="sent",
            raw=data,
        )
