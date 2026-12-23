"""Integration and unit tests for AWS SigV4 signing and SESTransport."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from karu import App, Options
from karu._internal.errors import StartupError
from karu._internal.sigv4 import sign_aws_v4
from karu.config.env import read_testing_env
from karu.mail import Address, MailError, Message, SESTransport
from karu.testing import HttpFake


def test_sigv4_signs_request_deterministically_and_matches_reference() -> None:
    fixed_dt = datetime(2026, 6, 15, 12, 30, 0, tzinfo=UTC)
    body = b'{"hello":"world"}'
    headers = sign_aws_v4(
        "POST",
        "https://email.us-east-1.amazonaws.com/v2/email/outbound-emails?b=2&a=1",
        service="ses",
        region="us-east-1",
        access_key_id="AKIAEXAMPLE",
        secret_access_key="super-secret-key",
        session_token="temp-token-123",
        headers={"Content-Type": "application/json"},
        body=body,
        now=fixed_dt,
    )
    assert headers["x-amz-date"] == "20260615T123000Z"
    payload_hash = hashlib.sha256(body).hexdigest()
    assert headers["x-amz-content-sha256"] == payload_hash
    assert headers["x-amz-security-token"] == "temp-token-123"

    # Independently compute expected AWS SigV4 signature per spec
    canonical_request = (
        "POST\n"
        "/v2/email/outbound-emails\n"
        "a=1&b=2\n"
        f"content-type:application/json\n"
        f"host:email.us-east-1.amazonaws.com\n"
        f"x-amz-content-sha256:{payload_hash}\n"
        "x-amz-date:20260615T123000Z\n"
        "x-amz-security-token:temp-token-123\n"
        "\n"
        "content-type;host;x-amz-content-sha256;x-amz-date;x-amz-security-token\n"
        f"{payload_hash}"
    )
    string_to_sign = (
        "AWS4-HMAC-SHA256\n"
        "20260615T123000Z\n"
        "20260615/us-east-1/ses/aws4_request\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )
    k_date = hmac.new(b"AWS4super-secret-key", b"20260615", hashlib.sha256).digest()
    k_region = hmac.new(k_date, b"us-east-1", hashlib.sha256).digest()
    k_service = hmac.new(k_region, b"ses", hashlib.sha256).digest()
    k_signing = hmac.new(k_service, b"aws4_request", hashlib.sha256).digest()
    expected_sig = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    assert headers["Authorization"] == (
        "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20260615/us-east-1/ses/aws4_request, "
        "SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date;x-amz-security-token, "
        f"Signature={expected_sig}"
    )

    # Uppercase host and conflicting reserved caller headers produce identical signature
    # and no duplicate headers in output.
    upper_and_conflicting = sign_aws_v4(
        "POST",
        "https://EMAIL.US-EAST-1.AMAZONAWS.COM:443/v2/email/outbound-emails?a=1&b=2",
        service="ses",
        region="us-east-1",
        access_key_id="AKIAEXAMPLE",
        secret_access_key="super-secret-key",
        session_token="temp-token-123",
        headers={
            "Content-Type": "application/json",
            "Host": "stale.example.com",
            "X-Amz-Date": "19990101T000000Z",
            "X-Amz-Content-Sha256": "stale",
            "X-Amz-Security-Token": "stale-token",
            "Authorization": "stale-auth",
        },
        body=body,
        now=fixed_dt,
    )
    assert upper_and_conflicting["Authorization"] == headers["Authorization"]
    lowered_keys = [k.lower() for k in upper_and_conflicting]
    assert len(lowered_keys) == len(set(lowered_keys))
    assert "host" not in lowered_keys
    assert upper_and_conflicting["x-amz-date"] == "20260615T123000Z"


async def test_ses_transport_sends_signed_raw_mime_and_hides_secrets() -> None:
    transport = SESTransport(
        region="eu-west-1",
        access_key_id="AKIA_TEST",
        secret_access_key="very-secret-aws-key",
        session_token="very-secret-session-token",
    )
    rep = repr(transport)
    assert "very-secret-aws-key" not in rep
    assert "very-secret-session-token" not in rep

    msg = Message(
        from_address=Address("sender@example.com", "Karu"),
        to=(Address("alice@example.com", "Alice"),),
        cc=(Address("cc@example.com"),),
        subject="SES Hello",
        text="Plain body",
        html="<p>HTML body</p>",
    )

    captured: list[Any] = []

    def handler(req: Any) -> Any:
        captured.append(req)
        return HttpFake.response({"MessageId": "ses-msg-001"}, status=200)

    with HttpFake() as http:
        http.fake("https://email.eu-west-1.amazonaws.com/v2/email/outbound-emails", handler)
        await transport.send(msg)
        http.assert_sent_count(1)

    req = captured[0]
    assert req.headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIA_TEST/")
    assert "/eu-west-1/ses/aws4_request" in req.headers["authorization"]
    assert "x-amz-date" in req.headers
    assert "x-amz-content-sha256" in req.headers
    assert req.headers["x-amz-security-token"] == "very-secret-session-token"

    body = json.loads(req.content.decode("utf-8"))
    assert body["FromEmailAddress"] == "Karu <sender@example.com>"
    assert body["Destination"]["ToAddresses"] == ["Alice <alice@example.com>"]
    assert body["Destination"]["CcAddresses"] == ["cc@example.com"]
    raw_mime = base64.b64decode(body["Content"]["Raw"]["Data"]).decode("utf-8")
    assert "Subject: SES Hello" in raw_mime
    assert "Plain body" in raw_mime
    assert "<p>HTML body</p>" in raw_mime


async def test_ses_transport_validation_and_error_paths() -> None:
    with pytest.raises(ValueError, match="https://"):
        SESTransport(
            region="us-east-1",
            access_key_id="AKIA",
            secret_access_key="secret",
            endpoint_url="http://ses.local",
        )
    with pytest.raises(ValueError, match="https://"):
        SESTransport(
            region="us-east-1",
            access_key_id="AKIA",
            secret_access_key="secret",
            endpoint_url="https://",
        )
    with pytest.raises(ValueError, match="region"):
        SESTransport(region="us-east-1/evil", access_key_id="AKIA", secret_access_key="secret")

    local_ses = SESTransport(
        region="us-east-1",
        access_key_id="AKIA",
        secret_access_key="secret",
        endpoint_url="http://localhost:4566/",
        allow_http_for_testing=True,
    )
    assert local_ses.endpoint == "http://localhost:4566/v2/email/outbound-emails"

    # Empty recipients and empty credentials fail closed
    empty_recipients = Message(from_address=Address("a@example.com"), to=(), subject="x", text="y")
    with pytest.raises(MailError, match="no recipients"):
        await local_ses.send(empty_recipients)

    no_creds = SESTransport(region="us-east-1", access_key_id="", secret_access_key="")
    valid_msg = Message(
        from_address=Address("sender@example.com"),
        to=(Address("bob@example.com"),),
        subject="Fail",
        text="Body",
    )
    with pytest.raises(MailError, match="credentials"):
        await no_creds.send(valid_msg)

    with HttpFake() as http:
        http.fake(
            "http://localhost:4566/*",
            HttpFake.response({"message": "InvalidClientTokenId"}, status=403),
        )
        with pytest.raises(MailError, match="HTTP 403"):
            await local_ses.send(valid_msg)


def test_ses_boot_validation_and_wiring() -> None:
    with pytest.raises(StartupError, match="AWS_ACCESS_KEY_ID"):
        App(Options(env=read_testing_env({"MAIL_MAILER": "ses"})))

    with pytest.raises(StartupError, match="https://"):
        App(
            Options(
                env=read_testing_env(
                    {
                        "MAIL_MAILER": "ses",
                        "AWS_ACCESS_KEY_ID": "AKIA_BOOT",
                        "AWS_SECRET_ACCESS_KEY": "secret-boot",
                        "AWS_SES_ENDPOINT": "http://insecure.local",
                    }
                )
            )
        )

    with pytest.raises(StartupError, match="region"):
        App(
            Options(
                env=read_testing_env(
                    {
                        "MAIL_MAILER": "ses",
                        "AWS_SES_REGION": "bad/region",
                        "AWS_ACCESS_KEY_ID": "AKIA_BOOT",
                        "AWS_SECRET_ACCESS_KEY": "secret-boot",
                    }
                )
            )
        )

    app = App(
        Options(
            env=read_testing_env(
                {
                    "MAIL_MAILER": "ses",
                    "AWS_SES_REGION": "us-west-2",
                    "AWS_ACCESS_KEY_ID": "AKIA_BOOT",
                    "AWS_SECRET_ACCESS_KEY": "secret-boot",
                }
            )
        )
    )
    assert isinstance(app.mail.use("ses"), SESTransport)
    assert app.mail.default_name == "ses"
