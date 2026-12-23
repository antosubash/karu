"""AWS SES v2 outbound-emails transport signed with AWS SigV4 over karu.httpclient."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from karu._internal.json import SecretStr, encode_json
from karu._internal.sigv4 import sign_aws_v4
from karu.httpclient.client import Client
from karu.httpclient.errors import HttpClientError, HttpConnectionError
from karu.mail.message import MailError, Message

__all__ = ["SESTransport"]

_SES_V2_PATH = "/v2/email/outbound-emails"


def _resolve_ses_endpoint(region: str, endpoint_url: str | None, allow_http: bool) -> str:
    if endpoint_url is not None and endpoint_url.strip():
        base = endpoint_url.strip().rstrip("/")
        url = base if base.endswith(_SES_V2_PATH) else f"{base}{_SES_V2_PATH}"
    else:
        url = f"https://email.{region}.amazonaws.com{_SES_V2_PATH}"
    scheme = urlsplit(url).scheme.lower()
    if scheme != "https" and not (allow_http and scheme == "http"):
        raise ValueError(f"SESTransport requires an https:// endpoint (got {url!r}).")
    return url


@dataclass(slots=True)
class SESTransport:
    """Send RFC 2822 MIME emails via AWS SES v2 ``/v2/email/outbound-emails``."""

    region: str
    access_key_id: str
    secret_access_key: str | SecretStr = field(repr=False)
    session_token: str | SecretStr | None = field(default=None, kw_only=True, repr=False)
    endpoint_url: str | None = field(default=None, kw_only=True)
    http_client: Client | None = field(default=None, kw_only=True, repr=False)
    timeout: float = field(default=15.0, kw_only=True)
    allow_http_for_testing: bool = field(default=False, kw_only=True)
    _endpoint: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.region = self.region.strip()
        self.access_key_id = self.access_key_id.strip()
        if not self.region:
            raise ValueError("SESTransport requires a non-empty AWS region.")
        self._endpoint = _resolve_ses_endpoint(
            self.region, self.endpoint_url, self.allow_http_for_testing
        )

    @property
    def endpoint(self) -> str:
        return self._endpoint

    @staticmethod
    def _build_payload(message: Message) -> dict[str, Any]:
        raw_mime = message.to_email_message().as_bytes()
        destination: dict[str, list[str]] = {
            "ToAddresses": [a.format() for a in message.to],
        }
        if message.cc:
            destination["CcAddresses"] = [a.format() for a in message.cc]
        if message.bcc:
            destination["BccAddresses"] = [a.format() for a in message.bcc]
        return {
            "FromEmailAddress": message.from_address.format(),
            "Destination": destination,
            "Content": {
                "Raw": {
                    "Data": base64.b64encode(raw_mime).decode("ascii"),
                }
            },
        }

    async def send(self, message: Message) -> None:
        if not message.all_recipients():
            raise MailError("Cannot send email with no recipients.")
        secret = (
            self.secret_access_key.get_secret_value()
            if isinstance(self.secret_access_key, SecretStr)
            else self.secret_access_key
        )
        if not self.access_key_id or not secret.strip():
            raise MailError("SESTransport requires non-empty AWS credentials.")

        body_bytes = encode_json(self._build_payload(message))
        signed_headers = sign_aws_v4(
            "POST",
            self._endpoint,
            service="ses",
            region=self.region,
            access_key_id=self.access_key_id,
            secret_access_key=self.secret_access_key,
            session_token=self.session_token,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            body=body_bytes,
        )

        client = (
            self.http_client if self.http_client is not None else Client().timeout(self.timeout)
        )
        owns_client = self.http_client is None
        try:
            response = await client.post(
                self._endpoint,
                content=body_bytes,
                headers=signed_headers,
            )
        except (HttpClientError, HttpConnectionError) as exc:
            raise MailError(f"SES API request failed: {exc}") from exc
        finally:
            if owns_client:
                await client.close()

        if response.status < 200 or response.status >= 300:
            raise MailError(f"SES API rejected message with HTTP {response.status}.")
