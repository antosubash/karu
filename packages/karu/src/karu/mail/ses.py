"""AWS SES v2 outbound-emails transport signed with AWS SigV4 over karu.httpclient."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from typing import Any

from karu._internal.json import SecretStr, encode_json
from karu._internal.outbound import outbound_http_client, unwrap_secret, validate_https_url
from karu._internal.sigv4 import sign_aws_v4
from karu.httpclient.client import Client
from karu.httpclient.errors import HttpClientError, HttpConnectionError
from karu.mail.message import MailError, Message

__all__ = ["SESTransport"]

_SES_V2_PATH = "/v2/email/outbound-emails"
_AWS_REGION_RE = re.compile(r"^[a-z0-9-]+$")


def _resolve_ses_endpoint(region: str, endpoint_url: str | None, allow_http: bool) -> str:
    cleaned_region = region.strip()
    if not cleaned_region or not _AWS_REGION_RE.fullmatch(cleaned_region):
        raise ValueError(f"SESTransport requires a valid AWS region (got {region!r}).")
    if endpoint_url is not None and endpoint_url.strip():
        base = endpoint_url.strip().rstrip("/")
        url = base if base.endswith(_SES_V2_PATH) else f"{base}{_SES_V2_PATH}"
    else:
        url = f"https://email.{cleaned_region}.amazonaws.com{_SES_V2_PATH}"
    return validate_https_url(url, label="SESTransport", allow_http=allow_http)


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
        secret = unwrap_secret(self.secret_access_key)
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

        async with outbound_http_client(self.http_client, timeout=self.timeout) as client:
            try:
                response = await client.post(
                    self._endpoint,
                    content=body_bytes,
                    headers=signed_headers,
                )
            except (HttpClientError, HttpConnectionError) as exc:
                raise MailError(f"SES API request failed: {exc}") from exc

        if response.status < 200 or response.status >= 300:
            raise MailError(f"SES API rejected message with HTTP {response.status}.")
