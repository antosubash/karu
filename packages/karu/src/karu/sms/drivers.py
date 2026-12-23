"""SMS delivery drivers: Memory, Log, Twilio, and Vonage (over karu.httpclient)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from karu._internal.json import SecretStr
from karu._internal.outbound import outbound_http_client, unwrap_secret, validate_https_url
from karu.httpclient.client import Client
from karu.httpclient.errors import HttpClientError, HttpConnectionError
from karu.sms.types import SmsError, SmsMessage, SmsReceipt

__all__ = [
    "LogSmsDriver",
    "MemorySmsDriver",
    "TelnyxSmsDriver",
    "TwilioSmsDriver",
    "VonageSmsDriver",
]

_TWILIO_SID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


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
        if not self.account_sid or not _TWILIO_SID_RE.fullmatch(self.account_sid):
            raise ValueError(
                f"TwilioSmsDriver requires a valid account_sid (got {self.account_sid!r})."
            )
        encoded_sid = quote(self.account_sid, safe="")
        raw_url = (
            self.endpoint_url
            if self.endpoint_url is not None and self.endpoint_url.strip()
            else f"https://api.twilio.com/2010-04-01/Accounts/{encoded_sid}/Messages.json"
        )
        self._endpoint = validate_https_url(
            raw_url, label="TwilioSmsDriver", allow_http=self.allow_http_for_testing
        )

    @property
    def endpoint(self) -> str:
        return self._endpoint

    async def send(self, message: SmsMessage) -> SmsReceipt:
        token = unwrap_secret(self.auth_token).strip()
        if not token:
            raise SmsError("TwilioSmsDriver requires a non-empty auth_token.")
        sender = (message.from_ or self.from_number).strip()
        if not sender:
            raise SmsError("TwilioSmsDriver requires a non-empty from_number or message.from_.")

        async with outbound_http_client(self.http_client, timeout=self.timeout) as base_client:
            req_client = (
                base_client.with_basic_auth(self.account_sid, token).as_form().accept_json()
            )
            try:
                response = await req_client.post(
                    self._endpoint,
                    data={"To": message.to, "From": sender, "Body": message.body},
                )
            except (HttpClientError, HttpConnectionError) as exc:
                raise SmsError(f"Twilio API request failed: {exc}") from exc

        if response.status < 200 or response.status >= 300:
            raise SmsError(f"Twilio API rejected SMS with HTTP {response.status}.")

        try:
            raw_data = response.json() if response.body.strip() else {}
        except ValueError as exc:
            raise SmsError("Twilio API returned invalid JSON.") from exc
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
        self._endpoint = validate_https_url(
            self.endpoint_url, label="VonageSmsDriver", allow_http=self.allow_http_for_testing
        )

    @property
    def endpoint(self) -> str:
        return self._endpoint

    async def send(self, message: SmsMessage) -> SmsReceipt:
        secret = unwrap_secret(self.api_secret).strip()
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
        async with outbound_http_client(self.http_client, timeout=self.timeout) as base_client:
            try:
                response = await base_client.accept_json().post(self._endpoint, json=payload)
            except (HttpClientError, HttpConnectionError) as exc:
                raise SmsError(f"Vonage API request failed: {exc}") from exc

        if response.status < 200 or response.status >= 300:
            raise SmsError(f"Vonage API rejected SMS with HTTP {response.status}.")

        try:
            raw_data = response.json() if response.body.strip() else {}
        except ValueError as exc:
            raise SmsError("Vonage API returned invalid JSON.") from exc
        data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
        messages = data.get("messages")
        if not isinstance(messages, list) or not messages or not isinstance(messages[0], dict):
            raise SmsError("Vonage API returned an empty or malformed messages payload.")
        first = messages[0]
        if "status" not in first:
            raise SmsError("Vonage API response is missing message status.")
        status_code = str(first["status"])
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


@dataclass(slots=True)
class TelnyxSmsDriver:
    """Telnyx Messaging v2 API SMS driver using Bearer auth over ``karu.httpclient``."""

    api_key: str | SecretStr = field(repr=False)
    from_number: str = ""
    messaging_profile_id: str | None = field(default=None, kw_only=True)
    endpoint_url: str = field(default="https://api.telnyx.com/v2/messages", kw_only=True)
    http_client: Client | None = field(default=None, kw_only=True, repr=False)
    timeout: float = field(default=15.0, kw_only=True)
    allow_http_for_testing: bool = field(default=False, kw_only=True)
    _endpoint: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.from_number = self.from_number.strip()
        if self.messaging_profile_id is not None:
            cleaned = self.messaging_profile_id.strip()
            self.messaging_profile_id = cleaned or None
        self._endpoint = validate_https_url(
            self.endpoint_url, label="TelnyxSmsDriver", allow_http=self.allow_http_for_testing
        )

    @property
    def endpoint(self) -> str:
        return self._endpoint

    async def send(self, message: SmsMessage) -> SmsReceipt:
        token = unwrap_secret(self.api_key).strip()
        if not token:
            raise SmsError("TelnyxSmsDriver requires a non-empty api_key.")
        sender = (message.from_ or self.from_number).strip()
        if not sender:
            raise SmsError("TelnyxSmsDriver requires a non-empty from_number or message.from_.")

        payload: dict[str, Any] = {
            "from": sender,
            "to": message.to,
            "text": message.body,
        }
        if self.messaging_profile_id:
            payload["messaging_profile_id"] = self.messaging_profile_id

        async with outbound_http_client(self.http_client, timeout=self.timeout) as base_client:
            req_client = base_client.with_token(token).accept_json()
            try:
                response = await req_client.post(self._endpoint, json=payload)
            except (HttpClientError, HttpConnectionError) as exc:
                raise SmsError(f"Telnyx API request failed: {exc}") from exc

        if response.status < 200 or response.status >= 300:
            raise SmsError(f"Telnyx API rejected SMS with HTTP {response.status}.")

        try:
            raw_data = response.json() if response.body.strip() else {}
        except ValueError as exc:
            raise SmsError("Telnyx API returned invalid JSON.") from exc
        data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
        raw_inner = data.get("data")
        inner: dict[str, Any] = raw_inner if isinstance(raw_inner, dict) else data
        status = "queued"
        to_entries = inner.get("to")
        if isinstance(to_entries, list) and to_entries and isinstance(to_entries[0], dict):
            raw_status = to_entries[0].get("status")
            if isinstance(raw_status, str) and raw_status.strip():
                status = raw_status.strip()
        else:
            direct_status = inner.get("status")
            if isinstance(direct_status, str) and direct_status.strip():
                status = direct_status.strip()
        return SmsReceipt(
            provider="telnyx",
            message_id=str(inner.get("id", "")),
            to=message.to,
            status=status,
            raw=data,
        )
